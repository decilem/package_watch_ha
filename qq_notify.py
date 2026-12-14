"""HA notification adapter. Keep all photos in memory."""
import base64
import json
import sys
import time
import urllib.request
import urllib.error
from pathlib import Path

CONFIG = Path("/config/.qq_notify.json")
DOOR = Path("/config/www/door_package_last.jpg")
HOST = "https://api.bot.qq.com"
TITLES = ("包裹到了", "包裹已收走", "儿童房夜间提醒")


def log(status):
    with open("/config/.qq_notify.log", "a", encoding="utf8") as out:
        print(time.strftime("%F %T"), status, file=out)


def call(path, body, token=None):
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = "QQBot " + token
    request = urllib.request.Request(HOST+path, json.dumps(body).encode(), headers)
    try:
        with urllib.request.urlopen(request, timeout=7) as resp:
            return json.load(resp)
    except urllib.error.HTTPError as e:
        try:
            code = json.load(e).get("code")
        except ValueError:
            code = None
        log("http=%s api_code=%s" % (e.code,code))
        raise


def photo(title, key):
    if title == TITLES[2]:
        req = urllib.request.Request("http://10.0.0.1:8776/event.jpg",headers={"X-Gate":key})
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req,timeout=2) as f:
            return f.read()
    if 0 <= time.time()-DOOR.stat().st_mtime < 60:
        return DOOR.read_bytes()


def send(cfg, content, image):
    token = call("/app/getAppAccessToken", {"appId":cfg["app"],"clientSecret":cfg["secret"]})["access_token"]
    url = "/v2/groups/"+cfg["group"]
    if image and image.startswith(b"\xff\xd8"):
        try:
            upload = call(url+"/files",dict(file_type=1,srv_send_msg=False,
                          file_data=base64.b64encode(image).decode()),token)
            info = upload["file_info"]
        except Exception as e:
            log("upload failed "+type(e).__name__)
        else:
            try:
                result = call(url+"/messages",dict(msg_type=7,media={"file_info":info},content=content),token)
                if result.get("id"):
                    return "image"
            except urllib.error.HTTPError as e:
                if e.code >= 500:
                    raise
    if not call(url+"/messages",dict(msg_type=0,content=content),token).get("id"):
        raise RuntimeError("no acknowledgement")
    return "text"


def main():
    title,message = sys.argv[1:3]
    if title not in TITLES:
        raise ValueError("unsupported event")
    cfg = json.loads(CONFIG.read_text())
    try:
        image = photo(title,cfg["gate"])
    except OSError:
        image = None
    mode = send(cfg, title+"\n"+message,image)
    log("OK "+title+" "+mode)


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        log("FAIL "+type(e).__name__)
        sys.exit(1)
