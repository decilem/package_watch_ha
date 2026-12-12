"""Run in the camera container with python replay_shadow.py. No camera access."""
from shadow import Trial

trial = Trial({"state":"absent"})
events = []
for i in range(34):
    n = 1 if i < 8 else 2 if i < 18 else 0
    light = i in (8, 18)
    frame = dict(mode="day" if light else "night", quality="ok",
                 score=32 if light else (1.59*n if n else .04),
                 candidate=bool(n), centroid=(142,113) if n else None,
                 blobs=n, total_area=833*n)
    action = trial.step(1000+i*10, frame)
    if action in ("arrived", "more", "taken"):
        events.append((i*10, action))
assert events == [(40, "arrived"), (140, "more"), (240, "taken")], events
print(events)
for i in range(12):
    frame.update(score=1.6, blobs=1, total_area=833, candidate=True,
                 centroid=(100+30*(i%2),110))
    assert trial.step(1400+i*10, frame) != "arrived"
assert trial.state == "absent"
print("moving object rejected")
