"""Tests for the videos on file for each stakeholder, and learning from people's checks.

Run from the project folder:
    python -m unittest tests.test_videos -v
Everything is written to a temporary folder, never to shared/.
"""
from __future__ import annotations

import hashlib
import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

from predictor import movement as mv
from predictor import movement_store as ms
from predictor import nonverbal as nv
from predictor import stakeholders as stk
from predictor import store, videos


def _event(i: int, **over) -> dict:
    return {"id": f"RA-{i:05d}", "regions": ["RA"], "laterality": "R", "start": i / 10, "end": i / 10 + 1, "duration": 1.0,
            "direction": 1, "level": 2, "kinesphere": 2, "amplitude": 0.5, "speed": 1.5, "acceleration": 8.0,
            "visibility": 0.99, "tracked": 1.0, "turns": 0, "limits": ["single_camera"], **over}


def _result(count: int) -> dict:
    events = [_event(10 + 20 * k) for k in range(count)]
    seen = {"any": 60.0, "L": 60.0, "R": 60.0, "both": 60.0, "head": 60.0}
    return {"duration": 60.0, "coverage": {"speaker": 0.9},
            "movement": {"events": events, "observed": seen, "profile": mv.profile(events, seen, {"any": []}, 60.0)}}


class Learning(unittest.TestCase):
    def examples(self, n=30):
        rng = np.random.default_rng(3)
        real = [(mv.features(_event(0, speed=float(s), acceleration=float(6 * s))), True) for s in rng.uniform(1, 2, n)]
        false = [(mv.features(_event(0, speed=float(s), acceleration=float(10 * s))), False) for s in rng.uniform(4, 7, n // 3)]
        return real + false

    def test_waits_for_enough_checks(self):
        r = mv.learn(self.examples(9), [_event(1)])
        self.assertEqual((r["ready"], r["advice"], r["accuracy"]), (False, {}, None))

    def test_advises_from_similar_events(self):
        r = mv.learn(self.examples(), [_event(1), _event(2, speed=5.5, acceleration=55.0)])
        self.assertTrue(r["ready"])
        self.assertGreater(r["accuracy"], 0.9)
        self.assertEqual(r["advice"], {"RA-00001": 1.0, "RA-00002": 0.0})

    def test_says_nothing_when_no_better_than_guessing(self):
        rng = np.random.default_rng(1)
        noise = [(mv.features(_event(0, speed=float(rng.uniform(1, 2)))), i % 4 != 0) for i in range(60)]
        r = mv.learn(noise, [_event(1)])
        self.assertIsNotNone(r["accuracy"])
        self.assertEqual((r["ready"], r["advice"]), (False, {}))

    def test_split_coders_are_no_example(self):
        self.assertIsNone(mv.settled({"A": {"verdict": "confirmed"}, "B": {"verdict": "rejected"}}))
        self.assertTrue(mv.settled({"A": {"verdict": "confirmed"}, "B": {"verdict": "corrected"}}))


class Files(unittest.TestCase):
    """A temporary panel, codes file and video folders."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)  # Windows frees SQLite files late
        d = self.d = Path(self.tmp.name)
        self.patches = [mock.patch.object(ms, "CODES_PATH", d / "codes.json"), mock.patch.object(videos, "RECORDS", d / "records"),
                        mock.patch.object(videos, "CLIPS", d / "clips"),
                        mock.patch.object(stk, "_store", store.JsonStore(d / "c.json", d / "h.json", d / "s.json", d / "l.db"))]
        for p in self.patches:
            p.start()
        stk._rebuild()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        stk._rebuild()
        self.tmp.cleanup()

    def put(self, vid: str, count: int, setting="podium", who="someone") -> None:
        ms.save_recording(vid, {"setting": setting, "permission": "consent"})
        videos.save(vid, who, vid[0], _result(count))


class Portfolio(Files):
    def test_usual_level_and_comparison(self):
        for vid, n in (("a" * 12, 8), ("b" * 12, 10), ("c" * 12, 14)):
            self.put(vid, n)
        self.put("d" * 12, 40, "interview")
        self.put("e" * 12, 99, who="other")
        r = videos.compare("c" * 12)
        self.assertEqual((r["comparable"], r["elsewhere"], r["z"]), (2, 1, {}))   # three others are needed
        self.put("f" * 12, 12)
        z = videos.compare("c" * 12)["z"]["gpm"]
        self.assertEqual((z["mean"], z["sd"], z["z"], z["n"]), (10, 2, 2, 3))
        p = videos.portfolio("someone")
        self.assertEqual((len(p["videos"]), p["usual"]["podium"]["videos"]), (5, 4))
        self.assertEqual(p["usual"]["podium"]["figures"]["gpm"], {"mean": 11, "n": 4})

    def test_figures_follow_peoples_checks(self):
        vid = "a" * 12
        self.put(vid, 10)
        events = _result(10)["movement"]["events"]
        gpm = lambda: videos.compare(vid)["profile"]["gpm"]
        self.assertEqual(gpm(), 10)
        ms.save_code(vid, "A", events[0], {"verdict": "rejected"})
        ms.save_code(vid, "A", events[1], {"verdict": "corrected", "level": 3})
        self.assertEqual(gpm(), 9)
        ms.save_code(vid, "B", events[0], {"verdict": "confirmed"})     # coders split: stays as proposed
        self.assertEqual(gpm(), 10)
        ms.save_code(vid, "A", {"id": "M-LA-00500", "regions": ["LA"], "laterality": "L", "start": 50.0, "end": 51.0}, {"verdict": "confirmed"})
        ms.save_code(vid, "A", {"id": "M-TR-00500", "regions": ["TR"], "laterality": "C", "start": 50.0, "end": 51.0}, {"verdict": "confirmed"})
        profile = videos.compare(vid)["profile"]
        self.assertEqual((profile["gpm"], profile["gpm_left"], profile["head_pm"]), (11, 1, 0))
        self.assertEqual(profile["levels"]["3"], 0.1)
        self.assertEqual([real for _, real in ms.examples()], [True])     # the split and the added ones teach nothing

    def test_removing_keeps_peoples_codes(self):
        vid = "a" * 12
        self.put(vid, 3)
        (self.d / "clips").mkdir()
        (self.d / "clips" / f"{vid}.mp4").write_bytes(b"x")
        ms.save_code(vid, "A", _event(10), {"verdict": "confirmed"})
        self.assertTrue(videos.remove(vid))
        self.assertFalse(videos.remove(vid))
        self.assertEqual(list((self.d / "clips").iterdir()), [])
        self.assertIn("RA-00010", ms.view(vid, "A")["mine"])
        with self.assertRaises(ValueError):
            videos.remove("../x")


class Api(Files):
    ABOUT = {"setting": "podium", "permission": "public_broadcast"}

    def setUp(self):
        super().setUp()
        from fastapi.testclient import TestClient
        from predictor import api, auth
        self.api = api
        self.http = TestClient(api.app, headers={"Authorization": f"Bearer {auth.issue_token('admin')}"})
        self.runs = 0

        def analyze(path, progress, stopped, raw_to=None):
            self.runs += 1
            np.savez_compressed(raw_to, t=np.zeros(1), shot=np.zeros(1, int), lm=np.zeros((1, 33, 5)), world=np.zeros((1, 33, 3)), size=np.array([1, 1]))
            return _result(4)
        for p in (mock.patch.object(api, "_VIDEO_DIR", self.d / "tmp"), mock.patch.object(nv, "analyze", side_effect=analyze)):
            p.start()
            self.patches.append(p)

    def upload(self, content=b"film", **about) -> dict:
        r = self.http.post("/video", params={"filename": "My speech.mp4", **about}, content=content)
        self.assertEqual(r.status_code, 200, r.text)
        for _ in range(200):
            j = self.http.get(f"/jobs/{r.json()['job']}").json()
            if j["status"] != "running":
                return {**j, "id": r.json()["job"]}
            time.sleep(0.02)
        self.fail("job did not finish")

    def test_upload_joins_the_profile(self):
        sid = stk.STAKEHOLDERS[0]["id"]
        j = self.upload(speaker=sid, **self.ABOUT)
        vid = hashlib.sha256(b"film").hexdigest()[:12]
        self.assertEqual((j["result"]["speaker"], j["result"]["video_id"]), (sid, vid))
        row = self.http.get(f"/stakeholders/{sid}/videos").json()["videos"][0]
        self.assertEqual((row["title"], row["clip"], row["recording"]["setting"]), ("My speech", True, "podium"))
        on_file = self.http.get(f"/videos/{vid}").json()
        part = self.http.get(on_file["clip"], headers={"Authorization": "", "Range": "bytes=1-2"})
        self.assertEqual((part.status_code, part.content), (206, b"il"))       # seeking works
        self.assertEqual(self.http.get("/videos/clip/guess", headers={"Authorization": ""}).status_code, 404)
        self.assertEqual(self.http.get(f"/videos/{vid}", headers={"Authorization": ""}).status_code, 401)
        self.assertEqual(self.http.get(f"/video/{vid}/skeleton").status_code, 200)
        self.assertEqual(self.http.post(f"/video/{vid}/text", json={}).status_code, 200)
        # The same file again: not measured twice, not listed twice, and not moved to someone else.
        self.upload(speaker=sid, **self.ABOUT)
        self.assertEqual((self.runs, len(self.http.get(f"/stakeholders/{sid}/videos").json()["videos"])), (1, 1))
        r = self.http.post("/video", params={"filename": "a.mp4", "speaker": stk.STAKEHOLDERS[1]["id"], **self.ABOUT}, content=b"film")
        self.assertEqual((r.status_code, r.json()["detail"]), (409, "video-other-person"))
        self.http.delete(f"/videos/{vid}")
        self.assertEqual(self.http.get(f"/stakeholders/{sid}/videos").json()["videos"], [])

    def test_new_person_is_added_once(self):
        a = self.upload(b"one", new_name="Test  Person", role="Minister", **self.ABOUT)["result"]["speaker"]
        b = self.upload(b"two", new_name="test person", keep=False, **self.ABOUT)["result"]["speaker"]
        self.assertEqual((a, b), ("test-person", "test-person"))
        self.assertEqual([r["clip"] for r in self.http.get(f"/stakeholders/{a}/videos").json()["videos"]].count(True), 1)
        known = stk.localized(stk.STAKEHOLDERS[0], "ar")["name"]
        self.assertEqual(self.upload(b"three", new_name=known, **self.ABOUT)["result"]["speaker"], stk.STAKEHOLDERS[0]["id"])
        self.http.delete(f"/stakeholders/{a}")
        self.assertEqual(videos.portfolio(a)["videos"], [])

    def test_failed_analysis_adds_nobody(self):
        with mock.patch.object(nv, "analyze", side_effect=nv.VideoError("video-no-speaker")):
            j = self.upload(b"crowd", new_name="Nobody", **self.ABOUT)
        self.assertEqual((j["status"], j["error"]), ("failed", "video-no-speaker"))
        self.assertFalse(any(s["name"] == "Nobody" for s in stk.STAKEHOLDERS))
        self.assertEqual([f for f in (self.d / "tmp").iterdir() if f.suffix != ".npz"], [])

    def test_unnamed_video_then_added(self):
        j = self.upload()
        self.assertIsNone(j["result"]["speaker"])
        self.assertEqual(list((self.d / "tmp").glob("*.mp4")), [])            # not kept
        sid = stk.STAKEHOLDERS[0]["id"]
        r = self.http.post(f"/video/{j['id']}/profile", params={"title": "Later.mp4"}, json={"speaker": sid, **self.ABOUT})
        self.assertEqual(r.json(), {"speaker": sid})
        row = self.http.get(f"/stakeholders/{sid}/videos").json()["videos"][0]
        self.assertEqual((row["title"], row["clip"]), ("Later", False))

    def test_what_must_be_said_first(self):
        for about, code in (({"new_name": "X"}, "code-details"), ({"speaker": "nobody", **self.ABOUT}, "video-no-person"),
                            ({"new_name": "X", "setting": "moon", "permission": "consent"}, "code-setting")):
            r = self.http.post("/video", params={"filename": "a.mp4", **about}, content=b"x")
            self.assertEqual(r.json()["detail"], code)


if __name__ == "__main__":
    unittest.main()
