#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Discord notifier for doorwatch. Runs inside HA Core container.

Usage: discord_notify.py <title> <message> [image_path]

Configuration is read from a JSON file next to this script (config.json).
Copy config.example.json to config.json and fill in your values; config.json
is gitignored so nothing sensitive is committed. Environment variables can
override the file for CI/advanced setups.

config.json keys:
  channel_id     target Discord channel id (required)
  bot_token      bot token (optional; token_file is recommended instead)
  token_file     path to a file holding the token, chmod 600
                 (default /config/.discord_token)
  log_file       result log path (default /config/.discord_notify.log)

Env overrides (optional): DISCORD_CHANNEL_ID, DISCORD_BOT_TOKEN,
DISCORD_TOKEN_FILE, DISCORD_LOG_FILE, DISCORD_CONFIG (config path).
The token is read from config/env/file, never from argv or YAML; no token is logged.
"""
import sys
import os
import json
import uuid
import urllib.request
import urllib.error
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))


def load_config():
    cfg = {}
    path = os.environ.get("DISCORD_CONFIG") or os.path.join(HERE, "config.json")
    try:
        with open(path, encoding="utf-8") as f:
            cfg = json.load(f)
    except FileNotFoundError:
        pass
    except Exception as e:
        sys.stderr.write("discord_notify: config read failed: %s\n" % e)
    return cfg


CFG = load_config()
TOKEN_FILE = os.environ.get("DISCORD_TOKEN_FILE") or CFG.get("token_file") or "/config/.discord_token"
CHANNEL = os.environ.get("DISCORD_CHANNEL_ID") or CFG.get("channel_id") or ""
LOG_FILE = os.environ.get("DISCORD_LOG_FILE") or CFG.get("log_file") or "/config/.discord_notify.log"
API = "https://discord.com/api/v10/channels/%s/messages" % CHANNEL


def log(msg):
    try:
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write("[%s] %s\n" % (datetime.now().strftime("%Y-%m-%d %H:%M:%S"), msg))
    except Exception:
        pass


def main():
    title = sys.argv[1] if len(sys.argv) > 1 else "门口包裹提醒"
    message = sys.argv[2] if len(sys.argv) > 2 else ""
    image = sys.argv[3] if len(sys.argv) > 3 else ""

    if not CHANNEL:
        log("FAIL channel_id not set (config.json or DISCORD_CHANNEL_ID)")
        return 2
    token = (os.environ.get("DISCORD_BOT_TOKEN") or CFG.get("bot_token") or "").strip()
    if not token:
        try:
            with open(TOKEN_FILE, encoding="utf-8") as f:
                token = f.read().strip()
        except Exception as e:
            log("FAIL token read: %s" % e)
            return 2
    if not token:
        log("FAIL no bot token (env DISCORD_BOT_TOKEN or token file empty)")
        return 2

    color = 0xE67E22  # amber default
    if "\u5230" in title:      # 到 / 到达
        color = 0x2ECC71       # green
    elif "\u6536\u8d70" in title or "\u53d6\u8d70" in title:  # 收走 / 取走
        color = 0x3498DB       # blue

    if image and os.path.isfile(image):
        boundary = "----doorwatch" + uuid.uuid4().hex
        payload = {
            "embeds": [{
                "title": title,
                "description": message,
                "color": color,
                "image": {"url": "attachment://door.jpg"},
                "footer": {"text": "Home Assistant \u00b7 \u95e8\u53e3\u5305\u88f9\u68c0\u6d4b"},
            }],
            "attachments": [{"id": "0", "filename": "door.jpg"}],
        }
        with open(image, "rb") as f:
            img_bytes = f.read()
        head = (
            "--%s\r\n"
            "Content-Disposition: form-data; name=\"payload_json\"\r\n"
            "Content-Type: application/json\r\n\r\n"
            % boundary
        ).encode("utf-8")
        pj = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        file_head = (
            "\r\n--%s\r\n"
            "Content-Disposition: form-data; name=\"files[0]\"; filename=\"door.jpg\"\r\n"
            "Content-Type: image/jpeg\r\n\r\n"
            % boundary
        ).encode("utf-8")
        tail = ("\r\n--%s--\r\n" % boundary).encode("utf-8")
        body = head + pj + file_head + img_bytes + tail
        content_type = "multipart/form-data; boundary=%s" % boundary
    else:
        payload = {
            "embeds": [{
                "title": title,
                "description": message,
                "color": color,
                "footer": {"text": "Home Assistant \u00b7 \u95e8\u53e3\u5305\u88f9\u68c0\u6d4b"},
            }]
        }
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        content_type = "application/json"

    req = urllib.request.Request(
        API,
        data=body,
        method="POST",
        headers={
            "Authorization": "Bot %s" % token,
            "Content-Type": content_type,
            "User-Agent": "HA-doorwatch/1.0",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            code = resp.status
            resp.read()
        log("OK http=%s title=%s img=%s" % (code, title, bool(image)))
        return 0
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", "ignore")[:200]
        log("FAIL http=%s title=%s detail=%s" % (e.code, title, detail))
        return 3
    except Exception as e:
        log("FAIL net title=%s err=%s" % (title, e))
        return 4


if __name__ == "__main__":
    sys.exit(main())
