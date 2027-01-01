"""Tests for the video analysis (predictor.nonverbal) and its API.

Run from the project folder:
    python -m unittest tests.test_nonverbal -v
The figures are made up here, so no video of a person is needed.
"""
from __future__ import annotations

import math
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

from predictor import nonverbal as nv


def _samples(seconds: float, change=None, shot=0) -> list[dict]:
    """A speaker who keeps still, `change(t)` overriding figures at some times."""
    out = []
    for i in range(int(seconds * nv.FPS)):
        t = i / nv.FPS
        s = {"t": t, "shot": shot, "status": "ok", "turn": 5.0, "down": 2.0, "smile": 5.0,
             "brow_lower": 45.0, "brow_raise": 1.0, "lip_press": 5.0, "lean": 1.0, "tilt": 0.0,
             "neck": 0.6, "head": (0.0, -0.6), "hands": {"l": (0.5, 1.0)}}
        out.append({**s, **(change(t) if change else {})})
    return out


class Figures(unittest.TestCase):
    def test_still_speaker_has_no_moments(self):
        r = nv.summarize(_samples(60), 60)
        self.assertEqual(r["moments"], [])
        self.assertEqual(r["still"], 1.0)
        self.assertEqual(r["gestures"]["per_minute"], 0)

    def test_moment_is_found_with_its_time(self):
        r = nv.summarize(_samples(60, lambda t: {"brow_lower": 80.0} if 30 <= t < 34 else {}), 60)
        self.assertEqual([m["measure"] for m in r["moments"]], ["brow_lower"])
        m = r["moments"][0]
        self.assertTrue(29 <= m["start"] <= 31 and 33 <= m["end"] <= 35, m)
        self.assertEqual(r["measures"]["brow_lower"]["usual"], 45.0)

    def test_camera_angle_is_not_head_movement(self):
        a = _samples(30)
        b = [{**s, "t": s["t"] + 30, "shot": 1, "turn": 40.0, "lean": 15.0} for s in _samples(30)]
        self.assertEqual(nv.summarize(a + b, 60)["moments"], [])

    def test_nothing_is_measured_across_a_cut(self):
        a = _samples(30)
        b = [{**s, "t": s["t"] + 30, "shot": 1, "hands": {"l": (-2.0, 0.0)}} for s in _samples(30)]
        self.assertTrue(math.isnan(nv.series(a + b)["hand_move"][len(a)]))

    def test_gestures_are_counted(self):
        def wave(t):  # the hand moves for one second in every ten
            return {"hands": {"l": (0.5 + (t % 10) * 2, 1.0)}} if t % 10 < 1 else {}
        g = nv.summarize(_samples(60, wave), 60)["gestures"]
        self.assertTrue(5 <= g["per_minute"] <= 7, g)

    def test_jitter_is_not_a_gesture(self):
        def twitch(t):  # one sample out of place every five seconds
            return {"hands": {"l": (0.9, 1.0)}} if round(t * nv.FPS) % 25 == 0 else {}
        s = _samples(60, twitch)
        self.assertGreater(nv.summarize(s, 60)["gestures"]["moving_share"], 0)
        slow = [{**x, "hands": {"l": (0.5 + 0.1 * (i % 2), 1.0)}} for i, x in enumerate(_samples(60))]
        self.assertEqual(nv.summarize(slow, 60)["gestures"]["per_minute"], 0)

    def test_hidden_hands_are_reported_as_not_seen(self):
        r = nv.summarize(_samples(60, lambda t: {"hands": {}}), 60)
        self.assertIsNone(r["gestures"])
        self.assertIsNone(r["measures"]["hand_move"]["usual"])
        self.assertIn("Not visible enough to measure: hand movement speed", nv.describe(r))

    def test_thirds_are_given_in_words(self):
        r = nv.summarize(_samples(60, lambda t: {"brow_lower": 30.0 if 20 <= t < 40 else 45.0,
                                                 "smile": 5.0 if t < 40 else 6.0}), 60)
        text = nv.describe(r)
        self.assertIn("middle third: less brow lowering than usual", text)
        self.assertNotIn("last third", text)  # one point of difference is noise

    def test_passing_faces_are_dropped(self):
        crowd = [{**s, "t": s["t"] + 30, "shot": 1} for s in _samples(0.6)]
        r = nv.summarize(_samples(30) + crowd, 31)
        self.assertEqual(r["shots"], 1)

    def test_no_speaker(self):
        with self.assertRaises(nv.VideoError) as e:
            nv.summarize([{"t": i / 5, "shot": 0, "status": "no_face"} for i in range(100)], 20)
        self.assertEqual(e.exception.code, "video-no-speaker")


class Picking(unittest.TestCase):
    def test_largest_face_speaks(self):
        self.assertEqual(nv.pick_face([(0, 0, 50, 50), (100, 0, 200, 100)], None), 1)

    def test_two_equal_faces_are_unclear(self):
        self.assertIsNone(nv.pick_face([(0, 0, 95, 95), (200, 0, 300, 100)], None))

    def test_audience_is_unclear(self):
        self.assertIsNone(nv.pick_face([(0, 0, 100, 100)] + [(k, 0, k + 60, 60) for k in (200, 300, 400)], None))

    def test_followed_within_a_shot(self):
        self.assertEqual(nv.pick_face([(0, 0, 300, 300), (500, 0, 600, 100)], (505, 0, 605, 100)), 1)

    def test_cuts(self):
        rng = np.random.default_rng(1)
        a, b = (rng.uniform(80, 130, (18, 32)).astype(np.float32) for _ in range(2))
        self.assertTrue(nv.is_cut(a, b))
        self.assertFalse(nv.is_cut(a, a + 3))
        self.assertFalse(nv.is_cut(a, a + 12))  # a lighting change, same picture


class Karnak(unittest.TestCase):
    def test_claims_about_feelings_are_removed(self):
        self.assertEqual(nv.keep_behaviour("He lowered his brow at 2:14. He seems angry. This shows confidence."),
                         "He lowered his brow at 2:14.")
        self.assertEqual(nv.keep_behaviour("خفض حاجبيه في الدقيقة 2:14. يبدو غاضبًا."), "خفض حاجبيه في الدقيقة 2:14.")

    def test_write_up(self):
        r = nv.summarize(_samples(60, lambda t: {"brow_lower": 80.0} if 30 <= t < 34 else {}), 60)
        answer = {"summary": "The brow was lowered once. He was nervous.", "observations": ["Brow lowered at 0:30.", 7]}
        with mock.patch.object(nv.llm, "chat_json", return_value=(answer, "karnak-6b")) as chat:
            out = nv.write_up(r, "ar")
        self.assertEqual(out["summary"], "The brow was lowered once.")
        self.assertTrue(out["removed"])
        sent = chat.call_args[0][0]
        self.assertIn("Arabic", sent[0]["content"])
        self.assertIn("more brow lowering", sent[1]["content"])


class Api(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from fastapi.testclient import TestClient
        from predictor import api, auth
        cls.api = api
        cls.http = TestClient(api.app, headers={"Authorization": f"Bearer {auth.issue_token('admin')}"})
        cls.dir = tempfile.TemporaryDirectory()
        cls.patch = mock.patch.object(api, "_VIDEO_DIR", Path(cls.dir.name))
        cls.patch.start()

    @classmethod
    def tearDownClass(cls):
        cls.patch.stop()
        cls.dir.cleanup()

    def _wait(self, job: str) -> dict:
        for _ in range(200):
            j = self.http.get(f"/jobs/{job}").json()
            if j["status"] != "running":
                return j
            time.sleep(0.05)
        self.fail("job did not finish")

    def _left(self) -> list:
        return list(Path(self.dir.name).iterdir())

    def test_needs_login(self):
        self.assertEqual(self.http.post("/video?filename=a.mp4", content=b"x", headers={"Authorization": ""}).status_code, 401)

    def test_wrong_type_and_size(self):
        r = self.http.post("/video?filename=a.exe", content=b"x")
        self.assertEqual((r.status_code, r.json()["detail"]), (422, "video-type"))
        with mock.patch.object(nv, "MAX_BYTES", 10):
            r = self.http.post("/video?filename=a.mp4", content=b"x" * 11)
            self.assertEqual((r.status_code, r.json()["detail"]), (413, "video-too-big"))
            r = self.http.post("/video?filename=a.mp4", content=iter([b"x" * 6] * 2))  # no length given
            self.assertEqual(r.status_code, 413)
        self.assertEqual(self._left(), [])

    def test_damaged_file(self):
        j = self._wait(self.http.post("/video?filename=a.mp4", content=b"not a video").json()["job"])
        self.assertEqual((j["status"], j["code"], j["error"]), ("failed", 422, "video-unreadable"))
        self.assertEqual(self._left(), [])

    def test_result_then_text(self):
        result = nv.summarize(_samples(60), 60)
        with mock.patch.object(nv, "analyze", return_value=result):
            job = self.http.post("/video?filename=a.mp4", content=b"x").json()["job"]
            self.assertEqual(self._wait(job)["result"]["duration"], 60)
        self.assertEqual(self._left(), [])
        with mock.patch.object(nv.llm, "chat_json", return_value=({"summary": "Little movement.", "observations": []}, "karnak-6b")):
            text = self._wait(self.http.post(f"/video/{job}/text", json={"language": "en"}).json()["job"])
        self.assertEqual(text["result"]["summary"], "Little movement.")
        with mock.patch.object(nv.llm, "chat_json", side_effect=self.api.httpx.ConnectError("off")):
            off = self._wait(self.http.post(f"/video/{job}/text", json={}).json()["job"])
        self.assertEqual((off["status"], off["code"]), ("failed", 503))  # the page says Karnak is off
        self.assertEqual(self.http.post("/video/nope/text", json={}).status_code, 404)

    def test_stopping(self):
        def slow(path, progress, stopped, raw_to=None):
            while not stopped():
                progress({"percent": 5, "eta_seconds": 9})
                time.sleep(0.01)
            raise nv.llm.Stopped("stopped")
        with mock.patch.object(nv, "analyze", side_effect=slow):
            job = self.http.post("/video?filename=a.mp4", content=b"x").json()["job"]
            time.sleep(0.1)
            self.assertEqual(self.http.get(f"/jobs/{job}").json()["progress"]["percent"], 5)
            self.http.post("/ai/stop")  # Stop AI is for Karnak: the video goes on
            self.assertEqual(self.http.get(f"/jobs/{job}").json()["status"], "running")
            self.assertTrue(self.http.delete(f"/jobs/{job}").json()["stopped"])
            for _ in range(100):
                if not self._left():
                    break
                time.sleep(0.02)
        self.assertEqual(self.http.get(f"/jobs/{job}").json()["status"], "stopped")
        self.assertEqual(self._left(), [])


if __name__ == "__main__":
    unittest.main()
