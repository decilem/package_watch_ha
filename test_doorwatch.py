"""Run with python -m unittest, without camera or container dependencies."""
import ast
import json
import logging
import re
from pathlib import Path
import unittest

root = Path(__file__).parent
CFG = json.loads((root / "config.example.json").read_text())
W,H = CFG["work"]
log = logging.getLogger("test_doorwatch")
tree = ast.parse((root / "doorwatch.py").read_text(encoding="utf8"))
# Exercise the actual transition block without I/O or notification delivery.
transition = next(n for n in ast.walk(tree) if isinstance(n, ast.If)
                  and isinstance(n.test, ast.Name) and n.test.id == "usable")
end = next(i for i, node in enumerate(transition.body)
           if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name)
           and node.targets[0].id == "b")
transition = compile(ast.Module(transition.body[:end], type_ignores=[]), "doorwatch.py", "exec")
tree.body = [n for n in tree.body if isinstance(n, ast.FunctionDef)
             and (n.name.startswith("confirm_") or n.name in ("is_candidate", "new_state", "select_pile", "can_count_empty", "parcel_cleared", "is_illumination_blob", "parse_vlm_result", "vlm_verify_parcel"))]
exec(compile(tree, "doorwatch.py", "exec"))


class WatchTests(unittest.TestCase):
    def test_empty(self):
        step = CFG["grab_interval_s"]
        n_ok = CFG["taken_min_usable"]
        span = CFG["taken_min_span_s"]
        need = max(n_ok, span // step + 1)
        for mode in ("night", "day"):
            h = [dict(ts=i*step, mode=mode, usable=True, switch=False, cand=False)
                 for i in range(need + 1)]
            h[0]["cand"] = True
            last_ts = h[-1]["ts"]
            self.assertTrue(confirm_taken(h, last_ts)[0])
            self.assertFalse(confirm_taken(h[:-1], last_ts - step)[0])
            for change in (dict(cand=True), dict(usable=False), dict(switch=True),
                           dict(ts=h[3]["ts"] + 1), dict(mode="other")):
                trial = h.copy()
                trial[3] = dict(h[3], **change)
                if "ts" in change:
                    trial[3]["ts"] = h[3]["ts"] - int(step * 2)
                self.assertFalse(confirm_taken(trial, last_ts)[0])
            if mode == "night":
                h[-1].update(blobs=1, score=1.4)
                self.assertFalse(confirm_taken(h, last_ts)[0])

    def test_growth(self):
        step = CFG["grab_interval_s"]
        n = max(CFG["more_min_samples"], CFG["more_min_span_s"] // step + 1)
        def added(areas, counts=None, drift=0):
            counts = counts or [1] * len(areas)
            samples = [(i*step, a, counts[i], (i*drift, 10))
                       for i, a in enumerate(areas)]
            return confirm_more(samples, 1000, 1, (len(areas)-1)*step)[0]
        self.assertTrue(added([2200]*n))
        self.assertFalse(added([1000]*n, [2]*n))
        self.assertFalse(added([1000]*(n-1) + [32000]))
        self.assertFalse(added([1000]*n, [1]*(n-2) + [2, 1]))
        self.assertFalse(added([2200]*n, drift=15))
        self.assertFalse(added([2200]*(n-2)))

    def test_arrival(self):
        step = CFG["grab_interval_s"]
        n = max(CFG["arrived_min_cand"], CFG["arrived_min_span_s"] // step + 1)
        h = [dict(ts=i*step, usable=True, cand=True, centroid=(11,12)) for i in range(n)]
        self.assertTrue(confirm_arrived(h, (n-1)*step)[0])
        h[-1]["usable"] = False
        self.assertFalse(confirm_arrived(h, (n-1)*step)[0])

    def test_small_parcel(self):
        box = (833, 1, 124, 95, 38, 38, 142, 113)
        self.assertTrue(is_candidate(1.58, [box]))
        self.assertFalse(is_candidate(0.03, []))
        self.assertFalse(is_candidate(1.58, [(440, 1, 0, 0, 15, 45, 7, 22)]))
        self.assertFalse(is_candidate(1.58, [(200, 1, 0, 0, 15, 15, 7, 7)]))

    def test_replay(self):
        import logging
        step = CFG["grab_interval_s"]
        n_arr = max(CFG["arrived_min_cand"], CFG["arrived_min_span_s"] // step + 1)
        n_tak = max(CFG["taken_min_usable"], CFG["taken_min_span_s"] // step + 1) + 1
        for legacy in (True, False):
            state = new_state()
            if legacy:
                state["state"] = "present"
            events = []
            seq_vis = [False]*n_tak if legacy else [True]*n_arr + [False]*n_tak
            for i, visible in enumerate(seq_vis):
                now = 1000 + i*step
                h = state["history"]
                center = (142,113) if visible else None
                h.append(dict(ts=now, cand=visible, centroid=center, usable=True,
                              mode="night", switch=False))
                r = dict(score=1.59 if visible else 0, candidate=visible, centroid=center, blobs=int(visible), total_area=833)
                env = dict(globals(), mode="night", STATE=state, event="", r=r, h=h, now=now,
                           now_str=lambda: str(now), log=logging.getLogger(),
                           vlm_reject_until=0.0, vlm_taken_reject_until=0.0, img=None)
                exec(transition, env)
                if env["event"]:
                    events.append(env["event"])
            self.assertEqual(events, [] if legacy else ["arrived", "taken"])
            self.assertEqual(state["state"], "absent")

    def test_light_cycle(self):
        import logging
        step = CFG["grab_interval_s"]
        n_more = max(CFG["more_min_samples"], CFG["more_min_span_s"] // step + 1)
        state = new_state()
        state.update(state="present", presence_verified=True, event_seq=11,
                     score_by_mode={"night": 1.59}, pile_by_mode={"night": [833, 1]})
        select_pile(state, "day")
        self.assertEqual(state["nb_baseline"], -1)
        state = json.loads(json.dumps(state))
        select_pile(state, "night")
        self.assertEqual(state["nb_baseline"], 1)
        events = []
        for i in range(n_more + 12):
            now = 1000 + i*step
            r = dict(score=2.97, candidate=True, centroid=(142,113), blobs=2, total_area=1540)
            h = state["history"]
            h.append(dict(ts=now, cand=True, usable=True, switch=False, mode="night"))
            env = dict(globals(), mode="night", STATE=state, event="", r=r, h=h,
                       now=now, now_str=lambda: str(now), log=logging.getLogger(),
                       vlm_reject_until=0.0, vlm_taken_reject_until=0.0, img=None)
            exec(transition, env)
            if env["event"]:
                events.append((i, env["event"]))
        self.assertEqual(events, [(n_more - 1, "arrived")])
        self.assertEqual(state["event_seq"], 12)
        self.assertEqual(state["pile_by_mode"]["night"][1], 2)

    def test_empty_during_switch_freeze(self):
        step = CFG["grab_interval_s"]
        h = []
        for t in range(0, 151, step):
            r = dict(candidate=False, score=0.05, blobs=0)
            quality = "mode_switch" if t == 0 else "ok"
            h.append(dict(ts=t, usable=t >= 150, switch=t == 0, mode="night",
                          empty_usable=can_count_empty(t >= 150, quality, r), cand=False))
        self.assertTrue(confirm_taken(h, 150)[0])
        for quality, changes in (("stale_snapshot", {}), ("blurry", {}),
                                 ("ok", {"blobs": 1}), ("ok", {"score": 1.1}),
                                 ("ok", {"candidate": True})):
            trial = [dict(row) for row in h]
            trial[-2]["empty_usable"] = can_count_empty(False, quality, dict(r, **changes))
            self.assertFalse(confirm_taken(trial, 150)[0])

    def test_one_delivery_contour_split(self):
        step = CFG["grab_interval_s"]
        n = max(CFG["more_min_samples"], CFG["more_min_span_s"] // step + 1)
        scores = ([12.87, 13.13, 14.12, 13.03] * 3)[:n]
        for area in (8000, 9500, 14000):
            samples = [(i*step, area, 4, (142,113), score)
                       for i, score in enumerate(scores)]
            self.assertFalse(confirm_more(samples, 8000, 2, (n-1)*step, 12.75)[0])

    def test_sill(self):
        self.assertTrue(is_candidate(.40, [(285,1,110,30,26,18,123,36)]))
        self.assertFalse(is_candidate(.40, [(285,1,220,30,26,18,233,36)]))
        self.assertFalse(is_candidate(.40, [(285,1,110,30,38,9,123,34)]))
        self.assertFalse(is_candidate(.40, [(190,1,110,30,26,18,123,36)]))

    def test_parcel_region_cleared(self):
        def make_grid(rects):
            g = [[False] * 120 for _ in range(120)]
            for x, y, w, h in rects:
                for yy in range(y, y + h):
                    for xx in range(x, x + w):
                        g[yy][xx] = True
            return g

        # A: Original parcel removed, sunlight patch appears elsewhere.
        step = CFG["grab_interval_s"]
        n_tak = max(CFG["taken_min_usable"], CFG["taken_min_span_s"] // step + 1)
        boxes = [[10, 10, 20, 20]]
        sunlight = make_grid([(80, 80, 25, 25)])
        self.assertTrue(parcel_cleared(sunlight, boxes))
        h = [dict(ts=i * step, mode="day", usable=True, switch=False, cand=True,
                  parcel_cleared=True, blobs=1, score=1.6) for i in range(n_tak)]
        ok, reason = confirm_taken(h, (n_tak - 1) * step)
        self.assertTrue(ok)
        self.assertIn("parcel_cleared", reason)

        # B: Big parcel removed, small parcel remains -> must NOT clear.
        two_boxes = [[10, 10, 30, 30], [50, 10, 10, 10]]
        small_left = make_grid([(52, 12, 6, 6)])
        self.assertFalse(parcel_cleared(small_left, two_boxes))

        # C: Empty recorded boxes -> never claim cleared.
        self.assertFalse(parcel_cleared(make_grid([]), []))

        # D: State transition replay with sunlight interference after removal.
        import logging
        n_arr = max(CFG["arrived_min_cand"], CFG["arrived_min_span_s"] // step + 1)
        state = new_state()
        events = []
        for i in range(n_arr + n_tak):
            now = 1000 + i * step
            present_frame = i < n_arr
            grid = make_grid([(10, 10, 20, 20)]) if present_frame else sunlight
            cleared = (state["state"] == "present" and state["presence_verified"]
                       and parcel_cleared(grid, state["parcel_boxes_by_mode"].get("day")))
            h = state["history"]
            h.append(dict(ts=now, mode="day", usable=True, switch=False, cand=True,
                          parcel_cleared=cleared, centroid=(20, 20) if present_frame else (92, 92),
                          blobs=1, score=9.2 if present_frame else 1.6))
            r = dict(score=9.2 if present_frame else 1.6, candidate=True,
                     centroid=(20, 20) if present_frame else (92, 92),
                     blobs=1, total_area=400 if present_frame else 625,
                     blob_boxes=[[10, 10, 20, 20]] if present_frame else [[80, 80, 25, 25]],
                     changed=grid)
            env = dict(globals(), mode="day", STATE=state, event="", r=r, h=h, now=now,
                       now_str=lambda: str(now), log=logging.getLogger(),
                       vlm_reject_until=0.0, vlm_taken_reject_until=0.0, img=None)
            exec(transition, env)
            if env["event"]:
                events.append(env["event"])
        self.assertEqual(events, ["arrived", "taken"])
        self.assertEqual(state["state"], "absent")
        self.assertEqual(state["parcel_boxes_by_mode"], {})

    def test_day_taken_hold_and_sill_ratio(self):
        # 2026-12-17 14:22 regression: sill parcel ~47x22 (w/h=2.14) must stay candidate,
        # and even if cand drops to False while blobs remain and parcel box is not cleared,
        # daytime confirm_taken must NOT false-trigger.
        self.assertTrue(is_candidate(0.95, [(560, 1, 102, 30, 47, 22, 125, 41)]))
        # 2026-12-16 09:21 regression: low-score ambient patch (1.15) outside sill is rejected.
        self.assertFalse(is_candidate(1.15, [(500, 1, 200, 150, 25, 25, 212, 162)]))
        step = CFG["grab_interval_s"]
        n_tak = max(CFG["taken_min_usable"], CFG["taken_min_span_s"] // step + 1)
        h = [dict(ts=i * step, mode="day", usable=True, switch=False, cand=False,
                  blobs=1, score=0.98, parcel_cleared=False, has_parcel_boxes=True)
             for i in range(n_tak)]
        self.assertFalse(confirm_taken(h, (n_tak - 1) * step)[0])

    def test_score_drift_tracks_ambient_light(self):
        # 2026-12-16 10:10 regression: gradual ambient score rise in present state must
        # nudge score_by_mode so a later contour split does not false-trigger more.
        import logging
        step = CFG["grab_interval_s"]
        state = new_state()
        state.update(state="present", presence_verified=True, event_seq=46,
                     last_event=0.0, area_baseline=1500.0, nb_baseline=3,
                     pile_by_mode={"night": [1500.0, 3]},
                     score_by_mode={"night": 1.24})
        events = []
        for i in range(25):
            now = 1000 + i * step
            sc = 1.24 + i * 0.15
            r = dict(score=round(sc, 2), candidate=True, centroid=(140, 110),
                     blobs=3, total_area=1550, blob_boxes=[[120, 90, 40, 40]])
            h = state["history"]
            h.append(dict(ts=now, mode="night", usable=True, switch=False, cand=True,
                          blobs=3, score=r["score"]))
            env = dict(globals(), mode="night", STATE=state, event="", r=r, h=h,
                       now=now, now_str=lambda: str(now), log=logging.getLogger(),
                       vlm_reject_until=0.0, vlm_taken_reject_until=0.0, img=None)
            exec(transition, env)
            if env["event"]:
                events.append(env["event"])
        self.assertEqual(events, [])
        self.assertGreater(state["score_by_mode"]["night"], 3.0)

    def test_illumination_blob_filter(self):
        # 1. Sunlight brightening textured tiles: high NCC (~1.0), very few new edges -> filtered.
        tile = [80 + (i % 10) * 6 for i in range(400)]
        sunlit = [min(255, int(v * 1.35 + 20)) for v in tile]
        self.assertTrue(is_illumination_blob(tile, sunlit, new_edge_px=4, bw_=20, bh_=20))

        # 2. Soft shadow on flat surface: almost zero new edges, smooth interior -> filtered.
        flat_bg = [120] * 400
        soft_shadow = [85 + (i % 3) for i in range(400)]
        self.assertTrue(is_illumination_blob(flat_bg, soft_shadow, new_edge_px=2, bw_=20, bh_=20))

        # 3. Real textured parcel replacing tile pattern: low NCC, strong new edges -> kept.
        parcel = [50 if (i // 20 + i % 20) % 2 == 0 else 190 for i in range(400)]
        self.assertFalse(is_illumination_blob(tile, parcel, new_edge_px=45, bw_=20, bh_=20))

        # 4. Solid-color parcel bag on flat floor: smooth interior but sharp perimeter edges -> kept.
        solid_bag = [220] * 400
        self.assertFalse(is_illumination_blob(flat_bg, solid_bag, new_edge_px=35, bw_=20, bh_=20))

    def test_vlm_parser_and_fallback(self):
        self.assertEqual(parse_vlm_result('{"has_parcel": false, "count": 0, "reason": "阳光"}')["has_parcel"], False)
        self.assertEqual(parse_vlm_result('```json\n{"has_parcel": true, "count": 2, "reason": "纸箱"}\n```')["count"], 2)
        self.assertIsNone(parse_vlm_result(""))
        self.assertIsNone(parse_vlm_result("not json"))

        old_cfg = dict(CFG)
        try:
            CFG.update(vlm_verify=True, vlm_url="http://test/v1", vlm_models=["gemini-4-hydrogen", "ds-fast", "ds-pro"], vlm_fail_open=True)
            tried = []
            def fake_call(model, prompt, b64):
                tried.append(model)
                if model == "gemini-4-hydrogen":
                    raise RuntimeError("503 unavailable")
                if model == "ds-fast":
                    return ""
                return '{"has_parcel": false, "count": 0, "reason": "仅阳光阴影"}'
            ok, info = vlm_verify_parcel(None, "arrived", caller=fake_call)
            self.assertFalse(ok)
            self.assertEqual(tried, ["gemini-4-hydrogen", "ds-fast", "ds-pro"])
            self.assertIn("reject(ds-pro", info)

            # All models fail -> fail_open returns True.
            ok2, info2 = vlm_verify_parcel(None, "arrived", caller=lambda m, p, b: (_ for _ in ()).throw(TimeoutError()))
            self.assertTrue(ok2)
            self.assertIn("fallback(", info2)

            # Taken verification: parcel still present -> allow=False; empty -> allow=True.
            allow_t1, info_t1 = vlm_verify_parcel(None, "taken", caller=lambda m, p, b: '{"has_parcel": true, "count": 1, "reason": "纸箱仍在"}')
            self.assertFalse(allow_t1)
            self.assertIn("reject_taken(", info_t1)
            allow_t2, info_t2 = vlm_verify_parcel(None, "taken", caller=lambda m, p, b: '{"has_parcel": false, "count": 0, "reason": "已清空"}')
            self.assertTrue(allow_t2)
            self.assertIn("confirm_taken(", info_t2)
        finally:
            CFG.clear()
            CFG.update(old_cfg)

    def test_taken_high_score_floor(self):
        # 2026-12-29 10:18 regression: score=2.96 with blobs=0 and parcel_cleared=False must NOT trigger taken.
        step = CFG["grab_interval_s"]
        n_tak = max(CFG["taken_min_usable"], CFG["taken_min_span_s"] // step + 1)
        h = [dict(ts=i * step, mode="day", usable=True, switch=False, cand=False,
                  blobs=0, score=2.96, parcel_cleared=False) for i in range(n_tak)]
        self.assertFalse(confirm_taken(h, (n_tak - 1) * step)[0])
