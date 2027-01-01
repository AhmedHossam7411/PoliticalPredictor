"""Movement events: proposed by the computer, coded by people.

Implements priorities 1-3 of the project's "Multimodal Behavioural Analysis Framework":
movement recognition, gesture coding and individual baselines. The categories are a
PROPOSED RESEARCH CODING STANDARD informed by Labanotation and Laban Movement Analysis;
they are not an official Laban scoring standard. docs/movement-codebook.md defines each.

Four layers are kept apart, so every finding can be traced back to the video:
  1. raw data          MediaPipe's landmarks, untouched (`save_raw`, `landmarks_csv`);
  2. processed data    movement events with kinematics and proposed codes (`propose`);
  3. human annotation  what each coder decided, never overwritten by the computer;
  4. interpretation    candidate functions, always with alternatives, status set by people.

Rules that must survive any change here:
  * Effort, Shape, gesture category and evidence status are never filled in by the
    computer. Speed and path are only offered as cues to look at.
  * A landmark that was not seen is missing, not motionless; an event ends when its
    landmarks are lost and never crosses a camera cut.
  * Events that look like a tracking error are kept for people to judge, but marked
    "tracking_jump" and left out of every figure.
  * No overall score, and Effort ratings are never added up.
"""
from __future__ import annotations

import math
from collections import Counter
from itertools import combinations

import numpy as np

CODEBOOK_VERSION = "1.0"
ALGORITHM_VERSION = "1.0"
MODEL_VERSION = "MediaPipe pose_landmarker_full (float16, v1), video mode"
FPS = 10.0

# --- Codebook: allowed values. The page's names for them are in frontend/src/app/movement-text.ts.
REGIONS = ("HD", "TR", "RA", "LA", "RH", "LH", "LE", "RE")   # LE = left leg, RE = right leg
ARMS = ("RA", "LA", "RH", "LH")
SCALE = (-2, -1, 0, 1, 2)
CODES: dict[str, tuple] = {
    "verdict": ("confirmed", "corrected", "rejected"),
    "laterality": ("L", "R", "B", "C"),
    "direction": tuple(range(1, 10)),    # fwd, back, right, left, fwd-right, fwd-left, back-right, back-left, in place
    "level": (1, 2, 3),                  # low, middle, high
    "kinesphere": (1, 2, 3),             # near, mid, far reach
    "trajectory": (1, 2, 3, 4),          # straight, curved, circular, irregular
    "weight": SCALE, "space": SCALE, "time": SCALE, "flow": SCALE,
    "expansion": SCALE, "rising": SCALE, "spreading": SCALE, "advancing": SCALE,
    "carving": (0, 1), "shape_flow": (0, 1),
    "coordination": (1, 2, 3),           # simultaneous, successive, sequential
    "initiation": REGIONS + ("unclear",),
    "phrasing": (1, 2, 3, 4, 5),         # steady, increasing, decreasing, accented, rhythmic
    "gesture": ("iconic", "metaphoric", "deictic", "beat", "emblem", "regulator", "adaptor"),
    "pattern": ("crossed_arms", "open_palms", "pointing", "repeated_hands", "nodding", "lean_forward",
                "lean_back", "touching_face", "hand_on_chest", "hand_raised"),
    "status": ("supported", "possible", "undetermined"),
    "confidence": (0, 1, 2),
}
ORDINAL = {"level", "kinesphere", "weight", "space", "time", "flow", "expansion", "rising", "spreading",
           "advancing", "confidence"}
AGREED = ("verdict", "direction", "level", "kinesphere", "trajectory", "weight", "space", "time", "flow",
          "gesture", "pattern")

# --- Event rules. Pilot values, tuned by eye on two clips: check them against human codes.
START, STOP = 0.8, 0.4           # wrist speed, shoulder widths per second: begins above, ends below
LEAST_SECONDS = 0.3
LEAST_REACH = 0.25               # shoulder widths travelled; less is tracking noise
GAP = 0.3                        # a pause or lost landmark shorter than this stays inside the event
SEEN = 0.6                       # MediaPipe visibility needed to use a landmark
NEAR, FAR = 0.45, 0.8            # reach from the torso, as a share of the furthest reach
NOD = 0.05                       # head swing, in shoulder widths
# A faster arm than this, in shoulder widths between two frames, is MediaPipe jumping to
# someone else's arm (real gestures measured: elbow up to 0.19; jumps: 0.58 and more). Its
# own "visibility" does not notice: it was 98% sure of a bystander's hand.
JUMP_ELBOW, JUMP_WRIST = 0.4, 1.0
_ARM = {"L": (11, 13, 15), "R": (12, 14, 16)}
_DIRECTION = {0: 1, 45: 5, 90: 3, 135: 7, 180: 2, 225: 8, 270: 4, 315: 6}  # degrees clockwise from forward


# --------------------------------------------------------------------------- #
# Layer 1: raw landmarks
# --------------------------------------------------------------------------- #
class Poses:
    """MediaPipe's landmarks for the followed speaker, one row per frame looked at."""

    def __init__(self):
        self.t: list[float] = []
        self.shot: list[int] = []
        self.lm: list[np.ndarray] = []       # 33 x (x, y, z, visibility, presence), whole-picture 0-1
        self.world: list[np.ndarray] = []    # 33 x (x, y, z), metres as the model estimates them
        self.size = (0, 0)                   # of the pictures measured

    def add(self, t: float, shot: int, lm: np.ndarray | None, world: np.ndarray | None) -> None:
        self.t.append(t)
        self.shot.append(shot)
        self.lm.append(np.full((33, 5), np.nan, np.float32) if lm is None else lm.astype(np.float32))
        self.world.append(np.full((33, 3), np.nan, np.float32) if world is None else world.astype(np.float32))

    def arrays(self) -> dict[str, np.ndarray]:
        n = len(self.t)
        return {"t": np.array(self.t, float), "shot": np.array(self.shot, int),
                "lm": np.array(self.lm, np.float32).reshape(n, 33, 5),
                "world": np.array(self.world, np.float32).reshape(n, 33, 3), "size": np.array(self.size)}


def save_raw(path, poses: Poses) -> None:
    np.savez_compressed(path, **poses.arrays())


def load_raw(path) -> dict[str, np.ndarray]:
    with np.load(path, allow_pickle=False) as z:
        return {k: z[k] for k in z.files}


def landmarks_csv(raw: dict[str, np.ndarray]):
    """The landmarks as text, a row per landmark per frame. Frames where the speaker's body
    was not found have no rows: they are missing, not zero."""
    yield ("frame_index,timestamp_ms,timestamp_s,shot,person_id,pose_index,landmark_index,"
           "x,y,z,visibility,presence,world_x,world_y,world_z\n")
    for i, t in enumerate(raw["t"]):
        lm, world = raw["lm"][i], raw["world"][i]
        if np.isnan(lm[0, 0]):
            continue
        head = f"{i},{round(t * 1000)},{t:.3f},{int(raw['shot'][i])},P1,0"
        yield "".join(head + f",{k}," + ",".join(f"{v:.5f}" for v in (*lm[k], *world[k])) + "\n" for k in range(33))


DRAWN = (0, 11, 12, 13, 14, 15, 16, 19, 20)  # nose, shoulders, elbows, wrists, index fingers


def skeleton(raw: dict[str, np.ndarray]) -> dict:
    """What the page draws over the clip. Unseen points are null; hips are left out because
    the model guesses them behind a podium and still calls them visible."""
    frames = []
    for lm in raw["lm"]:
        frames.append(None if np.isnan(lm[0, 0]) else [
            [round(float(lm[k, 0]), 4), round(float(lm[k, 1]), 4)] if _in_view(lm[k]) else None for k in DRAWN])
    return {"points": list(DRAWN), "t": [round(float(t), 2) for t in raw["t"]], "frames": frames}


def _in_view(p) -> bool:
    return bool(p[3] > SEEN and 0 <= p[0] <= 1 and 0 <= p[1] <= 1)


# --------------------------------------------------------------------------- #
# Layer 2: events and proposed codes
# --------------------------------------------------------------------------- #
def _smooth(x: np.ndarray) -> np.ndarray:
    """Middle of three, then average of three, along time; missing stays missing."""
    if len(x) < 3:
        return x.copy()
    out = x.copy()
    for how in (np.median, np.mean):
        out[1:-1] = how(np.stack([out[:-2], out[1:-1], out[2:]]), axis=0)  # NaN spreads by one frame
    return np.where(np.isnan(out) & ~np.isnan(x), x, out)


def _speed(t: np.ndarray, p: np.ndarray) -> np.ndarray:
    v = np.full(len(t), np.nan)
    if len(t) > 2:
        v[1:-1] = np.linalg.norm(p[2:] - p[:-2], axis=1) / np.maximum(t[2:] - t[:-2], 1e-3)
    return v


def runs(t: np.ndarray, speed: np.ndarray, start: float = START, stop: float = STOP) -> list[tuple[int, int]]:
    """(first, last) frame of each movement: begins at `start`, lasts while above `stop`.
    Pauses and lost landmarks shorter than GAP stay inside; longer ones end it."""
    found: list[tuple[int, int]] = []
    first = last = None
    for i, v in enumerate(speed):
        if first is None:
            if v >= start:   # False for NaN
                first = last = i
                while first > 0 and speed[first - 1] > stop:   # back to where it left rest
                    first -= 1
        elif v > stop:
            last = i
        elif t[i] - t[last] > GAP:
            found.append((first, last))
            first = None
    if first is not None:
        found.append((first, last))
    joined: list[tuple[int, int]] = []
    for a, b in found:
        if joined and a <= joined[-1][1] + 1:
            joined[-1] = (joined[-1][0], b)
        else:
            joined.append((a, b))
    return [(a, b) for a, b in joined if t[b] - t[a] >= LEAST_SECONDS - 1e-6]


def direction_of(move: np.ndarray, across: np.ndarray, least: float) -> int:
    """1-9 for a displacement in metres. `across` points from the right shoulder to the left
    one, so directions are the speaker's own, wherever the camera stands."""
    side = np.array([across[0], across[2]], float)
    side /= np.linalg.norm(side) + 1e-9
    left = float(move[0] * side[0] + move[2] * side[1])
    forward = float(move[0] * side[1] - move[2] * side[0])
    if math.hypot(left, forward) < least:
        return 9
    angle = math.degrees(math.atan2(-left, forward)) % 360
    return _DIRECTION[int(round(angle / 45) * 45) % 360]


def trajectory_of(path: np.ndarray) -> int | None:
    """1 straight, 2 curved, 3 circular, 4 irregular; None with too few points to say."""
    path = path[~np.isnan(path).any(axis=1)]
    if len(path) < 4:
        return None
    steps = np.diff(path, axis=0)
    size = np.linalg.norm(steps, axis=1)
    if size.sum() < 1e-6:
        return None
    if np.linalg.norm(path[-1] - path[0]) / size.sum() >= 0.93:
        return 1
    big = steps[size > 0.1 * size.max()]
    turn = np.diff(np.unwrap(np.arctan2(big[:, 1], big[:, 0])))
    total, travelled = abs(float(turn.sum())), float(np.abs(turn).sum())
    if travelled < 1e-6 or total / travelled < 0.75:
        return 4
    return 3 if total >= math.radians(290) else 2


def _swings(x: np.ndarray, least: float) -> int:
    """How often a line turns back by at least `least`."""
    x = x[~np.isnan(x)]
    if len(x) < 3:
        return 0
    count, way, extreme = 0, 0, x[0]
    for v in x[1:]:
        if way == 0:
            if abs(v - extreme) >= least:
                way, extreme = (1 if v > extreme else -1), v
        elif (v - extreme) * way > 0:
            extreme = v
        elif abs(v - extreme) >= least:
            count, way, extreme = count + 1, -way, v
    return count


def _phrasing(speed: np.ndarray, turns: int) -> int | None:
    v = speed[~np.isnan(speed)]
    if len(v) < 6:
        return None
    if turns >= 3:
        return 5
    if v.max() > 2.3 * np.median(v):
        return 4
    a, b = v[:len(v) // 2].mean(), v[len(v) // 2:].mean()
    return 2 if b > 1.4 * a else 3 if a > 1.4 * b else 1


class _Shot:
    """One camera shot's landmarks, in shoulder widths around the middle of the shoulders."""

    def __init__(self, raw: dict, rows: np.ndarray):
        w, h = raw["size"]
        lm = raw["lm"][rows].astype(float)
        self.t, self.vis = raw["t"][rows], lm[:, :, 3]
        self.world = raw["world"][rows].astype(float)
        px = lm[:, :, :2] * np.array([w, h], float)
        inside = (lm[:, :, 0] >= 0) & (lm[:, :, 0] <= 1) & (lm[:, :, 1] >= 0) & (lm[:, :, 1] <= 1)
        self.seen = (self.vis > SEEN) & inside
        self.seen &= (self.seen[:, 11] & self.seen[:, 12])[:, None]
        px[~self.seen] = np.nan
        width = np.linalg.norm(px[:, 11] - px[:, 12], axis=1)
        # Middle width over a second either side: turning the body is not a zoom.
        local = np.full(len(width), np.nan)
        for i in range(len(width)):
            near = width[np.abs(self.t - self.t[i]) <= 1.0]
            near = near[~np.isnan(near)]
            if len(near):
                local[i] = np.median(near)
        self.p = (px - ((px[:, 11] + px[:, 12]) / 2)[:, None]) / np.where(local > 1, local, np.nan)[:, None, None]
        step = np.full(self.p.shape[:2], 0.0)
        step[1:] = np.nan_to_num(np.linalg.norm(np.diff(self.p, axis=0), axis=2))
        self.jump = {side: (step[:, el] > JUMP_ELBOW) | (step[:, wr] > JUMP_WRIST) for side, (_, el, wr) in _ARM.items()}
        for k in range(self.p.shape[1]):
            self.p[:, k] = _smooth(self.p[:, k])

    def hand_events(self) -> list[dict]:
        out = []
        for side, (sh, el, wr) in _ARM.items():
            p = self.p[:, wr]
            speed = _speed(self.t, p)
            for a, b in runs(self.t, speed):
                e = self._hand(side, sh, el, wr, a, b, speed)
                if e:
                    out.append(e)
        return self._pair(out)

    def _hand(self, side, sh, el, wr, a, b, speed) -> dict | None:
        t, p = self.t, self.p[:, wr]
        part = p[a:b + 1]
        have = ~np.isnan(part[:, 0])
        if have.sum() < 3:
            return None
        start = part[have][0]
        far = np.linalg.norm(part - start, axis=1)
        peak = a + int(np.nanargmax(far))
        reach = float(np.nanmax(far))
        if reach < LEAST_REACH:
            return None
        v = speed[a:b + 1]
        acc = np.abs(np.diff(v) / np.maximum(np.diff(t[a:b + 1]), 1e-3))
        world = self.world
        across = np.nanmedian(world[a:b + 1, 11] - world[a:b + 1, 12], axis=0)
        width = float(np.linalg.norm(across))
        first = a + int(np.argmax(have))
        move = (world[peak, wr] - world[peak, sh]) - (world[first, wr] - world[first, sh])
        horizontal = np.array([move[0], move[2]])
        # How much of the direction rests on the model's guess of depth from a single camera.
        depth = abs(move[2]) / (float(np.linalg.norm(horizontal)) + 1e-9)
        direction = direction_of(move, across, 0.25 * width)
        arm = np.linalg.norm(world[:, sh] - world[:, el], axis=1) + np.linalg.norm(world[:, el] - world[:, wr], axis=1)
        extent = self._from_torso(wr, a, b) / (np.nanmedian(arm) + width / 2)
        ext = float(np.nanmax(np.where(have, extent, np.nan)))
        height = float(p[peak, 1] - self.p[peak, sh, 1])
        lift = float(start[1] - p[peak, 1])
        shift = part[have] - part[have].mean(axis=0)
        main = np.linalg.svd(shift, full_matrices=False)[2][0]
        turns = _swings(part @ main, max(0.1, 0.35 * float(np.ptp(shift @ main))))
        vis = float(np.nanmean(self.vis[a:b + 1, wr]))
        seen = float(have.mean())
        seconds = float(t[b] - t[a])
        sure = 2 if vis > 0.85 and seen > 0.9 and reach >= 0.5 and seconds >= 0.4 else 0 if vis < 0.7 or seen < 0.75 else 1
        limits = ["single_camera"]
        if direction != 9 and depth > 0.5:
            limits.append("depth")
            sure = min(sure, 1)
        if seen < 0.9:
            limits.append("gaps")
        other = _ARM["R" if side == "L" else "L"][2]
        if self.seen[a:b + 1, other].mean() < 0.5:
            limits.append("other_hand_hidden")
        if self.jump[side][max(0, a - 1):b + 2].any():
            limits.append("tracking_jump")
            sure = 0
        path = part[:peak - a + 1] if turns == 0 else part
        hints = []   # forms on the interpretation list that the landmarks alone can suggest
        if turns >= 3:
            hints.append("repeated_hands")
        if height < -0.25:
            hints.append("hand_raised")
        nose = self.p[a:b + 1, 0]
        near = np.linalg.norm(part - nose, axis=1)
        if np.isfinite(near).any() and np.nanmin(near) < 0.3:
            hints.append("touching_face")
        if "tracking_jump" in limits:
            hints = []
        known = v[~np.isnan(v)]
        return {
            "regions": [side + "A"], "laterality": side, "start": round(float(t[a]), 2),
            "end": round(float(t[b]), 2), "peak": round(float(t[peak]), 2), "duration": round(seconds, 2),
            "direction": direction, "vertical": "up" if lift > 0.25 else "down" if lift < -0.25 else "level",
            "level": 3 if height < -0.2 else 2 if height <= 0.35 else 1,
            "kinesphere": 1 if ext < NEAR else 2 if ext < FAR else 3,
            "trajectory": trajectory_of(path), "amplitude": round(reach, 2), "extension": round(min(ext, 1.2), 2),
            "speed": round(float(known.max()), 2) if len(known) else None,
            "acceleration": round(float(np.nanmax(acc)), 1) if np.isfinite(acc).any() else None,
            "turns": turns, "phrasing": _phrasing(v, turns), "initiation": "unclear", "coordination": None,
            "symmetry": None, "visibility": round(vis, 2), "tracked": round(seen, 2), "confidence": sure,
            "patterns": hints, "limits": limits, "_a": a, "_b": b}

    def _from_torso(self, k: int, a: int, b: int) -> np.ndarray:
        """Metres from landmark k to the line between mid-shoulders and mid-hips, so a hand
        hanging beside the body is near, however straight the arm."""
        w = self.world[a:b + 1]
        top, low = (w[:, 11] + w[:, 12]) / 2, (w[:, 23] + w[:, 24]) / 2
        line = low - top
        along = np.clip(((w[:, k] - top) * line).sum(axis=1) / ((line ** 2).sum(axis=1) + 1e-9), 0, 1)
        return np.linalg.norm(w[:, k] - (top + along[:, None] * line), axis=1)

    def _pair(self, events: list[dict]) -> list[dict]:
        """Left and right movements that overlap for half of the shorter one are one event."""
        sound = [e for e in events if "tracking_jump" not in e["limits"]]
        left = [e for e in sound if e["laterality"] == "L"]
        right = [e for e in sound if e["laterality"] == "R"]
        out, used = [e for e in events if "tracking_jump" in e["limits"]], set()
        for x in left:
            best, most = None, 0.0
            for k, y in enumerate(right):
                both = min(x["end"], y["end"]) - max(x["start"], y["start"])
                if k not in used and both > most and both >= 0.5 * min(x["duration"], y["duration"]):
                    best, most = k, both
            if best is None:
                out.append(x)
                continue
            used.add(best)
            y = right[best]
            big, small = (x, y) if x["amplitude"] >= y["amplitude"] else (y, x)
            a, b = min(x["_a"], y["_a"]), max(x["_b"], y["_b"])
            e = {**big, "regions": ["RA", "LA"], "laterality": "B", "start": min(x["start"], y["start"]),
                 "end": max(x["end"], y["end"]), "confidence": min(x["confidence"], y["confidence"]),
                 "coordination": 1 if abs(x["start"] - y["start"]) <= 0.2 else 2,
                 "symmetry": self._symmetry(a, b),
                 "patterns": sorted(set(x["patterns"]) | set(y["patterns"])),
                 "limits": sorted((set(x["limits"]) | set(y["limits"])) - {"other_hand_hidden"}, key=str),
                 "visibility": min(x["visibility"], y["visibility"]), "tracked": min(x["tracked"], y["tracked"]),
                 "_a": a, "_b": b}
            e["duration"] = round(e["end"] - e["start"], 2)
            # The larger movement gives the codes; say so when the other hand went elsewhere.
            if big["direction"] != small["direction"] or big["level"] != small["level"]:
                e["limits"].append("hands_differ")
            out.append(e)
        return out + [y for k, y in enumerate(right) if k not in used]

    def _symmetry(self, a: int, b: int) -> str | None:
        l, r = np.diff(self.p[a:b + 1, 15], axis=0), np.diff(self.p[a:b + 1, 16], axis=0)
        ok = ~(np.isnan(l) | np.isnan(r)).any(axis=1)
        if ok.sum() < 4:
            return None
        l, r = l[ok], r[ok]
        size = math.sqrt(float((l ** 2).sum() * (r ** 2).sum())) + 1e-9
        mirror = float((l * r * np.array([-1, 1])).sum()) / size
        same = float((l * r).sum()) / size
        return "mirrored" if mirror > 0.5 and mirror >= same else "parallel" if same > 0.5 else "different"

    def head_events(self) -> list[dict]:
        """Nods and shakes: the head swinging there and back at least twice within a few seconds."""
        out = []
        nose, t = self.p[:, 0], self.t
        for axis, kind in ((1, "nod"), (0, "shake")):
            x = nose[:, axis].copy()
            slow = np.array([np.nanmedian(x[max(0, i - 8):i + 9]) if not np.isnan(x[max(0, i - 8):i + 9]).all()
                             else np.nan for i in range(len(x))])
            x = x - slow
            v = _speed(t, np.column_stack([x, np.zeros(len(x))]))
            for a, b in runs(t, v, 0.35, 0.15):
                turns = _swings(x[a:b + 1], NOD)
                along = float(np.ptp(x[a:b + 1][~np.isnan(x[a:b + 1])])) if (~np.isnan(x[a:b + 1])).any() else 0
                sway = nose[a:b + 1, 1 - axis]
                sway = float(np.ptp(sway[~np.isnan(sway)])) if (~np.isnan(sway)).any() else 0
                if turns < 2 or along < sway:
                    continue
                vis = float(self.seen[a:b + 1, 0].mean())
                out.append({
                    "regions": ["HD"], "laterality": "C", "start": round(float(t[a]), 2), "end": round(float(t[b]), 2),
                    "peak": round(float(t[a + int(np.nanargmax(np.abs(x[a:b + 1])))]), 2),
                    "duration": round(float(t[b] - t[a]), 2), "direction": 9, "vertical": "level", "level": None,
                    "kinesphere": None, "trajectory": None, "amplitude": round(along, 2), "extension": None,
                    "speed": round(float(np.nanmax(v[a:b + 1])), 2), "acceleration": None, "turns": turns,
                    "phrasing": 5 if turns >= 3 else None, "initiation": "unclear", "coordination": None, "symmetry": None,
                    "visibility": round(float(np.nanmean(self.vis[a:b + 1, 0])), 2), "tracked": round(vis, 2),
                    "confidence": 1 if along >= 2 * NOD else 0, "head": kind,
                    "patterns": ["nodding"] if kind == "nod" else [], "limits": ["single_camera", "small_movement"],
                    "_a": a, "_b": b})
        return out


def propose(raw: dict[str, np.ndarray]) -> dict:
    """Candidate events with proposed codes, and the movement profile they add up to."""
    events: list[dict] = []
    seconds = {"L": 0.0, "R": 0.0, "any": 0.0, "both": 0.0, "head": 0.0}
    per_t: dict[str, list] = {k: [] for k in seconds}
    for shot in np.unique(raw["shot"]):
        rows = np.flatnonzero(raw["shot"] == shot)
        if len(rows) < 5:
            continue
        s = _Shot(raw, rows)
        l, r = s.seen[:, 15], s.seen[:, 16]
        for key, ok in (("L", l), ("R", r), ("any", l | r), ("both", l & r), ("head", s.seen[:, 0])):
            seconds[key] += float(ok.sum()) / FPS
            per_t[key].append(s.t[ok])
        for e in s.hand_events() + s.head_events():
            e["shot"] = int(shot)
            events.append(e)
    events.sort(key=lambda e: (e["start"], e["regions"]))
    speeds = [e["speed"] for e in sound(events) if e["laterality"] != "C" and e["speed"]]
    usual = float(np.median(speeds)) if len(speeds) >= 5 else None
    names: Counter = Counter()
    for e in events:
        for k in ("_a", "_b"):
            e.pop(k)
        stem = f"{'BA' if e['laterality'] == 'B' else e['regions'][0]}-{round(e['start'] * 10):05d}"
        names[stem] += 1
        e["id"] = stem + (f"-{names[stem]}" if names[stem] > 1 else "")
        e["review"] = "HUMAN_REVIEW_REQUIRED"
        # Something to look at when rating Effort; never a rating.
        e["cues"] = []
        if e["laterality"] != "C":
            if usual and e["speed"]:
                e["cues"] += ["faster"] if e["speed"] > 1.5 * usual else ["slower"] if e["speed"] < usual / 1.5 else []
            e["cues"] += {1: ["direct_path"], 4: ["winding_path"]}.get(e["trajectory"], [])
    return {"events": events, "observed": {k: round(v, 1) for k, v in seconds.items()},
            "profile": profile(events, seconds, per_t, float(raw["t"][-1]) if len(raw["t"]) else 0.0),
            "versions": {"codebook": CODEBOOK_VERSION, "algorithm": ALGORITHM_VERSION, "model": MODEL_VERSION},
            "rules": {"start": START, "stop": STOP, "least_seconds": LEAST_SECONDS, "least_reach": LEAST_REACH, "gap": GAP}}


def sound(events: list[dict]) -> list[dict]:
    return [e for e in events if "tracking_jump" not in e["limits"]]


def _rate(count: int, seconds: float) -> float | None:
    """Per minute of footage where that part of the body could be seen."""
    return round(60 * count / seconds, 1) if seconds >= 10 else None


def _shares(values: list, codes: tuple) -> dict[str, float] | None:
    values = [v for v in values if v is not None]
    return {str(c): round(values.count(c) / len(values), 3) for c in codes} if len(values) >= 5 else None


def profile(events: list[dict], seconds: dict[str, float], per_t: dict[str, list], length: float) -> dict:
    """Separate figures that describe the movement. Deliberately no overall score."""
    doubtful = len(events) - len(sound(events))
    events = sound(events)
    hands = [e for e in events if e["regions"][0] in ARMS]
    head = [e for e in events if e["regions"][0] == "HD"]
    sizes = [e["amplitude"] for e in hands if e.get("amplitude") is not None]
    seen = np.concatenate(per_t["any"]) if per_t["any"] else np.array([])
    thirds = []
    for k in range(3):
        a, b = length * k / 3, length * (k + 1) / 3
        thirds.append(_rate(sum(a <= e["start"] < b for e in hands), float(((seen >= a) & (seen < b)).sum()) / FPS))
    paired = [e for e in hands if "other_hand_hidden" not in e["limits"]]
    return {
        "count": len(events), "doubtful": doubtful,
        "gpm": _rate(len(hands), seconds["any"]),
        "gpm_right": _rate(sum(e["laterality"] == "R" for e in hands), seconds["R"]),
        "gpm_left": _rate(sum(e["laterality"] == "L" for e in hands), seconds["L"]),
        "gpm_both": _rate(sum(e["laterality"] == "B" for e in hands), seconds["both"]),
        "head_pm": _rate(len(head), seconds["head"]),
        "duration": round(float(np.mean([e["duration"] for e in hands])), 2) if len(hands) >= 3 else None,
        "amplitude": round(float(np.mean(sizes)), 2) if len(sizes) >= 3 else None,
        "bilateral": round(sum(e["laterality"] == "B" for e in paired) / len(paired), 3) if len(paired) >= 5 else None,
        "levels": _shares([e["level"] for e in hands], CODES["level"]),
        "zones": _shares([e["kinesphere"] for e in hands], CODES["kinesphere"]),
        "directions": _shares([e["direction"] for e in hands], CODES["direction"]),
        "thirds": thirds}


# --------------------------------------------------------------------------- #
# Layer 3: human annotation
# --------------------------------------------------------------------------- #
def check_code(code: dict) -> dict:
    """The fields of one coder's record, checked against the codebook. Raises ValueError."""
    out: dict = {}
    for key, allowed in CODES.items():
        v = code.get(key)
        if v is None or v == "":
            continue
        if isinstance(v, bool) or v not in allowed:
            raise ValueError(key)
        out[key] = v
    for key in ("start", "end"):
        v = code.get(key)
        if v is not None:
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not 0 <= v <= 86400:
                raise ValueError(key)
            out[key] = round(float(v), 2)
    if "start" in out and "end" in out and out["end"] <= out["start"]:
        raise ValueError("end")
    for key in ("context", "evidence", "alternatives", "note"):
        if code.get(key):
            out[key] = str(code[key]).strip()[:1000]
    if "verdict" not in out:
        raise ValueError("verdict")
    # An interpretation needs its alternatives, and "supported" needs evidence.
    if out.get("status") in ("supported", "possible") and not out.get("alternatives"):
        raise ValueError("alternatives")
    if out.get("status") == "supported" and not out.get("evidence"):
        raise ValueError("evidence")
    return out


def alpha(units: list[list], ordinal: bool = False) -> float | None:
    """Krippendorff's alpha. Each unit lists the values its coders gave (None = missing)."""
    units = [[v for v in u if v is not None] for u in units]
    units = [u for u in units if len(u) > 1]
    values = sorted({v for u in units for v in u}, key=lambda v: (str(type(v)), v))
    if len(values) < 2:
        return None  # no variation: alpha is undefined, however well people agree
    n = Counter(v for u in units for v in u)
    total = sum(n.values())

    def distance(a, b) -> float:
        if not ordinal:
            return float(a != b)
        i, j = sorted((values.index(a), values.index(b)))
        return (sum(n[v] for v in values[i:j + 1]) - (n[a] + n[b]) / 2) ** 2
    seen = sum(2 * distance(a, b) / (len(u) - 1) for u in units for a, b in combinations(u, 2)) / total
    chance = sum(2 * n[a] * n[b] * distance(a, b) for a, b in combinations(values, 2)) / (total * (total - 1))
    return 1 - seen / chance if chance else None


LEAST_FOR_ALPHA = 10   # events coded by two people; alpha from fewer says nothing


def agreement(codes: dict[str, dict[str, dict]]) -> dict[str, dict]:
    """Per category, over events coded by two people or more: {event: {coder: code}}."""
    out = {}
    for key in AGREED:
        units = [[c.get(key) for c in by.values()] for by in codes.values() if len(by) > 1]
        if key == "verdict":  # a corrected movement is still a movement
            units = [["confirmed" if v == "corrected" else v for v in u] for u in units]
        pairs = [(a, b) for u in units for a, b in combinations([v for v in u if v is not None], 2)]
        if not pairs:
            continue
        n = sum(sum(v is not None for v in u) > 1 for u in units)
        a = alpha(units, key in ORDINAL) if n >= LEAST_FOR_ALPHA else None
        out[key] = {"events": n, "same": round(sum(x == y for x, y in pairs) / len(pairs), 3),
                    "alpha": None if a is None else round(a, 3), "scale": "ordinal" if key in ORDINAL else "nominal"}
    return out


# --------------------------------------------------------------------------- #
# Individual baselines
# --------------------------------------------------------------------------- #
def settled(by: dict[str, dict]) -> bool | None:
    """Whether coders say an event is a movement of the speaker; None if they are split."""
    yes = sum(c.get("verdict") in ("confirmed", "corrected") for c in by.values())
    no = sum(c.get("verdict") == "rejected" for c in by.values())
    return None if yes == no else yes > no


def reviewed_profile(moves: dict, coded: dict) -> dict:
    """The profile after people's checks: rejected events out, confirmed doubtful ones and
    added ones in, corrected times and codes used. Unchecked proposals count as proposed."""
    codes, events = coded.get("codes", {}), []
    proposed = {e["id"]: e for e in moves["events"]}
    added = {i: {**e, "limits": [], "level": None, "kinesphere": None, "direction": None}
             for i, e in coded.get("events", {}).items() if i.startswith("M-") and codes.get(i)}
    for i, e in {**proposed, **added}.items():
        by = codes.get(i, {})
        real = settled(by) if by else None
        if real is False:
            continue
        if real:
            fixes = [c for c in by.values() if c.get("verdict") == "corrected" or i in added]
            last = max(fixes, key=lambda c: c.get("saved", ""), default={})
            e = {**e, **{k: last[k] for k in ("start", "end", "direction", "level", "kinesphere") if k in last},
                 "limits": [x for x in e["limits"] if x != "tracking_jump"]}
        events.append({**e, "duration": round(e["end"] - e["start"], 2)})
    out = profile(events, moves["observed"], {"any": []}, 0.0)
    out["thirds"] = moves["profile"]["thirds"]
    return out


# --------------------------------------------------------------------------- #
# Learning from people's checks
# --------------------------------------------------------------------------- #
# Like the context check's saved sentences: nothing is retrained, the most similar earlier
# decisions are looked up. It only ever advises on "is this a movement of the speaker?";
# Effort, gesture and meaning stay with people, and advice never changes a figure.
FEATURES = ("duration", "amplitude", "speed", "acceleration", "visibility", "tracked", "turns")
NEIGHBOURS = 5
LEAST_EXAMPLES, LEAST_EACH = 20, 5


def features(event: dict) -> dict:
    out = {k: float(event[k]) for k in FEATURES
           if isinstance(event.get(k), (int, float)) and not isinstance(event.get(k), bool) and math.isfinite(event[k])}
    if not out:
        return {}
    limits = event.get("limits") if isinstance(event.get("limits"), list) else []
    return {**out, "jump": float("tracking_jump" in limits), "head": float(event.get("regions") == ["HD"])}


def _table(rows: list[dict]) -> np.ndarray:
    keys = FEATURES + ("jump", "head")
    # Logarithms: twice as fast matters as much from 1 to 2 as from 2 to 4.
    return np.array([[math.log1p(max(0.0, r.get(k, 0.0))) for k in keys] for r in rows], float)


def _vote(x: np.ndarray, known: np.ndarray, real: np.ndarray) -> float:
    near = np.argsort(((known - x) ** 2).sum(axis=1), kind="stable")[:NEIGHBOURS]
    return float(real[near].mean())


def learn(examples: list[tuple[dict, bool]], events: list[dict]) -> dict:
    """Advice for `events`: the share of the most similar checked events that were real.

    Given only once it has earned it: tested by hiding each example in turn, it must agree
    with people more often than always giving their commonest answer would."""
    n, no = len(examples), sum(not r for _, r in examples)
    out = {"examples": n, "rejected": no, "needed": LEAST_EXAMPLES, "needed_each": LEAST_EACH,
           "accuracy": None, "ready": False, "advice": {}}
    if n < LEAST_EXAMPLES or min(no, n - no) < LEAST_EACH:
        return out
    table, real = _table([f for f, _ in examples]), np.array([r for _, r in examples], float)
    spread = table.std(axis=0)
    spread[spread < 1e-6] = 1.0
    table = table / spread
    keep = ~np.eye(n, dtype=bool)
    right = sum((_vote(table[i], table[keep[i]], real[keep[i]]) > 0.5) == bool(real[i]) for i in range(n))
    out["accuracy"] = round(right / n, 3)
    out["ready"] = right > max(no, n - no)
    if out["ready"]:
        for e in events:
            if f := features(e):
                out["advice"][e["id"]] = round(_vote(_table([f])[0] / spread, table, real), 2)
    return out


COMPARED = ("gpm", "gpm_right", "gpm_left", "gpm_both", "head_pm", "duration", "amplitude", "bilateral")
LEAST_RECORDINGS = 3


def against_baseline(now: dict, others: list[dict]) -> dict[str, dict]:
    """Z = (X - mean) / standard deviation, over other recordings of the same person."""
    out = {}
    for key in COMPARED:
        past = [o[key] for o in others if o.get(key) is not None]
        if now.get(key) is None or len(past) < LEAST_RECORDINGS:
            continue
        mean, sd = float(np.mean(past)), float(np.std(past, ddof=1))
        out[key] = {"value": now[key], "mean": round(mean, 2), "sd": round(sd, 2), "n": len(past),
                    "z": round((now[key] - mean) / sd, 2) if sd > 1e-6 else None}
    return out
