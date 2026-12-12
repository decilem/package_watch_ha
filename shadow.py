"""72-hour, log-only trial. Mount /app read-only and /trial writable."""
import hashlib
import json
import subprocess
import time
from pathlib import Path

import doorwatch as d

OUT = Path("/trial")
PERIOD = 10
DURATION = 72 * 3600


def capture():
    # Never log ffmpeg arguments (the camera URL contains credentials).
    p = subprocess.run([d.FFMPEG, "-loglevel", "quiet", "-rtsp_transport", "tcp",
                        "-i", d.RTSP, "-frames:v", "1", "-f", "image2pipe",
                        "-vcodec", "mjpeg", "-"], stdout=subprocess.PIPE,
                       stderr=subprocess.DEVNULL, timeout=8)
    if p.returncode or not p.stdout:
        raise ValueError("frame")
    img = d.cv2.imdecode(d.np.frombuffer(p.stdout, d.np.uint8), 1)
    return img, hashlib.sha256(p.stdout).digest()


def configure(fast):
    d.CFG.update(grab_interval_s=10, arrived_min_cand=5, more_min_samples=6,
                 taken_min_usable=6, arrived_min_span_s=40 if fast else 90,
                 more_min_span_s=50 if fast else 90, taken_min_span_s=50 if fast else 120,
                 taken_after_switch_s=30 if fast else 60)


class Trial:
    def __init__(self, production):
        self.state = production["state"]
        self.piles = dict(production.get("pile_by_mode", {}))
        self.mode = None
        self.freeze = 0
        self.rows = []
        self.last = 0

    def step(self, now, r):
        mode = r["mode"]
        if mode != self.mode:
            if self.mode:
                self.freeze = now + 150
            self.mode = mode
            self.rows.clear()
        if r["quality"] != "ok" or r["score"] >= 15:
            self.rows.clear()
            return "blocked"
        if self.rows and now - self.rows[-1]["ts"] > 16:
            self.rows.clear()
        cand = r["candidate"]
        if self.rows and self.rows[-1]["cand"] != cand:
            self.rows.clear()
        self.rows.append(dict(ts=now, mode=mode, usable=True, switch=False,
                              cand=cand, centroid=r["centroid"], blobs=r["blobs"],
                              score=r["score"], area=r["total_area"]))
        self.rows = self.rows[-19:]
        tail = self.rows[-(5 if cand and self.state == "absent" else 6):]
        span = now - tail[0]["ts"]
        if cand:
            areas = [h["area"] for h in tail]
            stable = (len({h["blobs"] for h in tail}) == 1 and
                      max(areas) <= min(areas)*1.25 and
                      all(max(a)-min(a) <= 12 for a in zip(*(h["centroid"] for h in tail))))
        else:
            stable = all(not h["blobs"] and h["score"] < 0.3 for h in tail)
        fast = stable and len(tail) >= 3 and (not self.freeze or mode in self.piles
                                              or self.state == "absent")
        if now < self.freeze and not (fast and span >= 30):
            return "freeze"
        if now >= self.freeze:
            self.freeze = 0
        configure(fast)
        event = ""
        if cand and self.state == "absent":
            if d.confirm_arrived(self.rows, now)[0]:
                self.state = "present"
                self.piles = {mode: [r["total_area"], r["blobs"]]}
                event = "arrived"
        elif self.state == "present" and not cand:
            if d.confirm_taken(self.rows, now)[0]:
                self.state = "absent"
                self.piles.clear()
                event = "taken"
        elif cand:
            samples = [(h["ts"],h["area"],h["blobs"],h["centroid"]) for h in self.rows]
            more, area, count, reason = d.confirm_more(samples, *self.piles.get(mode, (0,-1)), now)
            if more:
                self.piles = {mode: [area, count]}
                event = "more"
            elif area > 0:
                self.piles[mode] = [area, count]
        if event:
            self.rows.clear()
        return event or ("fast" if fast else "normal")


def run():
    start = OUT / "start"
    if not start.exists():
        start.write_text(str(time.time()))
    end = float(start.read_text()) + DURATION
    trial = Trial(d.load_state())
    prev = None
    failures = 0
    while time.time() < end:
        t = time.time()
        record = {"time": d.now_str(), "ts": round(t, 2)}
        try:
            prod = json.loads((d.APP / "state.json").read_text())
            record.update(seq=prod["event_seq"], live=prod["state"], live_ts=prod["last_event"])
            img, digest = capture()
            if digest == prev:
                raise ValueError("duplicate")
            prev = digest
            if any(b is None for b in d.BASELINES.values()):
                raise RuntimeError("missing baseline")
            r = d.analyze(img, d.BASELINES, d.MASK, d.WEIGHT)
            action = trial.step(t, r)
            record.update(shadow=trial.state, action=action, mode=r["mode"], score=r["score"],
                          blobs=r["blobs"], quality=r["quality"], area=r["total_area"])
            failures = 0
        except Exception as exc:
            trial.rows.clear()
            failures += 1
            record["error"] = type(exc).__name__
        record["elapsed"] = round(time.time()-t, 2)
        with (OUT / "comparison.jsonl").open("a") as f:
            f.write(json.dumps(record)+"\n")
        if failures >= 12:
            break
        time.sleep(max(0.5, PERIOD-(time.time()-t)))


if __name__ == "__main__":
    run()
