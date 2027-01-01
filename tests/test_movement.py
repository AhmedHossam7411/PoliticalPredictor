"""Tests for movement events, human coding, agreement and baselines.

Run from the project folder:
    python -m unittest tests.test_movement -v
The body is made up here: a speaker facing the camera whose wrists follow given paths.
"""
from __future__ import annotations

import math
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

from predictor import movement as mv
from predictor import movement_store as ms

W, H = 1000, 1000      # picture; shoulders 200 px (0.4 m) apart


def _raw(seconds: float, left=None, right=None, nose=None, hide=None, shot=None, elbow_jump=()) -> dict:
    """`left(t)`/`right(t)` give a wrist as (x, y, z) in shoulder widths from mid-shoulder:
    x to the picture's right (the speaker's left), y down, z away from the camera."""
    p = mv.Poses()
    p.size = (W, H)
    rest = {15: (0.6, 1.3, 0.0), 16: (-0.6, 1.3, 0.0)}
    for i in range(int(seconds * mv.FPS)):
        t = i / mv.FPS
        at = {0: nose(t) if nose else (0, -0.6, 0), 11: (0.5, 0, 0), 12: (-0.5, 0, 0), 13: (0.6, 0.7, 0),
              14: (-0.6, 0.7, 0), 15: left(t) if left else rest[15], 16: right(t) if right else rest[16],
              23: (0.35, 1.5, 0), 24: (-0.35, 1.5, 0)}
        if any(a <= t < b for a, b in elbow_jump):
            at[13] = (1.4, 0.0, 0)
        lm, world = np.zeros((33, 5)), np.zeros((33, 3))
        for k, (x, y, z) in at.items():
            lm[k] = (0.5 + 0.2 * x, 0.4 + 0.2 * y, 0.2 * z, 0.99, 0.99)
            world[k] = (0.4 * x, 0.4 * y, 0.4 * z)
        for k in (hide(t) if hide else ()):
            lm[k, 3] = 0.1
        p.add(t, shot(t) if shot else 0, lm, world)
    return p.arrays()


def _go(t, start, seconds, a, b):
    """From a to b, smoothly, beginning at `start`."""
    u = min(1.0, max(0.0, (t - start) / seconds))
    u = u * u * (3 - 2 * u)
    return tuple(x + (y - x) * u for x, y in zip(a, b))


REST_R, REST_L = (-0.6, 1.3, 0.0), (0.6, 1.3, 0.0)


class Events(unittest.TestCase):
    def only(self, raw) -> dict:
        ev = mv.propose(raw)["events"]
        self.assertEqual(len(ev), 1, ev)
        return ev[0]

    def test_still_speaker(self):
        r = mv.propose(_raw(20))
        self.assertEqual(r["events"], [])
        self.assertEqual(r["profile"]["gpm"], 0)

    def test_directions_are_the_speakers_own(self):
        for to, code in (((-1.6, 1.3, 0), 3), ((-0.6, 0.7, -1.0), 1), ((-0.6, 0.7, 1.0), 2),
                         ((0.4, 1.3, 0), 4), ((-1.4, 1.3, -0.8), 5), ((-0.6, 0.3, 0), 9)):
            with self.subTest(code=code):
                e = self.only(_raw(8, right=lambda t: _go(t, 3, 0.8, REST_R, to)))
                self.assertEqual((e["direction"], e["laterality"], e["regions"]), (code, "R", ["RA"]))
                self.assertTrue(2.8 <= e["start"] <= 3.3 and 3.5 <= e["end"] <= 4.0, e)
                self.assertEqual("depth" in e["limits"], code in (1, 2, 5))

    def test_movement_straight_at_the_camera_is_missed(self):
        # A known limit of one camera, stated in the codebook: the picture hardly changes.
        self.assertEqual(mv.propose(_raw(8, right=lambda t: _go(t, 3, 0.8, REST_R, (-0.6, 1.3, -1.0))))["events"], [])

    def test_direction_follows_a_turned_body(self):
        # Shoulder line pointing away from the camera: the speaker's left is +z.
        self.assertEqual(mv.direction_of(np.array([0, 0, 1.0]), np.array([0, 0, 1.0]), 0.1), 4)
        self.assertEqual(mv.direction_of(np.array([1.0, 0, 0]), np.array([0, 0, 1.0]), 0.1), 1)

    def test_level_and_reach(self):
        for to, level in (((-1.2, 0.9, 0), 1), ((-0.9, 0.0, 0), 2), ((-0.8, -0.8, 0), 3)):
            e = self.only(_raw(8, right=lambda t: _go(t, 3, 0.8, REST_R, to)))
            self.assertEqual(e["level"], level, to)
        near = self.only(_raw(8, right=lambda t: _go(t, 3, 0.8, REST_R, (-0.3, 0.6, 0))))
        far = self.only(_raw(8, right=lambda t: _go(t, 6, 0.8, REST_R, (-1.9, 0.1, 0))))
        self.assertEqual((near["kinesphere"], far["kinesphere"]), (1, 3))

    def test_both_hands_are_one_event(self):
        e = self.only(_raw(8, left=lambda t: _go(t, 3, 0.8, REST_L, (1.4, 0.6, 0)),
                           right=lambda t: _go(t, 3, 0.8, REST_R, (-1.4, 0.6, 0))))
        self.assertEqual((e["laterality"], e["coordination"], e["symmetry"]), ("B", 1, "mirrored"))

    def test_hidden_hand_is_missing_not_still(self):
        r = mv.propose(_raw(30, right=lambda t: _go(t, 3, 0.8, REST_R, (-1.6, 1.3, 0)), hide=lambda t: (15,)))
        self.assertIn("other_hand_hidden", r["events"][0]["limits"])
        self.assertIsNone(r["profile"]["gpm_left"])
        self.assertIsNone(r["profile"]["gpm_both"])
        self.assertEqual(r["profile"]["gpm_right"], 2.0)

    def test_event_ends_when_the_hand_is_lost(self):
        e = self.only(_raw(8, right=lambda t: _go(t, 3, 2.0, REST_R, (-1.6, -0.9, 0)), hide=lambda t: (16,) if t >= 4 else ()))
        self.assertLess(e["end"], 4.0)

    def test_nothing_crosses_a_cut(self):
        r = mv.propose(_raw(10, right=lambda t: REST_R if t < 5 else (-1.6, 0.0, 0), shot=lambda t: int(t >= 5)))
        self.assertEqual(r["events"], [])

    def test_jump_to_someone_elses_arm(self):
        r = mv.propose(_raw(20, left=lambda t: (1.6, -0.5, 0) if 5 <= t < 6 else REST_L, elbow_jump=[(5, 6)]))
        self.assertTrue(r["events"])
        for e in r["events"]:
            self.assertIn("tracking_jump", e["limits"])
            self.assertEqual(e["confidence"], 0)
        self.assertEqual((r["profile"]["count"], r["profile"]["gpm"]), (0, 0))

    def test_repeated_beats_are_one_event(self):
        beat = lambda t: (-0.8, 0.6 + (0.3 * math.sin(2 * math.pi * 1.2 * t) if 3 <= t < 7 else 0), 0)
        e = self.only(_raw(10, right=beat))
        self.assertGreaterEqual(e["turns"], 3)
        self.assertEqual((e["phrasing"], e["patterns"]), (5, ["repeated_hands"]))

    def test_nodding_and_shaking(self):
        swing = lambda t: 0.12 * math.sin(2 * math.pi * 1.5 * t) if 3 <= t < 5 else 0
        nod = self.only(_raw(10, nose=lambda t: (0, -0.6 + swing(t), 0)))
        shake = self.only(_raw(10, nose=lambda t: (swing(t), -0.6, 0)))
        self.assertEqual((nod["head"], nod["patterns"], shake["head"]), ("nod", ["nodding"], "shake"))

    def test_paths(self):
        a = np.linspace(0, 2 * math.pi, 20)
        line = np.column_stack([np.linspace(0, 1, 8)] * 2)
        self.assertEqual(mv.trajectory_of(line), 1)
        self.assertEqual(mv.trajectory_of(np.column_stack([np.cos(a), np.sin(a)])[:10]), 2)
        self.assertEqual(mv.trajectory_of(np.column_stack([np.cos(a), np.sin(a)])), 3)
        self.assertIsNone(mv.trajectory_of(line[:3]))

    def test_the_computer_never_codes_quality_or_meaning(self):
        r = mv.propose(_raw(8, right=lambda t: _go(t, 3, 0.5, REST_R, (-1.6, 0, 0))))
        e = r["events"][0]
        for key in ("weight", "space", "time", "flow", "expansion", "gesture", "status"):
            self.assertNotIn(key, e)
        self.assertEqual((e["review"], e["initiation"]), ("HUMAN_REVIEW_REQUIRED", "unclear"))
        self.assertEqual(r["versions"]["codebook"], mv.CODEBOOK_VERSION)

    def test_raw_layer(self):
        raw = _raw(2, hide=lambda t: (15,))
        with tempfile.TemporaryDirectory() as d:
            p = mv.Poses()
            p.size = (W, H)
            p.add(0.0, 0, None, None)
            p.add(0.1, 0, raw["lm"][0], raw["world"][0])
            mv.save_raw(Path(d) / "x.npz", p)
            back = mv.load_raw(Path(d) / "x.npz")
        lines = list("".join(mv.landmarks_csv(back)).splitlines())
        self.assertEqual(len(lines), 1 + 33)     # the frame without a body has no rows
        self.assertTrue(lines[1].startswith("1,100,0.100,0,P1,0,0,0.5"))
        sk = mv.skeleton(back)
        self.assertIsNone(sk["frames"][0])
        self.assertIsNone(sk["frames"][1][mv.DRAWN.index(15)])


class Agreement(unittest.TestCase):
    def test_krippendorffs_published_example(self):
        n = None
        coders = ([1, 2, 3, 3, 2, 1, 4, 1, 2, n, n, n], [1, 2, 3, 3, 2, 2, 4, 1, 2, 5, n, 3],
                  [n, 3, 3, 3, 2, 3, 4, 2, 2, 5, 1, n], [1, 2, 3, 3, 2, 4, 4, 1, 2, 5, 1, n])
        units = [list(u) for u in zip(*coders)]
        self.assertAlmostEqual(mv.alpha(units), 0.743, 3)
        self.assertAlmostEqual(mv.alpha(units, True), 0.815, 3)

    def test_no_variation_is_undefined(self):
        self.assertIsNone(mv.alpha([[1, 1], [1, 1]]))


    def test_needs_enough_events_and_counts_corrections_as_movements(self):
        by = lambda n: {str(i): {"A": {"verdict": "confirmed", "level": 1 + i % 3},
                                 "B": {"verdict": "corrected", "level": 1 + i % 3}} for i in range(n)}
        self.assertEqual(mv.agreement(by(9))["level"], {"events": 9, "same": 1.0, "alpha": None, "scale": "ordinal"})
        self.assertEqual(mv.agreement(by(12))["level"]["alpha"], 1.0)
        self.assertEqual(mv.agreement(by(12))["verdict"]["same"], 1.0)


class Store(unittest.TestCase):
    V = "0123456789ab"
    EV = {"id": "RA-00030", "regions": ["RA"], "laterality": "R", "start": 3.0, "end": 3.9}

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.patches = [mock.patch.object(ms, "CODES_PATH", Path(self.dir.name) / "c.json")]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.dir.cleanup()

    def test_coders_work_blind(self):
        ms.save_code(self.V, "A", self.EV, {"verdict": "confirmed", "level": 2, "weight": -1})
        b = ms.view(self.V, "B")
        self.assertEqual((b["mine"], b["others"], b["compare"]), ({}, {"RA-00030": 1}, {}))
        ms.save_code(self.V, "B", self.EV, {"verdict": "confirmed", "level": 3})
        b = ms.view(self.V, "B")
        self.assertEqual(b["compare"]["RA-00030"]["A"]["level"], 2)
        self.assertEqual(b["agreement"]["level"]["same"], 0)
        self.assertNotIn("weight", b["agreement"])   # only one of them rated it
        ms.delete_code(self.V, "B", "RA-00030")
        self.assertEqual(ms.view(self.V, "A")["mine"]["RA-00030"]["weight"], -1)

    def test_codebook_is_enforced(self):
        for code, field in (({"verdict": "confirmed", "level": 4}, "level"), ({"level": 1}, "verdict"),
                            ({"verdict": "confirmed", "weight": 1.5}, "weight"),
                            ({"verdict": "confirmed", "carving": True}, "carving"),
                            ({"verdict": "corrected", "start": 5, "end": 4}, "end"),
                            ({"verdict": "confirmed", "status": "possible"}, "alternatives"),
                            ({"verdict": "confirmed", "status": "supported", "alternatives": "habit"}, "evidence")):
            with self.assertRaises(ValueError, msg=code) as e:
                ms.save_code(self.V, "A", self.EV, code)
            self.assertEqual(str(e.exception), field)
        for v, c, ev in (("../../x", "A", self.EV), (self.V, "a b", self.EV), (self.V, "A", {**self.EV, "id": "../x"})):
            with self.assertRaises(ValueError):
                ms.save_code(v, c, ev, {"verdict": "confirmed"})

    def test_api(self):
        from fastapi.testclient import TestClient
        from predictor import api, auth
        http = TestClient(api.app, headers={"Authorization": f"Bearer {auth.issue_token('admin')}"})
        self.assertEqual(http.get(f"/movement/{self.V}", headers={"Authorization": ""}).status_code, 401)
        r = http.put(f"/movement/{self.V}/codes", json={"coder": "A", "event": self.EV, "code": {"verdict": "confirmed"}})
        self.assertEqual(r.json()["mine"]["RA-00030"]["codebook"], mv.CODEBOOK_VERSION)
        r = http.put(f"/movement/{self.V}/codes", json={"coder": "A", "event": self.EV, "code": {"verdict": "yes"}})
        self.assertEqual((r.status_code, r.json()["detail"]), (422, "code-verdict"))
        self.assertEqual(http.delete(f"/movement/{self.V}/codes/RA-00030?coder=A").json()["mine"], {})
        self.assertEqual(http.put(f"/movement/{self.V}/recording", json={"setting": "moon"}).status_code, 422)
        self.assertIsNone(http.get(f"/movement/{self.V}/compare").json()["speaker"])   # in nobody's profile
        # Landmarks: only for a job that exists, from the temporary folder.
        self.assertEqual(http.get("/video/nope/landmarks.csv").status_code, 404)
        with mock.patch.object(api, "_VIDEO_DIR", Path(self.dir.name)), mock.patch.dict(api._JOBS, {"j1": {"kind": "video"}}):
            self.assertEqual(http.get("/video/j1/skeleton").status_code, 404)
            raw = _raw(1)
            np.savez_compressed(Path(self.dir.name) / "j1.npz", **raw)
            self.assertEqual(len(http.get("/video/j1/skeleton").json()["frames"]), 10)
            self.assertEqual(len(http.get("/video/j1/landmarks.csv").text.splitlines()), 1 + 330)


if __name__ == "__main__":
    unittest.main()
