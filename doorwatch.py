#!/usr/bin/env python3
"""doorwatch - fixed-view front-door parcel presence detector.

Grabs one RTSP frame per cycle, compares it against a day/night baseline
inside a masked ROI, filters change blobs by shape, and drives a debounced
absent -> present -> absent state machine. Exposes /state, /snapshot.jpg,
/debug.jpg over HTTP and mirrors snapshots into HA's /config/www via SSH.
"""
import base64
import hashlib
import json
import logging
import os
import re
import subprocess
import sys
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import cv2
import imageio_ffmpeg
import numpy as np
import paramiko

APP = Path("/app")
CFG = json.loads((APP / "config.json").read_text("utf-8"))
W, H = CFG["work"]
PORT = int(CFG.get("port", 8765))
RTSP = os.environ.get("DOORCAM_RTSP", "")
FFMPEG = imageio_ffmpeg.get_ffmpeg_exe()
K3 = np.ones((3, 3), np.uint8)
K5 = np.ones((5, 5), np.uint8)
K7 = np.ones((7, 7), np.uint8)

logging.basicConfig(stream=sys.stdout, level=logging.INFO,
                    format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("doorwatch")

state_lock = threading.Lock()
latest = {"jpg": b"", "debug": b"", "score": 0.0, "mode": "unknown",
          "quality": "starting", "candidate": False, "blobs": 0,
          "sat": 0.0, "last_check": "", "event": "", "grab_source": "",
          "vlm_last": ""}
_last_rtsp_digest = None


def now_str():
    return time.strftime("%Y-%m-%d %H:%M:%S")


def new_state():
    return {"state": "absent", "event_seq": 0, "arrived_at": None,
            "taken_at": None, "last_event": 0.0,
            "present_streak": 0, "absent_streak": 0,
            "history": [], "taken_reason": "", "presence_verified": False,
            # multi-parcel: running baselines of the parcel pile size (px area)
            # and blob count while present; a sustained jump in either means
            # "another parcel added" (flat = area, stacked = blob count).
            "score_by_mode": {}, "pile_by_mode": {}, "parcel_boxes_by_mode": {},
            "area_baseline": 0, "area_samples": [], "nb_baseline": -1}


def load_state():
    p = APP / "state.json"
    if p.exists():
        try:
            st = json.loads(p.read_text("utf-8"))
            # migrate: ensure new fields exist even on an old state.json
            for k, v in new_state().items():
                st.setdefault(k, v)
            return st
        except Exception:
            pass
    return new_state()


def can_count_empty(usable, quality, r):
    # Only unequivocal background matches may accrue during the switch freeze.
    # The main loop still gates notifications and baseline updates on usable.
    return usable or (quality == "ok" and not r["candidate"] and not r["blobs"]
                      and r["score"] < CFG["candidate_score"] * 0.3)


def parcel_cleared(changed, boxes):
    """True when every recorded parcel box has almost no foreground left."""
    if not boxes or changed is None:
        return False
    max_ratio = float(CFG.get("parcel_clear_ratio", 0.12))
    h, w = len(changed), len(changed[0])
    checked = 0
    for x, y, bw, bh in boxes:
        x1, y1 = max(0, int(x)), max(0, int(y))
        x2, y2 = min(w, int(x + bw)), min(h, int(y + bh))
        area = (x2 - x1) * (y2 - y1)
        if area <= 0:
            continue
        checked += 1
        sub = (changed[y1:y2, x1:x2] if hasattr(changed, "ndim")
               else [row[x1:x2] for row in changed[y1:y2]])
        filled = (int(sub.sum()) if hasattr(sub, "sum")
                  else sum(int(bool(v)) for row in sub for v in row))
        if filled / area >= max_ratio:
            return False
    return checked > 0


def confirm_taken(history, now):
    """Only the uninterrupted empty tail counts, including in infrared."""
    empty = []
    gap = float(CFG["grab_interval_s"]) * 1.6
    prev = now
    for h in reversed(history):
        if now - h["ts"] > CFG.get("taken_lookback_s", 300):
            break
        cleared = bool(h.get("parcel_cleared"))
        if not h.get("empty_usable", h["usable"]) or h["switch"]:
            break
        if h["cand"] and not cleared:
            break
        # Never declare taken while blobs remain and the recorded parcel box is not cleared,
        # or while a substantial blob or high diff score still sits in the ROI (day or night).
        if not cleared and h.get("blobs", 0):
            if h.get("has_parcel_boxes"):
                break
            if h["score"] >= CFG.get("hold_score", CFG.get("night_hold_score", 1.0)):
                break
        if not cleared and h.get("score", 0) >= CFG.get("taken_max_empty_score", 1.5):
            break
        if not 0 <= prev - h["ts"] <= gap or h["mode"] != history[-1]["mode"]:
            break
        empty.append(h)
        prev = h["ts"]
    if len(empty) < CFG.get("taken_min_usable", 5):
        return False, "empty_frames=%d" % len(empty)
    span = empty[0]["ts"] - empty[-1]["ts"]
    if span < CFG.get("taken_min_span_s", 120):
        return False, "empty_span=%.0fs" % span
    if any(h["switch"] and now - h["ts"] < CFG.get("taken_after_switch_s", 60)
           for h in reversed(history)):
        return False, "recent_switch"
    if sum(h["mode"] == "day" for h in empty) < CFG.get("taken_day_proof", 0):
        return False, "no_day_proof"
    tag = " parcel_cleared" if any(h.get("parcel_cleared") and h["cand"] for h in empty) else ""
    return True, "confirmed(%s%s span=%.0fs)" % (empty[0]["mode"], tag, span)


def save_state(st):
    tmp = APP / "state.json.tmp"
    tmp.write_text(json.dumps(st, ensure_ascii=False, indent=2), "utf-8")
    tmp.replace(APP / "state.json")


def confirm_arrived(history, now):
    """Stillness-based 'parcel arrived' confirmation.

    A person walking past produces a high score too, so score alone is not
    enough. The key discriminator is that a parcel *stays put* while a person
    *moves through the frame*. Require a sustained window of candidate frames
    whose largest-blob centroid barely drifts across frames:

      1. at least N candidate frames inside the lookback window;
      2. the candidate frames' centroids stay within a max drift distance
         (in pixels) of each other -- i.e. the object did not move;
      3. the window spans a minimum time (so we watch it long enough).

    Returns (confirmed: bool, reason: str).
    """
    lookback = float(CFG.get("arrived_lookback_s", 180))
    recent = [h for h in history if now - h["ts"] <= lookback]
    cands = []
    prev = now
    for h in reversed(recent):
        if (not h["usable"] or not h["cand"] or not h.get("centroid")
                or prev - h["ts"] > 1.6 * CFG["grab_interval_s"]
                or h.get("mode") != recent[-1].get("mode")):
            break
        cands.append(h)
        prev = h["ts"]
    cands.reverse()
    if len(cands) < int(CFG.get("arrived_min_cand", 4)):
        return False, "few_cand=%d" % len(cands)
    pts = [h["centroid"] for h in cands]
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    # Max pairwise centre drift in pixels.
    drift = max(max(xs) - min(xs), max(ys) - min(ys))
    if drift > float(CFG.get("arrived_max_drift", 24.0)):
        return False, "moved=%.0fpx" % drift
    span = cands[-1]["ts"] - cands[0]["ts"]
    if span < float(CFG.get("arrived_min_span_s", 90)):
        return False, "short_span=%.0fs" % span
    return True, "still(drift=%.0fpx cand=%d span=%.0fs)" % (drift, len(cands), span)


def confirm_more(area_samples, baseline, nb_baseline, now, base_score=None):
    """Require a stable pile across the latest contiguous sample window."""
    def wait(reason):
        return False, baseline, nb_baseline, reason

    recent = []
    prev = now
    for sample in reversed(area_samples):
        ts = sample[0]
        if now - ts > CFG.get("more_window_s", 180) or prev - ts > CFG["grab_interval_s"] * 1.6:
            break
        recent.append(sample)
        prev = ts
        if (len(recent) >= CFG.get("more_min_samples", 4)
                and recent[0][0] - ts >= CFG.get("more_min_span_s", 90)):
            break
    if (len(recent) < CFG.get("more_min_samples", 4)
            or recent[0][0] - recent[-1][0] < CFG.get("more_min_span_s", 90)):
        return wait("short_window")
    _, areas, counts, centers = zip(*(row[:4] for row in recent))
    if max(areas) > 1.35 * min(areas) or len(set(counts)) != 1:
        return wait("unstable_shape")
    for axis in zip(*centers):
        if max(axis) - min(axis) > CFG.get("arrived_max_drift", 24):
            return wait("moving")
    cur = float(min(areas))
    cur_nb = counts[0]
    if baseline <= 0 or nb_baseline < 0:
        # First gauging — seed both baselines, never fire on entry.
        return False, cur, cur_nb, "seeded"
    ratio = cur / max(baseline, 1.0)
    min_ratio = float(CFG.get("more_min_ratio", 1.6))
    min_abs = float(CFG.get("more_min_abs_area", 800))
    grew_area = ratio >= min_ratio and (cur - baseline) >= min_abs
    gain = int(CFG.get("more_min_blob_gain", 1))
    # Splitting one silhouette can create several contours at constant area.
    grew_nb = (cur_nb >= nb_baseline + gain and
               cur - baseline >= max(400, baseline * 0.15))
    if base_score is not None and (grew_nb or grew_area):
        delta = min(row[4] for row in recent) - base_score
        if delta < 0.6:
            return wait("score_gain=%.2f" % delta)
    if not grew_area and not grew_nb:
        # Gently nudge both baselines toward current to track slow drift.
        return (False, baseline * 0.9 + cur * 0.1, max(nb_baseline, cur_nb),
                "ratio=%.2f nb=%d" % (ratio, cur_nb))
    new_nb = max(nb_baseline, cur_nb)
    if grew_area and grew_nb:
        why = "grew(%.2fx +%dpx, nb %d->%d)" % (ratio, cur - baseline, nb_baseline, cur_nb)
    elif grew_area:
        why = "area(%.2fx +%dpx)" % (ratio, cur - baseline)
    else:
        why = "blobs(%d->%d)" % (nb_baseline, cur_nb)
    return True, cur, new_nb, why


def build_masks():
    roi = np.zeros((H, W), np.uint8)
    pts = np.array([[int(x * W), int(y * H)] for x, y in CFG["roi_polygon"]], np.int32)
    cv2.fillPoly(roi, [pts], 255)
    excl = np.zeros((H, W), np.uint8)
    for x1, y1, x2, y2 in CFG["exclude_rects"]:
        cv2.rectangle(excl, (int(x1 * W), int(y1 * H)),
                      (int(x2 * W), int(y2 * H)), 255, -1)
    for polygon in CFG.get("exclude_polygons", []):
        pts = np.array([[int(x * W), int(y * H)] for x, y in polygon], np.int32)
        cv2.fillPoly(excl, [pts], 255)
    mask = cv2.bitwise_and(roi, cv2.bitwise_not(excl))
    weight = np.full((H, W), float(CFG["weight_other"]), np.float32)
    for z in CFG["weight_zones"]:
        x1, y1, x2, y2 = z["rect"]
        weight[int(y1 * H):int(y2 * H), int(x1 * W):int(x2 * W)] = z["weight"]
    return mask, weight


def load_baseline(mode):
    p = APP / "baselines" / (mode + ".jpg")
    if p.exists():
        b = cv2.imread(str(p), cv2.IMREAD_GRAYSCALE)
        if b is not None and b.shape == (H, W):
            return cv2.GaussianBlur(b, (3, 3), 0).astype(np.float32)
    return None


def save_baseline(mode, arr):
    d = APP / "baselines"
    d.mkdir(exist_ok=True)
    cv2.imwrite(str(d / (mode + ".jpg")), np.clip(arr, 0, 255).astype(np.uint8),
                [int(cv2.IMWRITE_JPEG_QUALITY), 92])


def grab_frame_ha():
    """Read the frame that HA wrote via camera.snapshot, over SSH."""
    raw, mtime = uploader.get_with_mtime("door_watch.jpg")
    img = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_COLOR)
    if img is None:
        raise RuntimeError("HA snapshot is not a decodable JPEG")
    return img, max(0.0, time.time() - float(mtime)), "ha"


def grab_frame_rtsp():
    """Grab one live frame directly from RTSP via ffmpeg (never log RTSP URL)."""
    global _last_rtsp_digest
    p = subprocess.run([FFMPEG, "-loglevel", "quiet", "-rtsp_transport", "tcp",
                        "-i", RTSP, "-frames:v", "1", "-f", "image2pipe",
                        "-vcodec", "mjpeg", "-"], stdout=subprocess.PIPE,
                       stderr=subprocess.DEVNULL, timeout=8)
    if p.returncode != 0 or not p.stdout:
        raise RuntimeError("RTSP frame grab failed")
    digest = hashlib.sha256(p.stdout).digest()
    if digest == _last_rtsp_digest:
        raise RuntimeError("RTSP duplicate frame")
    img = cv2.imdecode(np.frombuffer(p.stdout, np.uint8), cv2.IMREAD_COLOR)
    if img is None:
        raise RuntimeError("RTSP frame is not a decodable JPEG")
    _last_rtsp_digest = digest
    return img, 0.0, "rtsp"


def grab_frame():
    """Prefer direct RTSP when configured; fall back to HA snapshot on error."""
    if CFG.get("grab_source", "rtsp") == "rtsp" and RTSP:
        try:
            return grab_frame_rtsp()
        except Exception as e:
            log.warning("RTSP grab failed (%s), falling back to HA snapshot", type(e).__name__)
    return grab_frame_ha()


def encode_jpeg(img, width=1280, quality=82):
    h, w = img.shape[:2]
    if w > width:
        img = cv2.resize(img, (width, int(h * width / w)), interpolation=cv2.INTER_AREA)
    ok, buf = cv2.imencode(".jpg", img, [int(cv2.IMWRITE_JPEG_QUALITY), quality])
    if not ok:
        raise RuntimeError("jpeg encode failed")
    return buf.tobytes()


class HAChannel:
    """Bidirectional JPEG channel to HA's /config/www over one SSH connection."""

    def __init__(self):
        self.client = None
        self.key_path = APP / ".ssh" / "ha_key"

    def _connect(self):
        c = paramiko.SSHClient()
        c.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        key = paramiko.Ed25519Key.from_private_key_file(str(self.key_path))
        c.connect(CFG["ha_host"], port=int(CFG["ha_ssh_port"]), username="root",
                  pkey=key, timeout=10, look_for_keys=False, allow_agent=False,
                  banner_timeout=10)
        return c

    def _reset(self):
        try:
            if self.client:
                self.client.close()
        except Exception:
            pass
        self.client = None

    def _ensure(self):
        if self.client is None:
            self.client = self._connect()
        return self.client

    def _path(self, name):
        return CFG["ha_www"].rstrip("/") + "/" + name

    def get_with_mtime(self, name):
        if not self.key_path.exists():
            raise RuntimeError("HA SSH key missing")
        try:
            c = self._ensure()
            p = self._path(name)
            _, stdout, stderr = c.exec_command(
                "stat -c %%Y %s; base64 %s" % (p, p), timeout=25)
            out = stdout.read()
            rc = stdout.channel.recv_exit_status()
            if rc != 0 or not out:
                raise RuntimeError("read %s failed rc=%s %s" % (
                    name, rc, stderr.read().decode("utf-8", "ignore")[:150]))
            head, payload = out.split(b"\n", 1)
            return base64.b64decode(payload), int(head.strip())
        except Exception:
            self._reset()
            raise

    def put(self, data, name):
        if not self.key_path.exists():
            return False
        try:
            c = self._ensure()
            p = self._path(name)
            stdin, stdout, stderr = c.exec_command("base64 -d > %s" % p, timeout=20)
            stdin.write(base64.b64encode(data).decode("ascii"))
            stdin.close()
            rc = stdout.channel.recv_exit_status()
            if rc != 0:
                raise RuntimeError(stderr.read().decode("utf-8", "ignore")[:200])
            return True
        except Exception as e:
            log.warning("HA snapshot upload failed: %s", e)
            self._reset()
            return False


uploader = HAChannel()


def load_vlm_key():
    k = os.environ.get("DOORWATCH_AI_KEY", "").strip()
    if k:
        return k
    p = APP / ".ai_gateway_key"
    if p.exists():
        try:
            return p.read_text("utf-8").strip()
        except Exception:
            return ""
    return ""


def parse_vlm_result(text):
    """Extract strict boolean has_parcel result from VLM response text."""
    if not text or not isinstance(text, str):
        return None
    s = text.strip()
    m = re.search(r"\{[^{}]*\}", s, re.S)
    if not m:
        return None
    try:
        obj = json.loads(m.group(0))
    except Exception:
        return None
    if not isinstance(obj, dict) or not isinstance(obj.get("has_parcel"), bool):
        return None
    cnt = obj.get("count", 1 if obj["has_parcel"] else 0)
    try:
        cnt = int(cnt)
    except Exception:
        cnt = 1 if obj["has_parcel"] else 0
    reason = str(obj.get("reason", ""))[:40]
    return {"has_parcel": obj["has_parcel"], "count": cnt, "reason": reason}


def vlm_verify_parcel(img, kind="arrived", caller=None):
    """Second-opinion vision check via ai-gateway with ordered model fallback.

    Returns (allow: bool, summary: str). Fails open when all models fail if
    vlm_fail_open is True so real parcels are never dropped on gateway outage.
    """
    if not CFG.get("vlm_verify", False):
        return True, "disabled"
    url = CFG.get("vlm_url", "").strip()
    models = CFG.get("vlm_models") or ["gemini-4-hydrogen", "ds-fast", "ds-pro"]
    key = load_vlm_key() if caller is None else "test"
    if not url or not key:
        return True, "unconfigured"
    if caller is None:
        jpg = encode_jpeg(img, width=int(CFG.get("vlm_image_width", 640)),
                          quality=int(CFG.get("vlm_jpeg_quality", 78)))
        b64 = base64.b64encode(jpg).decode("ascii")
    else:
        b64 = ""
    prompt = (
        "请判断这张家庭门口监控截图的地面或门槛上，是否存在真实的快递包裹、纸箱、快递袋或外卖袋。"
        "严格忽略阳光亮斑、阴影、地砖反光、门垫和固定门框。"
        '仅回复严格JSON：{"has_parcel": true或false, "count": 整数, "reason": "10字内说明"}'
    )
    timeout = float(CFG.get("vlm_timeout_s", 15))
    errors = []
    for model in models:
        try:
            if caller is not None:
                txt = caller(model, prompt, b64)
            else:
                payload = {
                    "model": model,
                    "max_tokens": int(CFG.get("vlm_max_tokens", 1024)),
                    "temperature": 0,
                    "messages": [{
                        "role": "user",
                        "content": [
                            {"type": "text", "text": prompt},
                            {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + b64}},
                        ],
                    }],
                }
                req = urllib.request.Request(
                    url, data=json.dumps(payload).encode("utf-8"),
                    headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=timeout) as r:
                    resp = json.loads(r.read().decode("utf-8", "ignore"))
                txt = resp["choices"][0]["message"].get("content", "")
            parsed = parse_vlm_result(txt)
            if parsed is None:
                errors.append("%s:bad_json" % model)
                continue
            allow = (not parsed["has_parcel"]) if kind == "taken" else parsed["has_parcel"]
            if kind == "taken":
                tag = "confirm_taken" if allow else "reject_taken"
            else:
                tag = "confirm" if allow else "reject"
            summary = "%s(%s count=%d: %s)" % (tag, model, parsed["count"], parsed["reason"])
            log.info("VLM verify [%s] %s", kind, summary)
            return allow, summary
        except Exception as e:
            errors.append("%s:%s" % (model, type(e).__name__))
    summary = "fallback(%s)" % ",".join(errors)
    log.warning("VLM verify [%s] all models failed: %s", kind, summary)
    return bool(CFG.get("vlm_fail_open", True)), summary


def post_to_ha(payload, retries=3):
    """Fire-and-forget webhook to HA; no token required."""
    url = "http://%s:%s/api/webhook/%s" % (
        CFG["ha_host"], CFG.get("ha_port", 80),
        CFG.get("ha_webhook_id", "doorwatch_parcel_event"))
    data = json.dumps(payload).encode("utf-8")
    for attempt in range(retries):
        try:
            req = urllib.request.Request(
                url, data=data, headers={"Content-Type": "application/json"},
                method="POST")
            with urllib.request.urlopen(req, timeout=8) as r:
                return r.status
        except Exception as e:
            log.warning("HA webhook post failed (attempt %d/%d): %s",
                        attempt + 1, retries, e)
            if attempt + 1 < retries:
                time.sleep(3)
    return 0


def is_candidate(score, blobs):
    if not blobs:
        return False
    if score >= CFG["candidate_score"]:
        return True
    # Compact objects touching the sill can be partly hidden by the timestamp.
    sill = CFG.get("sill_zone")
    for area, _, x, y, w, h, cx, cy in blobs:
        if (sill and sill[0] <= cx/W <= sill[2] and sill[1] <= cy/H <= sill[3]
                and y <= 0.125*H and score >= 0.36 and area >= 260
                and h >= 12 and area >= 0.42*w*h and 0.5 <= w/h <= 2.5):
            return True
    # A compact parcel can occupy too little of the whole ROI.
    area, _, _, _, w, h, *_ = max(blobs, key=lambda b: b[0])
    return bool(score >= CFG.get("small_min_score", 1.35)
                and area >= CFG.get("small_min_area", 400)
                and area >= 0.42 * w * h and 0.5 <= w / h <= 2.0)


def is_illumination_blob(b_vals, c_vals, new_edge_px, bw_, bh_):
    """Detect local sunlight patches / soft shadows that preserve background texture."""
    n = len(b_vals)
    if n < 16:
        return False
    perim = max(2 * (bw_ + bh_), 1)
    edge_ratio = float(new_edge_px) / perim
    ncc_thr = float(CFG.get("sun_ncc_threshold", 0.82))
    edge_thr = float(CFG.get("sun_edge_ratio", 0.25))
    flat_edge_thr = float(CFG.get("sun_flat_edge_ratio", 0.08))
    if hasattr(b_vals, "mean"):
        bf = b_vals.astype(np.float32)
        cf = c_vals.astype(np.float32)
        mb, mc = float(bf.mean()), float(cf.mean())
        db, dc = bf - mb, cf - mc
        sb, sc = float(np.sqrt(np.mean(db * db))), float(np.sqrt(np.mean(dc * dc)))
        ncc = float(np.mean(db * dc) / (sb * sc)) if sb >= 4.0 and sc >= 4.0 else None
    else:
        mb = sum(b_vals) / n
        mc = sum(c_vals) / n
        vb = sum((x - mb) ** 2 for x in b_vals) / n
        vc = sum((x - mc) ** 2 for x in c_vals) / n
        sb, sc = vb ** 0.5, vc ** 0.5
        if sb >= 4.0 and sc >= 4.0:
            cov = sum((x - mb) * (y - mc) for x, y in zip(b_vals, c_vals)) / n
            ncc = cov / (sb * sc)
        else:
            ncc = None
    if ncc is not None and ncc >= ncc_thr and edge_ratio < edge_thr:
        return True
    if edge_ratio < flat_edge_thr and sc < 12.0:
        return True
    return False


def analyze(img, baselines, mask, weight):
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    sat = float(hsv[:, :, 1].mean())
    mode = "day" if sat > CFG["sat_threshold"] else "night"
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    cur = cv2.resize(gray, (W, H), interpolation=cv2.INTER_AREA).astype(np.float32)
    cur = cv2.GaussianBlur(cur, (3, 3), 0)
    base = baselines.get(mode)
    if base is None:
        baselines[mode] = cur.copy()
        save_baseline(mode, cur)
        log.info("initialized %s baseline from current frame", mode)
        return {"mode": mode, "sat": sat, "quality": "baseline_init",
                "candidate": False, "score": 0.0, "blobs": 0, "debug": None,
                "cur_n": cur, "base": cur, "diff": np.zeros((H, W), np.uint8),
                "changed": np.zeros((H, W), bool), "centroid": None,
                "total_area": 0, "blob_centroids": [], "blob_boxes": []}

    m = mask > 0
    sharp = float(cv2.Laplacian(np.clip(cur, 0, 255).astype(np.uint8), cv2.CV_64F).var())
    med = float(np.median(cur[m]))
    quality = "ok"
    if sharp < CFG["min_sharpness"]:
        quality = "blurry"
    elif med < 22 or med > 235:
        quality = "exposure"

    bv, cv = base[m], cur[m]
    mb, mc = float(np.median(bv)), float(np.median(cv))
    sb, sc = float(np.std(bv)), float(np.std(cv))
    scale = 1.0 if sc < 1 else min(1.4, max(0.7, sb / sc))
    cur_n = np.clip((cur - mc) * scale + mb, 0, 255)
    c8, b8 = cur_n.astype(np.uint8), np.clip(base, 0, 255).astype(np.uint8)

    diff = cv2.absdiff(c8, b8)
    _, bw = cv2.threshold(diff, int(CFG["diff_threshold"]), 255, cv2.THRESH_BINARY)
    bw = cv2.bitwise_and(bw, mask)
    bw = cv2.morphologyEx(bw, cv2.MORPH_OPEN, K3)
    bw = cv2.morphologyEx(bw, cv2.MORPH_CLOSE, K5)

    ec = cv2.Canny(c8, 45, 110)
    eb = cv2.Canny(b8, 45, 110)
    new_edges = cv2.bitwise_and(ec, cv2.bitwise_not(eb))
    support = cv2.dilate(bw, K7)
    comb = cv2.bitwise_or(bw, cv2.bitwise_and(new_edges, support))
    comb = cv2.bitwise_and(comb, mask)

    n, labels, stats, cents = cv2.connectedComponentsWithStats(comb, 8)
    blobs = []
    sun_mask = np.zeros((H, W), bool)
    for i in range(1, n):
        x, y, bw_, bh_, area = stats[i]
        ratio = bw_ / max(bh_, 1)
        extent = area / max(bw_ * bh_, 1)
        if area < CFG["min_area"]:
            continue
        if ratio < CFG["min_ratio"] or ratio > CFG["max_ratio"]:
            continue
        if extent < CFG["min_extent"]:
            continue
        if mode == "day" and CFG.get("sun_filter", True):
            comp = labels == i
            y1, y2 = max(0, int(y) - 2), min(H, int(y + bh_) + 2)
            x1, x2 = max(0, int(x) - 2), min(W, int(x + bw_) + 2)
            comp_dil = cv2.dilate(comp[y1:y2, x1:x2].astype(np.uint8), K5) > 0
            new_edge_px = int(np.count_nonzero(new_edges[y1:y2, x1:x2][comp_dil]))
            if is_illumination_blob(b8[comp], c8[comp], new_edge_px, int(bw_), int(bh_)):
                sun_mask |= comp
                continue
        cx, cy = cents[i]
        wz = float(weight[min(H - 1, int(cy)), min(W - 1, int(cx))])
        blobs.append((int(area), wz, int(x), int(y), int(bw_), int(bh_),
                      float(cx), float(cy)))

    changed = (bw > 0) & (~sun_mask)
    score = 100.0 * float(np.sum(changed * weight)) / max(float(np.count_nonzero(mask)), 1)
    candidate = is_candidate(score, blobs)
    # Total changed area (px) of all surviving blobs — a size measure of the
    # parcel pile, used to detect "another parcel added" while already present.
    total_area = int(sum(b[0] for b in blobs))

    dbg = cv2.cvtColor(c8, cv2.COLOR_GRAY2BGR)
    dbg[changed] = (dbg[changed] * 0.45 + np.array([20, 20, 200], np.float32) * 0.55).astype(np.uint8)
    for area, wz, x, y, bw_, bh_, _cx, _cy in blobs:
        cv2.rectangle(dbg, (x, y), (x + bw_, y + bh_), (0, 220, 0), 1)
    cv2.putText(dbg, "%s score=%.2f cand=%s q=%s blobs=%d sat=%.1f" %
                (mode, score, candidate, quality, len(blobs), sat),
                (4, 13), cv2.FONT_HERSHEY_SIMPLEX, 0.36, (255, 255, 255), 1, cv2.LINE_AA)
    dbg = cv2.resize(dbg, (W * 2, H * 2), interpolation=cv2.INTER_NEAREST)

    # Centroid of the largest blob (for stillness tracking across frames).
    centroid = None
    if blobs:
        big = max(blobs, key=lambda b: b[0])
        centroid = (big[6], big[7])

    return {"mode": mode, "sat": sat, "quality": quality, "candidate": candidate,
            "score": round(score, 3), "blobs": len(blobs), "debug": dbg,
            "cur_n": cur_n, "base": base, "diff": diff, "changed": changed,
            "centroid": centroid, "total_area": total_area,
            "blob_centroids": [(b[6], b[7]) for b in blobs],
            "blob_boxes": [[b[2], b[3], b[4], b[5]] for b in blobs]}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def _send(self, body, ctype, code=200):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        with state_lock:
            snap = dict(latest)
            st = dict(STATE)
        path = self.path.split("?")[0]
        if path in ("/state", "/state.json"):
            body = dict(st, version="1.4.2")
            body.pop("history", None)  # keep /state lightweight
            body.pop("area_samples", None)
            body.update({k: snap[k] for k in
                         ("score", "mode", "quality", "candidate", "blobs",
                          "sat", "last_check", "event", "grab_source", "vlm_last")})
            self._send(json.dumps(body, ensure_ascii=False).encode(), "application/json")
        elif path in ("/snapshot.jpg", "/snapshot"):
            self._send(snap["jpg"] or b"", "image/jpeg",
                       200 if snap["jpg"] else 503)
        elif path in ("/debug.jpg", "/debug"):
            self._send(snap["debug"] or b"", "image/jpeg",
                       200 if snap["debug"] else 503)
        elif path == "/health":
            self._send(b"ok", "text/plain")
        else:
            self._send(b"not found", "text/plain", 404)


STATE = load_state()
# Discard pre-restart evidence, including samples from older mask versions.
STATE.update(history=[], area_samples=[], area_baseline=0, nb_baseline=-1,
             present_streak=0, absent_streak=0, taken_reason="")
MASK, WEIGHT = build_masks()
BASELINES = {"day": load_baseline("day"), "night": load_baseline("night")}


def recover_pile():
    """Upgrade from versions without persistent per-mode measurements."""
    if STATE["state"] != "present" or not STATE["presence_verified"] or STATE["pile_by_mode"]:
        return
    try:
        data, stamp = uploader.get_with_mtime("door_package_last.jpg")
        if abs(stamp - STATE["last_event"]) > 30 or any(b is None for b in BASELINES.values()):
            return
        image = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
        r = analyze(image, BASELINES, MASK, WEIGHT)
        if r["quality"] == "ok" and r["candidate"]:
            STATE["pile_by_mode"][r["mode"]] = [r["total_area"], r["blobs"]]
            STATE["score_by_mode"][r["mode"]] = r["score"]
            if r.get("blob_boxes"):
                STATE["parcel_boxes_by_mode"][r["mode"]] = list(r["blob_boxes"])
            log.info("Recovered pile from event %s: %s", STATE["event_seq"], STATE["pile_by_mode"])
    except Exception as exc:
        log.warning("Could not recover pile: %s", exc)


def select_pile(st, mode):
    st["area_baseline"], st["nb_baseline"] = st["pile_by_mode"].get(mode, (0, -1))
    st["area_samples"].clear()


def main():
    global STATE
    if not uploader.key_path.exists():
        log.error("HA SSH key missing, aborting")
        return
    recover_pile()
    interval = float(CFG["grab_interval_s"])
    last_mode = None
    freeze_until = 0.0
    last_baseline_save = time.time()
    last_heartbeat = 0.0
    vlm_reject_until = 0.0
    vlm_taken_reject_until = 0.0
    log.info("doorwatch starting; work=%dx%d roi_px=%d day_base=%s night_base=%s",
             W, H, int(np.count_nonzero(MASK)),
             BASELINES["day"] is not None, BASELINES["night"] is not None)

    srv = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    log.info("HTTP listening on %d", PORT)

    while True:
        t0 = time.time()
        event = ""
        try:
            img, snap_age, grab_src = grab_frame()
            r = analyze(img, BASELINES, MASK, WEIGHT)
            now = time.time()
            mode = r["mode"]

            quality = r["quality"]
            last_mode_before = last_mode
            if last_mode is None:
                last_mode = mode
            elif mode != last_mode:
                freeze_until = now + float(CFG["mode_freeze_s"])
                log.info("day/night switch %s -> %s, freezing %.0fs",
                         last_mode, mode, CFG["mode_freeze_s"])
                last_mode = mode
                quality = "mode_switch"
            if snap_age > 90:
                quality = "stale_snapshot"
                log.warning("HA snapshot is %.0fs old, freezing", snap_age)

            usable = (quality == "ok" and now >= freeze_until)
            # Record this frame into the rolling history used by confirm_taken.
            # 'switch' marks the exact frame a day/night transition happened.
            h = STATE["history"]
            boxes = STATE["parcel_boxes_by_mode"].get(mode)
            cleared = (usable and STATE["state"] == "present"
                       and STATE["presence_verified"]
                       and parcel_cleared(r.get("changed"), boxes))
            h.append({"ts": now, "mode": mode, "cand": bool(r["candidate"]),
                      "score": r["score"], "blobs": r["blobs"], "usable": usable,
                      "empty_usable": can_count_empty(usable, quality, r),
                      "parcel_cleared": cleared,
                      "has_parcel_boxes": bool(boxes),
                      "centroid": r.get("centroid"),
                      "switch": (mode != last_mode_before if last_mode_before is not None
                                 else False)})
            max_h = int(CFG.get("history_max_frames", 240))
            if len(h) > max_h:
                del h[:-max_h]

            if not usable:
                STATE["area_samples"].clear()
            if mode != last_mode_before:
                select_pile(STATE, mode)
            if usable:
                if r["candidate"]:
                    STATE["present_streak"] += 1
                    STATE["absent_streak"] = 0
                else:
                    STATE["absent_streak"] += 1
                    STATE["present_streak"] = 0

                cool = now - float(STATE["last_event"]) >= float(CFG["event_min_interval_s"])
                if STATE["state"] == "absent" and cool and r["candidate"] and now >= vlm_reject_until:
                    # Stillness-based arrived: a parcel must stay put across a
                    # window of frames, not just score high once (person walking
                    # past would otherwise false-trigger).
                    arrived, areason = confirm_arrived(STATE["history"], now)
                    if arrived:
                        vlm_ok, vlm_info = vlm_verify_parcel(img, "arrived")
                        if vlm_info != "disabled":
                            with state_lock:
                                latest["vlm_last"] = vlm_info
                        if not vlm_ok:
                            vlm_reject_until = now + float(CFG.get("vlm_reject_cooldown_s", 600))
                            STATE["history"] = []
                            STATE["present_streak"] = 0
                            log.info("Suppressed false arrived via VLM (%s); cooling %.0fs",
                                     vlm_info, CFG.get("vlm_reject_cooldown_s", 600))
                            arrived = False
                    if arrived:
                        STATE["state"] = "present"
                        STATE["presence_verified"] = True
                        STATE["arrived_at"] = now_str()
                        STATE["event_seq"] += 1
                        STATE["last_event"] = now
                        STATE["history"] = []  # start collecting taken-evidence fresh
                        STATE["taken_reason"] = ""
                        STATE["pile_by_mode"] = {mode: [r["total_area"], r["blobs"]]}
                        STATE["score_by_mode"] = {mode: r["score"]}
                        STATE["parcel_boxes_by_mode"] = {mode: list(r.get("blob_boxes", []))}
                        select_pile(STATE, mode)
                        event = "arrived"
                        log.info("EVENT arrived (seq=%d) %s", STATE["event_seq"], areason)
                elif STATE["state"] == "present":
                    if not STATE["presence_verified"] and confirm_arrived(h, now)[0]:
                        STATE["presence_verified"] = True
                    samples = STATE["area_samples"]
                    more = False
                    if not r["candidate"] or not r["centroid"]:
                        samples.clear()
                    else:
                        samples.append((now, r["total_area"], r["blobs"], r["centroid"], r["score"]))
                        del samples[:-int(CFG.get("more_max_samples", 60))]
                        more, area, count, mreason = confirm_more(
                            samples, STATE["area_baseline"], STATE["nb_baseline"], now,
                            STATE["score_by_mode"].get(mode))
                        if cool or not more:
                            STATE["area_baseline"] = area
                            STATE["nb_baseline"] = count
                            if area > 0:
                                STATE["pile_by_mode"][mode] = [area, count]
                                if mode not in STATE["score_by_mode"]:
                                    STATE["score_by_mode"][mode] = r["score"]
                                elif not more and mreason.startswith("ratio="):
                                    # Track slow ambient light drift just like area_baseline does.
                                    STATE["score_by_mode"][mode] = round(
                                        STATE["score_by_mode"][mode] * 0.9 + r["score"] * 0.1, 3)
                                if r.get("blob_boxes"):
                                    STATE["parcel_boxes_by_mode"].setdefault(mode, list(r["blob_boxes"]))
                    if more and cool and STATE["presence_verified"] and now >= vlm_reject_until:
                        vlm_ok, vlm_info = vlm_verify_parcel(img, "more")
                        if vlm_info != "disabled":
                            with state_lock:
                                latest["vlm_last"] = vlm_info
                        if not vlm_ok:
                            vlm_reject_until = now + float(CFG.get("vlm_reject_cooldown_s", 600))
                            samples.clear()
                            log.info("Suppressed false arrived(more) via VLM (%s); cooling %.0fs",
                                     vlm_info, CFG.get("vlm_reject_cooldown_s", 600))
                            more = False
                    if more and cool and STATE["presence_verified"] and now >= vlm_reject_until:
                        samples.clear()
                        # Other modes still describe the old pile.
                        STATE["pile_by_mode"] = {mode: [area, count]}
                        STATE["score_by_mode"] = {mode: r["score"]}
                        STATE["parcel_boxes_by_mode"] = {mode: list(r.get("blob_boxes", []))}
                        # A new parcel appeared on top of / beside the pile.
                        STATE["event_seq"] += 1
                        STATE["last_event"] = now
                        STATE["arrived_at"] = now_str()
                        event = "arrived"
                        log.info("EVENT arrived(more) (seq=%d) %s",
                                 STATE["event_seq"], mreason)
                    confirmed, reason = confirm_taken(STATE["history"], now)
                    STATE["taken_reason"] = reason
                    if confirmed and STATE["presence_verified"]:
                        if now < vlm_taken_reject_until:
                            confirmed = False
                            STATE["taken_reason"] = "vlm_taken_cooldown"
                        else:
                            vlm_ok, vlm_info = vlm_verify_parcel(img, "taken")
                            if vlm_info != "disabled":
                                with state_lock:
                                    latest["vlm_last"] = vlm_info
                            if not vlm_ok:
                                vlm_taken_reject_until = now + float(CFG.get("vlm_reject_cooldown_s", 600))
                                STATE["history"] = []
                                STATE["absent_streak"] = 0
                                STATE["taken_reason"] = "vlm_still_present"
                                log.info("Suppressed false taken via VLM (%s); cooling %.0fs",
                                         vlm_info, CFG.get("vlm_reject_cooldown_s", 600))
                                confirmed = False
                    if confirmed:
                        STATE["state"] = "absent"
                        if STATE["presence_verified"]:
                            STATE["taken_at"] = now_str()
                            STATE["event_seq"] += 1
                            STATE["last_event"] = now
                            event = "taken"
                            log.info("EVENT taken (seq=%d) %s", STATE["event_seq"], reason)
                        else:
                            log.info("Cleared unverified legacy presence without notification")
                        STATE["pile_by_mode"].clear()
                        STATE["score_by_mode"].clear()
                        STATE["parcel_boxes_by_mode"].clear()
                        STATE["presence_verified"] = False
                        STATE["history"] = []
                        STATE["area_baseline"] = 0
                        STATE["area_samples"] = []
                        STATE["nb_baseline"] = -1

                # Slowly adapt the baseline only while the door is clearly empty.
                b = BASELINES[mode]
                if (STATE["state"] == "absent" and not r["candidate"]
                        and r["score"] < CFG["candidate_score"] * 0.3):
                    stable = (r["diff"] < 8) & (MASK > 0)
                    a = float(CFG["baseline_alpha"])
                    b[stable] = b[stable] * (1 - a) + r["cur_n"][stable] * a
                    BASELINES[mode] = b
                if now - last_baseline_save > float(CFG["baseline_save_every_s"]):
                    save_baseline(mode, BASELINES[mode])
                    last_baseline_save = now

            if event:
                save_state(STATE)
            elif int(now) % 60 < interval:
                save_state(STATE)

            jpg = encode_jpeg(img)
            dbg_jpg = (cv2.imencode(".jpg", r["debug"])[1].tobytes()
                       if r["debug"] is not None else b"")
            with state_lock:
                latest.update({"jpg": jpg, "debug": dbg_jpg,
                               "score": r["score"], "mode": mode,
                               "quality": quality, "candidate": r["candidate"],
                               "blobs": r["blobs"], "sat": round(r["sat"], 1),
                               "last_check": now_str(), "event": event,
                               "grab_source": grab_src})

            if event:
                # Snapshot first, then notify, so the push always has its image.
                uploader.put(jpg, "door_package_last.jpg")
                post_to_ha({"event": event, "state": STATE["state"],
                            "seq": STATE["event_seq"],
                            "arrived_at": STATE["arrived_at"],
                            "taken_at": STATE["taken_at"],
                            "score": r["score"], "mode": mode,
                            "last_check": now_str()})
            if now - last_heartbeat > 60:
                post_to_ha({"event": "", "state": STATE["state"],
                            "seq": STATE["event_seq"], "score": r["score"],
                            "mode": mode, "quality": quality,
                            "last_check": now_str()}, retries=1)
                last_heartbeat = now

            log.info("mode=%s sat=%.1f score=%.2f cand=%s blobs=%d q=%s "
                     "state=%s p%d/a%d seq=%d",
                     mode, r["sat"], r["score"], r["candidate"], r["blobs"],
                     quality, STATE["state"], STATE["present_streak"],
                     STATE["absent_streak"], STATE["event_seq"])
        except Exception as e:
            log.exception("cycle failed: %s", e)
            with state_lock:
                latest["quality"] = "error"
        time.sleep(max(0.5, interval - (time.time() - t0)))


if __name__ == "__main__":
    main()
