"""Face and movement analysis of a speech video, with MediaPipe on this computer.

What it does with a clip:
  1. reads about 10 frames per second (OpenCV decodes the video; no separate ffmpeg);
  2. finds the speaker's face in every other frame and measures it (face landmarker);
  3. follows the body in the area around that face in every frame (pose landmarker);
  4. compares each moment with the rest of the same clip, and lists the moments that
     stand out, with their times.
  5. passes the body landmarks to movement.py, which proposes movement events for people
     to check and code.
`write_up` then hands those figures, as text, to Karnak, which cannot see the video.

It reports behaviour that can be seen ("brow lowered more than usual at 2:14"), never
feelings, intentions or honesty: a face or a gesture does not show those reliably.
"Usual" means usual *in this clip*; nothing here is compared with other people.

Camera work is the main source of error, so:
  * a cut starts a new shot, and nothing is measured across a cut;
  * head angle, lean, shoulder tilt and shoulder height are relative to their middle value in
    the shot, because the camera's own angle changes from shot to shot;
  * movement is measured in shoulder widths, relative to the shoulders, so zooming and
    panning do not look like gestures;
  * frames with no clear speaker are left out, and the result says how many there were.
It cannot tell who a face belongs to: a close-up of someone else counts as the speaker.
Blinks are not reported: most are too short to catch at this frame rate.
MediaPipe's face scores are geometry, not FACS coding, which needs trained coders.
"""
from __future__ import annotations

import math
import re
import time
from contextlib import closing
from pathlib import Path
from typing import Callable

import numpy as np

from . import llm, movement

MODELS = Path(__file__).resolve().parent / "video_models"
EXTENSIONS = {"mp4", "m4v", "mov", "webm", "mkv", "avi"}
MAX_BYTES = 500 * 1024 * 1024  # also in frontend/src/app/video.ts and frontend/nginx.conf
MAX_SECONDS = 60 * 60
FPS = 5.0              # face measurements; the body is followed at movement.FPS, twice this
WIDTH = 1280           # wider frames are shrunk to this width before measuring
MIN_FACE = 48          # smallest face measured, in pixels across; smaller ones are too blurred
CROWD = 4              # this many faces of similar size is an audience, not a speaker
SEARCH_EVERY = 2.0     # seconds between the slow searches for a small face within a shot
MIN_TRACKED = 5.0      # seconds of visible speaker needed for a result
MIN_COMPARED = 20.0    # seconds of a measure needed before moments are picked from it
WINDOW = 3.0           # seconds averaged together when looking for moments
MAX_MOMENTS = 24
GESTURE_LEAST, GESTURE_PAUSE = 0.4, 1.0   # seconds; see _gestures
STILL = (0.15, 0.4)    # head and hand speed below these (shoulder widths per second) is stillness
GESTURE_SPEED = 0.8    # shoulder widths per second: above this, a hand is gesturing

# measure: (unit, smallest difference from usual worth reporting, directions reported).
# "score" is MediaPipe's 0-1 strength of a facial movement, times 100. A resting face can
# score 45 for a lowered brow, so scores are only ever shown as a change from usual.
# "smile" is the corners of the mouth pulled up, which wide-open speech does too; "hunch"
# is the face coming closer to the shoulder line: raised shoulders, or leaning forward.
MEASURES = {
    "smile": ("score", 15, (1,)),
    "brow_lower": ("score", 10, (1,)),
    "brow_raise": ("score", 12, (1,)),
    "lip_press": ("score", 10, (1,)),
    "head_turn": ("deg", 12, (1,)),
    "head_down": ("deg", 8, (1,)),
    "hand_move": ("sw/s", 0.5, (1, -1)),
    "head_move": ("sw/s", 0.25, (1,)),
    "lean": ("deg", 6, (1,)),
    "shoulder_tilt": ("deg", 5, (1,)),
    "hunch": ("%", 8, (1,)),
}


class VideoError(ValueError):
    """`code` is one of: video-type, video-too-big, video-too-long, video-unreadable,
    video-no-speaker."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


# --------------------------------------------------------------------------- #
# Reading the video
# --------------------------------------------------------------------------- #
def frames(path: str, fps: float = FPS):
    """Yield (seconds, duration or 0 if unknown, BGR image) about `fps` times a second."""
    import cv2
    cap = cv2.VideoCapture(path)
    try:
        if not cap.isOpened():
            raise VideoError("video-unreadable")
        rate = cap.get(cv2.CAP_PROP_FPS)
        count = cap.get(cv2.CAP_PROP_FRAME_COUNT)
        known = 1 <= rate <= 240
        duration = count / rate if known and count > 0 else 0.0
        if duration > MAX_SECONDS:
            raise VideoError("video-too-long")
        n, due, last = 0, 0.0, -1.0
        while cap.grab():
            t = cap.get(cv2.CAP_PROP_POS_MSEC) / 1000
            if t <= last:  # some files carry no usable timestamps
                t = n / rate if known else last + 1 / 25
            n, last = n + 1, max(t, last)
            if t > MAX_SECONDS:
                raise VideoError("video-too-long")
            if t + 1e-6 < due:
                continue
            due = max(due + 1 / fps, t + 0.5 / fps)
            ok, img = cap.retrieve()
            if not ok or img is None:
                continue
            h, w = img.shape[:2]
            if w > WIDTH:
                img = cv2.resize(img, (WIDTH, max(1, round(h * WIDTH / w))), interpolation=cv2.INTER_AREA)
            yield t, duration, img
    finally:
        cap.release()


def _thumb(img) -> np.ndarray:
    import cv2
    return cv2.resize(cv2.cvtColor(img, cv2.COLOR_BGR2GRAY), (32, 18), interpolation=cv2.INTER_AREA).astype(np.float32)


def is_cut(a: np.ndarray | None, b: np.ndarray) -> bool:
    """Whether the picture changed as a whole between two samples (a camera cut).

    Cuts between two cameras on the same speaker, often inside a broadcaster's frame,
    change the brightness little but move everything: the pictures stop matching."""
    if a is None:
        return True
    diff = float(np.abs(a - b).mean())
    if diff > 28:
        return True
    x, y = a - a.mean(), b - b.mean()
    match = float((x * y).sum() / math.sqrt(float((x * x).sum() * (y * y).sum()) + 1e-6))
    return diff > 8 and match < 0.85


def pick_face(boxes: list[tuple], prev: tuple | None) -> int | None:
    """Index of the speaker's face among (x0, y0, x1, y1) boxes, or None if unclear.

    Within a shot, the face nearest the last one. At the start of a shot, the largest,
    unless another is nearly as large: then nobody is clearly the speaker."""
    if not boxes:
        return None
    if prev:
        w = prev[2] - prev[0]
        def dist(b):
            return math.hypot((b[0] + b[2] - prev[0] - prev[2]) / 2, (b[1] + b[3] - prev[1] - prev[3]) / 2)
        i = min(range(len(boxes)), key=lambda k: dist(boxes[k]))
        return i if dist(boxes[i]) < 1.5 * w and 0.5 < (boxes[i][2] - boxes[i][0]) / w < 2 else None
    order = sorted(range(len(boxes)), key=lambda k: boxes[k][0] - boxes[k][2])
    widths = [boxes[k][2] - boxes[k][0] for k in order]
    if sum(w > 0.5 * widths[0] for w in widths) >= CROWD:
        return None
    return None if len(widths) > 1 and widths[1] > 0.8 * widths[0] else order[0]


def head_angles(m) -> tuple[float, float]:
    """(turn, down) in degrees from MediaPipe's face matrix (0, 0 = facing the camera)."""
    m = np.asarray(m)
    return (math.degrees(math.atan2(m[0, 2], m[2, 2])),
            math.degrees(math.asin(max(-1.0, min(1.0, -m[1, 2])))))


class _Tracker:
    """The two MediaPipe models, and what they say about one frame."""

    def __init__(self):
        from mediapipe.tasks.python import BaseOptions, vision

        def model(name):  # as bytes: MediaPipe can't open every Windows path
            return BaseOptions(model_asset_buffer=(MODELS / name).read_bytes())
        self.face = vision.FaceLandmarker.create_from_options(vision.FaceLandmarkerOptions(
            base_options=model("face_landmarker.task"), num_faces=CROWD,
            output_face_blendshapes=True, output_facial_transformation_matrixes=True))
        # Video mode follows the body from frame to frame: steadier and faster than looking
        # afresh each time. It needs an unmoving view, so each shot gets its own follower.
        options = vision.PoseLandmarkerOptions(base_options=model("pose_landmarker_full.task"),
                                               running_mode=vision.RunningMode.VIDEO)
        self._new_pose = lambda: vision.PoseLandmarker.create_from_options(options)
        self.pose = None
        self.view: tuple | None = None   # the part of the picture the body is followed in

    def new_shot(self):
        if self.pose:
            self.pose.close()
        self.pose = self.view = None

    def close(self):
        self.face.close()
        self.new_shot()

    @staticmethod
    def _image(rgb):
        import mediapipe as mp
        return mp.Image(image_format=mp.ImageFormat.SRGB, data=np.ascontiguousarray(rgb))

    def _faces(self, rgb, x0: float, y0: float, x1: float, y1: float) -> list[tuple]:
        """(box in the whole picture, movement scores, head matrix) of each face in one part of it."""
        h, w = rgb.shape[:2]
        x0, y0, x1, y1 = int(max(0, x0)), int(max(0, y0)), int(min(w, x1)), int(min(h, y1))
        if x1 - x0 < 16 or y1 - y0 < 16:
            return []
        res = self.face.detect(self._image(rgb[y0:y1, x0:x1]))
        out = []
        for lm, shapes, matrix in zip(res.face_landmarks, res.face_blendshapes, res.facial_transformation_matrixes):
            xs, ys = [x0 + p.x * (x1 - x0) for p in lm], [y0 + p.y * (y1 - y0) for p in lm]
            out.append(((min(xs), min(ys), max(xs), max(ys)), shapes, matrix))
        return out

    def _tiles(self, rgb, share: int) -> list[tuple]:
        """Faces found by looking at overlapping parts, each 1/share of the picture across."""
        h, w = rgb.shape[:2]
        found: list[tuple] = []
        steps = 2 * share - 1
        for row in range(steps):
            for col in range(steps):
                x, y = col * w / (2 * share), row * h / (2 * share)
                for f in self._faces(rgb, x, y, x + w / share, y + h / share):
                    box, wide = f[0], f[0][2] - f[0][0]
                    same = next((k for k, g in enumerate(found) if math.hypot(
                        g[0][0] + g[0][2] - box[0] - box[2], g[0][1] + g[0][3] - box[1] - box[3]) < wide), None)
                    if same is None:
                        found.append(f)
                    elif wide > found[same][0][2] - found[same][0][0]:
                        found[same] = f  # the part that shows the whole face
        return found

    def find(self, rgb, prev: tuple | None, thorough: bool) -> list[tuple]:
        """The faces in the picture. MediaPipe's finder misses a face that is small in what
        it is shown (a speaker filmed with the podium), so look around the last place
        first, then at the whole picture, then at parts of it."""
        h, w = rgb.shape[:2]
        if prev:
            cx, cy, r = (prev[0] + prev[2]) / 2, (prev[1] + prev[3]) / 2, 2 * (prev[2] - prev[0])
            near = self._faces(rgb, cx - r, cy - r, cx + r, cy + r)
            if pick_face([f[0] for f in near], prev) is not None:
                return near
        found = self._faces(rgb, 0, 0, w, h)
        if not found and thorough:
            found = self._tiles(rgb, 2) or self._tiles(rgb, 3)
        return found

    def measure(self, img, prev: tuple | None, thorough: bool = True) -> dict:
        """{"status": "ok"|"no_face"|"unclear"|"small", "box", face and body figures}."""
        rgb = img[:, :, ::-1]
        found = self.find(rgb, prev, thorough)
        if not found:
            return {"status": "no_face"}
        i = pick_face([f[0] for f in found], prev)
        if i is None:
            return {"status": "unclear"}
        box, shapes, matrix = found[i]
        if box[2] - box[0] < MIN_FACE:
            return {"status": "small"}
        b = {c.category_name: c.score for c in shapes}
        turn, down = head_angles(matrix)
        out = {"status": "ok", "box": box, "turn": turn, "down": down,
               "smile": 50 * (b["mouthSmileLeft"] + b["mouthSmileRight"]),
               "brow_lower": 50 * (b["browDownLeft"] + b["browDownRight"]),
               "brow_raise": 100 * (b["browInnerUp"] + b["browOuterUpLeft"] + b["browOuterUpRight"]) / 3,
               "lip_press": 50 * (b["mouthPressLeft"] + b["mouthPressRight"])}
        return out

    def follow(self, img, box: tuple, t: float) -> tuple[np.ndarray, np.ndarray] | None:
        """The speaker's 33 body landmarks around the face at `box`: (x, y, z, visibility,
        presence) as shares of the whole picture, and the model's estimate in metres."""
        h, w = img.shape[:2]
        fw, fh, cx = box[2] - box[0], box[3] - box[1], (box[0] + box[2]) / 2
        if self.view:
            vx, vy, vw = self.view[4:]
            if abs(cx - vx) > 1.5 * fw or abs(box[1] - vy) > 1.5 * fh or not 0.6 < fw / vw < 1.6:
                self.new_shot()  # the camera zoomed or panned away from this view
        if not self.view:
            self.view = (int(max(0, cx - 4 * fw)), int(max(0, box[1] - fh)),
                         int(min(w, cx + 4 * fw)), int(min(h, box[3] + 5 * fh)), cx, box[1], fw)
            self.pose = self._new_pose()
        x0, y0, x1, y1 = self.view[:4]
        res = self.pose.detect_for_video(self._image(img[y0:y1, x0:x1, ::-1]), int(t * 1000))
        if not res.pose_landmarks:
            return None
        lm = np.array([(p.x, p.y, p.z, p.visibility or 0, p.presence or 0) for p in res.pose_landmarks[0]])
        lm[:, 0] = (x0 + lm[:, 0] * (x1 - x0)) / w
        lm[:, 1] = (y0 + lm[:, 1] * (y1 - y0)) / h
        lm[:, 2] *= (x1 - x0) / w
        x, y = lm[0, 0] * w, lm[0, 1] * h
        if not (box[0] - fw / 2 < x < box[2] + fw / 2 and box[1] - fh / 2 < y < box[3] + fh / 2):
            return None  # someone else's body
        return lm, np.array([(p.x, p.y, p.z) for p in res.pose_world_landmarks[0]])

    @staticmethod
    def body(lm: np.ndarray, box: tuple, w: int, h: int) -> dict:
        """Head, shoulder and wrist figures from the landmarks, in shoulder widths."""
        fw = box[2] - box[0]

        def at(k):
            return (float(lm[k, 0]) * w, float(lm[k, 1]) * h)

        def seen(k):
            return lm[k, 3] > movement.SEEN and 0 <= lm[k, 0] < 1 and 0 <= lm[k, 1] < 1
        if not (seen(11) and seen(12)):
            return {}
        left, right = at(11), at(12)
        width = math.dist(left, right)
        if width < fw:  # side-on: distances in shoulder widths would be meaningless
            return {}
        mid = ((left[0] + right[0]) / 2, (left[1] + right[1]) / 2)
        face = ((box[0] + box[2]) / 2, (box[1] + box[3]) / 2)
        return {"head": ((face[0] - mid[0]) / width, (face[1] - mid[1]) / width),
                "lean": math.degrees(math.atan2(face[0] - mid[0], max(mid[1] - face[1], 1.0))),
                "tilt": math.degrees(math.atan2(left[1] - right[1], abs(left[0] - right[0]))),
                "neck": (mid[1] - (box[1] + box[3]) / 2) / width,
                "hands": {side: ((at(k)[0] - mid[0]) / width, (at(k)[1] - mid[1]) / width)
                          for side, k in (("l", 15), ("r", 16)) if seen(k)}}


# --------------------------------------------------------------------------- #
# From frames to figures
# --------------------------------------------------------------------------- #
def series(samples: list[dict]) -> dict[str, np.ndarray]:
    """One array per measure, a value per sample, NaN where it could not be measured.

    Each sample is {"t", "shot", "status", ...} as `track` makes them."""
    n = len(samples)
    out = {k: np.full(n, np.nan) for k in MEASURES}
    for i, s in enumerate(samples):
        for k in ("smile", "brow_lower", "brow_raise", "lip_press"):
            if k in s:
                out[k][i] = s[k]
    # Relative to the shot's middle value: the camera's own angle is not the speaker's.
    shots: dict[int, list[int]] = {}
    for i, s in enumerate(samples):
        shots.setdefault(s["shot"], []).append(i)
    for idx in shots.values():
        for src, dst, how in (("turn", "head_turn", lambda v, m: abs(v - m)),
                              ("down", "head_down", lambda v, m: max(0.0, v - m)),
                              ("lean", "lean", lambda v, m: abs(v - m)),
                              ("tilt", "shoulder_tilt", lambda v, m: abs(v - m)),
                              ("neck", "hunch", lambda v, m: max(0.0, 100 * (m - v) / m) if m > 0 else math.nan)):
            have = [i for i in idx if src in samples[i]]
            if len(have) >= 2 * FPS:  # a shorter shot has no middle value to speak of
                mid = float(np.median([samples[i][src] for i in have]))
                for i in have:
                    out[dst][i] = how(samples[i][src], mid)
    for i in range(1, n):
        a, b = samples[i - 1], samples[i]
        dt = b["t"] - a["t"]
        if a["shot"] != b["shot"] or not 0 < dt < 2.5 / FPS:
            continue
        if "head" in a and "head" in b:
            out["head_move"][i] = min(math.dist(a["head"], b["head"]) / dt, 12.0)
        ha, hb = a.get("hands", {}), b.get("hands", {})
        moves = [math.dist(ha[side], hb[side]) / dt for side in ha if side in hb]
        if moves:
            out["hand_move"][i] = min(max(moves), 12.0)
    return out


def _smooth(t: np.ndarray, v: np.ndarray) -> np.ndarray:
    """Average over WINDOW seconds around each sample; NaN where under half was measured."""
    out = np.full(len(v), np.nan)
    lo = np.searchsorted(t, t - WINDOW / 2)
    hi = np.searchsorted(t, t + WINDOW / 2, side="right")
    for i in range(len(v)):
        w = v[lo[i]:hi[i]]
        ok = w[~np.isnan(w)]
        if not np.isnan(v[i]) and len(ok) * 2 >= WINDOW * FPS:
            out[i] = ok.mean()
    return out


def moments(t: np.ndarray, data: dict[str, np.ndarray]) -> list[dict]:
    """Stretches where a measure is well away from its usual level in this clip.

    "Well away" is at least 2.5 robust standard deviations (from the median, so the
    moments themselves don't shift what counts as usual) and at least the measure's
    smallest difference worth reporting. The strongest MAX_MOMENTS, in time order."""
    found = []
    for name, v in data.items():
        _unit, least, signs = MEASURES[name]
        s = _smooth(t, v)
        ok = ~np.isnan(s)
        if ok.sum() < MIN_COMPARED * FPS:
            continue
        usual = float(np.median(s[ok]))
        spread = max(1.4826 * float(np.median(np.abs(s[ok] - usual))), 1e-6)
        for sign in signs:
            away = np.where(ok, sign * (s - usual), 0.0)
            hot = away >= max(least, 2.5 * spread)
            i = 0
            while i < len(hot):
                if not hot[i]:
                    i += 1
                    continue
                j = i
                while j + 1 < len(hot) and hot[j + 1]:
                    j += 1
                peak = i + int(np.argmax(away[i:j + 1]))
                if t[j] - t[i] >= 0.8:
                    found.append({"measure": name, "direction": "up" if sign > 0 else "down",
                                  "start": round(float(t[i]), 1), "end": round(float(t[j]), 1),
                                  "peak": round(float(t[peak]), 1), "value": round(float(s[peak]), 2),
                                  "usual": round(usual, 2),
                                  "_rank": float(away[peak]) / max(least, 2.5 * spread)})
                i = j + 1
    found.sort(key=lambda m: -m["_rank"])
    kept = sorted(found[:MAX_MOMENTS], key=lambda m: (m["start"], m["measure"]))
    for m in kept:
        del m["_rank"]
    return kept


def drop_glimpses(samples: list[dict]) -> list[dict]:
    """Leave out faces seen for under a second: people in a crowd or a passing shot."""
    out, i = list(samples), 0
    while i < len(out):
        j = i
        while j < len(out) and out[j]["shot"] == out[i]["shot"] and out[j]["status"] == out[i]["status"]:
            j += 1
        whole = sum(s["status"] == "ok" for s in samples if s["shot"] == out[i]["shot"]) if j - i < FPS else FPS
        if out[i]["status"] == "ok" and whole < FPS:
            for k in range(i, j):
                out[k] = {"t": out[k]["t"], "shot": out[k]["shot"], "status": "unclear"}
        i = j
    return out


def _middle(v: np.ndarray, least: int = 1) -> float | None:
    ok = v[~np.isnan(v)]
    return round(float(np.median(ok)), 2) if len(ok) >= least else None


def _gestures(t: np.ndarray, hand: np.ndarray) -> dict | None:
    """How often a visible hand gestures, and the share of time it is moving.

    One gesture is movement for at least GESTURE_LEAST seconds; a pause shorter than
    GESTURE_PAUSE belongs to it, so a beat of the hand up and down counts once."""
    ok = ~np.isnan(hand)
    seconds = ok.sum() / FPS
    if seconds < MIN_TRACKED:
        return None
    moving = ok & (np.nan_to_num(hand) > GESTURE_SPEED)
    runs: list[list[float]] = []   # [start, last movement, samples moving]
    for x in t[moving]:
        if runs and x - runs[-1][1] <= GESTURE_PAUSE + 1e-6:
            runs[-1][1], runs[-1][2] = float(x), runs[-1][2] + 1
        else:
            runs.append([float(x), float(x), 1])
    count = sum(r[2] >= GESTURE_LEAST * FPS for r in runs)
    return {"per_minute": round(60 * count / seconds, 1), "moving_share": round(float(moving.sum() / ok.sum()), 3)}


def _still(t: np.ndarray, data: dict[str, np.ndarray]) -> float | None:
    """Share of the time the head, and the hands if visible, hardly moved."""
    head, hand = _smooth(t, data["head_move"]), _smooth(t, data["hand_move"])
    ok = ~np.isnan(head)
    if ok.sum() < MIN_TRACKED * FPS:
        return None
    still = ok & (np.nan_to_num(head) < STILL[0]) & (np.nan_to_num(hand) < STILL[1])
    return round(float(still.sum() / ok.sum()), 3)


def summarize(samples: list[dict], duration: float) -> dict:
    """The whole result shown on the page, from the per-frame measurements."""
    if not samples:
        raise VideoError("video-unreadable")
    samples = drop_glimpses(samples)
    status = [s["status"] for s in samples]
    n, ok = len(samples), status.count("ok")
    if ok < MIN_TRACKED * FPS:
        raise VideoError("video-no-speaker")
    t = np.array([s["t"] for s in samples])
    duration = max(duration, float(t[-1]))
    data = series(samples)
    smooth = {name: _smooth(t, v) for name, v in data.items()}
    thirds = [(t >= duration * k / 3) & (t <= duration * (k + 1) / 3) for k in range(3)]
    measures = {}
    least = int(MIN_TRACKED * FPS)
    for name, v in smooth.items():
        measures[name] = {
            "unit": MEASURES[name][0], "least": MEASURES[name][1], "coverage": round(float((~np.isnan(v)).mean()), 3),
            "usual": _middle(v, least), "thirds": [_middle(v[m], least) for m in thirds]}
    # At most 400 points per line on the timeline.
    step = max(1.0, duration / 400)
    slot = np.minimum((t / step).astype(int), int(duration / step))
    slots = range(int(slot.max()) + 1)
    lines = {name: [_middle(v[slot == k]) if (slot == k).any() else None for k in slots]
             for name, v in smooth.items()}
    return {
        "duration": round(duration, 1), "step": round(step, 3), "shots": len({s["shot"] for s in samples if s["status"] == "ok"}),
        "coverage": {"speaker": round(ok / n, 3),
                     "body": round(sum("tilt" in s for s in samples) / n, 3),
                     "hands": round(sum(bool(s.get("hands")) for s in samples) / n, 3),
                     "no_face": round(status.count("no_face") / n, 3),
                     "unclear": round(status.count("unclear") / n, 3),
                     "small": round(status.count("small") / n, 3)},
        "measures": measures, "gestures": _gestures(t, data["hand_move"]), "still": _still(t, data),
        "lines": lines, "moments": moments(t, data)}


def track(path: str, progress: Callable[[dict], None] | None = None,
          stopped: Callable[[], bool] | None = None) -> tuple[list[dict], float, movement.Poses]:
    """Measure every sampled frame: face and body figures FPS times a second, and the body's
    landmarks movement.FPS times a second. `progress` is told {percent, eta_seconds}; when
    `stopped` says so, the work ends with llm.Stopped."""
    samples: list[dict] = []
    tracker = _Tracker()
    thumb, prev, shot, duration, began = None, None, 0, 0.0, time.time()
    searched, faced = -SEARCH_EVERY, -1.0
    poses = movement.Poses()
    try:
        with closing(frames(path, movement.FPS)) as source:  # so the file is free to delete afterwards
            for t, duration, img in source:
                if stopped and stopped():
                    raise llm.Stopped("The video analysis was stopped.")
                now = _thumb(img)
                if thumb is not None and is_cut(thumb, now):
                    shot, prev, searched, faced = shot + 1, None, -SEARCH_EVERY, -1.0
                    tracker.new_shot()
                thumb = now
                poses.size = (img.shape[1], img.shape[0])
                if t - faced < 0.75 / FPS:  # between two looks at the face, follow only the body
                    found = tracker.follow(img, prev, t) if prev and samples[-1]["status"] == "ok" else None
                    poses.add(t, shot, *(found or (None, None)))
                    continue
                faced = t
                thorough = t - searched >= SEARCH_EVERY
                s = tracker.measure(img, prev, thorough)
                if thorough and s["status"] != "ok":
                    searched = t
                if prev and s["status"] == "unclear":
                    # The face jumped: a cut between similar pictures. Judge it afresh.
                    shot, s = shot + 1, tracker.measure(img, None)
                    tracker.new_shot()
                # A face lost for a moment (turned away) is picked up where it was; "prev"
                # is dropped at the next cut.
                prev = s.pop("box", prev)
                found = tracker.follow(img, prev, t) if s["status"] == "ok" else None
                poses.add(t, shot, *(found or (None, None)))
                if found:
                    s.update(tracker.body(found[0], prev, *poses.size))
                samples.append({"t": t, "shot": shot, **s})
                if progress and duration:
                    spent = time.time() - began
                    progress({"percent": round(min(99.0, 100 * t / duration)),
                              "eta_seconds": int(spent * max(0.0, duration - t) / t) if t > 1 else None})
    finally:
        tracker.close()
    return samples, duration, poses


def analyze(path: str, progress: Callable[[dict], None] | None = None,
            stopped: Callable[[], bool] | None = None, raw_to: str | Path | None = None) -> dict:
    """Everything the page shows about a video, except Karnak's write-up. The raw landmarks
    are saved to `raw_to` (.npz) if given."""
    source = facts(path)
    samples, duration, poses = track(path, progress, stopped)
    if raw_to:
        movement.save_raw(raw_to, poses)
    moves = movement.propose(poses.arrays())
    # A hand the follower lost to someone else's arm must not count as the speaker's.
    for e in moves["events"]:
        if "tracking_jump" in e["limits"]:
            side = e["laterality"].lower()
            for s in samples:
                if e["start"] - 0.15 <= s["t"] <= e["end"] + 0.15 and side in s.get("hands", {}):
                    s["hands"] = {k: v for k, v in s["hands"].items() if k != side}
    result = summarize(samples, duration)
    result["movement"] = moves
    if result["gestures"] and moves["profile"]["gpm"] is not None:
        result["gestures"]["per_minute"] = moves["profile"]["gpm"]  # one count, not two that disagree
    result["source"] = source
    return result


def facts(path: str) -> dict:
    """What the file itself says about the recording."""
    import cv2
    cap = cv2.VideoCapture(path)
    try:
        rate = cap.get(cv2.CAP_PROP_FPS)
        return {"fps": round(rate, 2) if 1 <= rate <= 240 else None,
                "width": int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)), "height": int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT)),
                "sampled_fps": movement.FPS}
    finally:
        cap.release()


# --------------------------------------------------------------------------- #
# Karnak's write-up
# --------------------------------------------------------------------------- #
_WORDS = {
    "smile": "corners of the mouth pulled up", "brow_lower": "brow lowering", "brow_raise": "brow raising",
    "lip_press": "lips pressed together", "head_turn": "head turned to the side",
    "head_down": "head lowered", "hand_move": "hand movement speed",
    "head_move": "head movement speed", "lean": "leaning to one side",
    "shoulder_tilt": "shoulders tilted to one side", "hunch": "hunching or leaning forward"}
_UNITS = {"score": " points", "deg": " degrees", "sw/s": " shoulder widths per second", "%": "%"}


def clock(seconds: float) -> str:
    return f"{int(seconds) // 60}:{int(seconds) % 60:02d}"


def describe(result: dict) -> str:
    """The figures as plain text, which is all Karnak gets to see."""
    c = result["coverage"]
    lines = [f"Video length {clock(result['duration'])}. The speaker's face was visible in "
             f"{c['speaker']:.0%} of it, the shoulders in {c['body']:.0%}, at least one hand in {c['hands']:.0%}.",
             "", "HOW THE THIRDS OF THE VIDEO DIFFER from the speaker's usual level:"]
    # In words, and only clear differences: given signed figures, Karnak read "-6 points of
    # brow lowering" as the brow being lowered, and made changes out of +0.0.
    differs, hidden = [], []
    for name, m in result["measures"].items():
        if m["usual"] is None:
            hidden.append(_WORDS[name])
            continue
        for third, x in zip(("first", "middle", "last"), m["thirds"]):
            if x is not None and abs(x - m["usual"]) >= m["least"] / 2:
                differs.append(f"- {third} third: {'more' if x > m['usual'] else 'less'} {_WORDS[name]} than usual")
    lines += differs or ["- no clear difference between the thirds"]
    if hidden:
        lines.append(f"Not visible enough to measure: {', '.join(hidden)}.")
    lines += ["", "OVERALL:"]
    if result["gestures"]:
        g = result["gestures"]
        lines.append(f"- hand gestures: {g['per_minute']:g} per minute; hands moving {g['moving_share']:.0%} of the time they were visible")
    if result["still"] is not None:
        lines.append(f"- keeping still: {result['still']:.0%} of the time")
    lines += ["", "MOMENTS THAT STAND OUT from the speaker's usual level in this video:"]
    for m in result["moments"]:
        unit = _UNITS[MEASURES[m["measure"]][0]]
        word = "more" if m["direction"] == "up" else "less"
        lines.append(f"- {clock(m['start'])}-{clock(m['end'])}: {word} {_WORDS[m['measure']]} "
                     f"({m['value'] - m['usual']:+.1f}{unit} from usual)")
    if not result["moments"]:
        lines.append("- none")
    return "\n".join(lines)


_PROMPT = """You are given measurements of a politician's face and body movements in a speech \
video, made by a computer program. You have not seen the video and do not know what was said.

Write a short description of the speaker's visible behaviour for a political analyst.

Rules:
- Use only the figures given. Do not invent events, words or reasons.
- Describe behaviour only. Never say or suggest what the speaker feels, thinks, intends or \
hides, and never judge honesty, confidence or nervousness.
- "Usual" means usual in this video. Do not compare with other people.
- Say what could not be measured if a figure is missing or little of the speaker was visible.

Respond ONLY with JSON of this exact shape:
{"summary": "<two to four sentences on the overall pattern; mention a third of the video only \
if it is listed as different>", "observations": ["<one sentence about one or more of the \
moments, with their times>", ... up to 5]}"""

# A small model does not always keep to the rules, so sentences about feelings, honesty
# or intentions are removed from its answer.
_INNER = re.compile(
    r"\b(ang(?:er|ry|rily)|anxi\w+|nervous\w*|confiden\w+|sincer\w+|insincer\w+|honest\w*|dishonest\w*|l(?:ying|ies|iar)"
    r"|decei\w+|decept\w+|fear\w*|afraid|sad(?:ness|ly)?|happ(?:y|iness|ily)|stress\w*|tens(?:e|ion)|worr\w+|uncomfortabl\w+"
    r"|discomfort|calm\w*|relax\w*|passion\w*|enthusias\w+|determin(?:ed|ation)|concern\w*|truth\w*|evasi\w+|credib\w+|emotion\w*|feel\w*|frustrat\w+|hostil\w+|aggress\w+|defensiv\w+|hid(?:es|ing)|conceal\w*|intend\w*)\b"
    r"|غضب|غاضب|قلق|توتر|متوتر|خوف|خائف|واثق|ثقة|كذب|كاذب|صادق|صدق|خداع|مخادع|حزن|حزين|سعيد|سعادة|مشاعر|يشعر|شعور"
    r"|انفعال|عدوان|إحباط|يخفي|ينوي|هدوء|هادئ|حماس|ارتياح|مرتاح|مصداقية|عصبي|مراوغ", re.I)


def keep_behaviour(text: str) -> str:
    """`text` without the sentences that claim something about feelings or honesty."""
    parts = re.split(r"(?<=[.!?؟])\s+", str(text).strip())
    return " ".join(p for p in parts if p and not _INNER.search(p))


def write_up(result: dict, language: str = "en") -> dict:
    """Karnak's description of the figures: {"summary", "observations", "removed", "model"}."""
    task = _PROMPT
    if language != "en":
        task += (f"\n\nWrite the summary and the observations in {llm._LANG_NAMES.get(language, language)}. "
                 "Keep the JSON keys in English.")
    data, model = llm.chat_json([{"role": "system", "content": task},
                                 {"role": "user", "content": describe(result)}], temperature=0.2)
    raw = data.get("observations")
    raw = [str(x) for x in raw if x][:5] if isinstance(raw, list) else []
    summary = keep_behaviour(data.get("summary") or "")
    kept = [k for k in map(keep_behaviour, raw) if k]
    removed = summary != " ".join(str(data.get("summary") or "").split()) or kept != raw
    return {"summary": summary, "observations": kept, "removed": removed, "model": model, "language": language}


if __name__ == "__main__":
    import sys
    began = time.time()
    found = analyze(sys.argv[1])
    print(describe(found))
    print(f"\n{found['shots']} shots; coverage {found['coverage']}; took {time.time() - began:.0f} s")
