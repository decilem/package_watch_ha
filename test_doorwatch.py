"""Run with python -m unittest, without camera or container dependencies."""
import ast
import json
from pathlib import Path
import unittest

root = Path(__file__).parent
CFG = json.loads((root / "config.example.json").read_text())
tree = ast.parse((root / "doorwatch.py").read_text(encoding="utf8"))
tree.body = [n for n in tree.body if isinstance(n, ast.FunctionDef)
             and n.name.startswith("confirm_")]
exec(compile(tree, "doorwatch.py", "exec"))


class WatchTests(unittest.TestCase):
    def test_empty(self):
        for mode in ("night", "day"):
            h = [dict(ts=i*30, mode=mode, usable=True, switch=False, cand=False)
                 for i in range(6)]
            h[0]["cand"] = True
            self.assertTrue(confirm_taken(h, 150)[0])
            self.assertFalse(confirm_taken(h[:-1], 120)[0])
            for change in (dict(cand=True), dict(usable=False), dict(switch=True),
                           dict(ts=61), dict(mode="other")):
                trial = h.copy()
                trial[3] = dict(h[3], **change)
                self.assertFalse(confirm_taken(trial, 150)[0])
            if mode == "night":
                h[-1].update(blobs=1, score=1.4)
                self.assertFalse(confirm_taken(h, 150)[0])

    def test_growth(self):
        def added(areas, counts=(1,1,1,1), drift=0):
            samples = [(i*30, a, counts[i], (i*drift, 10))
                       for i, a in enumerate(areas)]
            return confirm_more(samples, 1000, 1, 90)[0]
        self.assertTrue(added([2200]*4))
        self.assertTrue(added([1000]*4, [2]*4))
        self.assertFalse(added([1000]*3 + [32000]))
        self.assertFalse(added([1000]*4, [1,1,2,1]))
        self.assertFalse(added([2200]*4, drift=15))
        self.assertFalse(added([2200]*3))

    def test_arrival(self):
        h = [dict(ts=i*30, usable=True, cand=True, centroid=(11,12)) for i in range(4)]
        self.assertTrue(confirm_arrived(h, 90)[0])
        h[-1]["usable"] = False
        self.assertFalse(confirm_arrived(h, 90)[0])
