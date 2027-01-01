"""People's movement codes and recording details.

Kept in shared/ like the team's other data, so a git push takes one coder's work to the
second coder's computer. Videos and landmarks are never stored here: a recording is known
only by its video ID (the start of the file's SHA-256), the same on every computer.
"""
from __future__ import annotations

import re
import threading
from datetime import datetime, timezone

from . import movement
from .store import _DATA, _read_json, _write_json

CODES_PATH = _DATA / "movement_codes.json"
_LOCK = threading.Lock()

SETTINGS = ("podium", "seated_address", "interview", "press_conference", "debate", "rally", "meeting", "other")
VIEWS = ("single", "several", "moving")
PERMISSIONS = ("public_broadcast", "consent", "other_basis")
VIDEO_ID = re.compile(r"[0-9a-f]{12}")
CODER_ID = re.compile(r"[A-Za-z0-9_-]{1,12}")
EVENT_ID = re.compile(r"(M-)?[A-Z]{2}-\d{5}(-\d{1,3})?")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _check(pattern: re.Pattern, value: str, name: str) -> str:
    if not isinstance(value, str) or not pattern.fullmatch(value):
        raise ValueError(name)
    return value


def view(video_id: str, coder: str = "") -> dict:
    """What `coder` may see. Coders must work independently, so for events they have not
    coded yet only the number of other coders is given, never what those decided."""
    _check(VIDEO_ID, video_id, "video_id")
    rec = _read_json(CODES_PATH, {}).get(video_id, {})
    codes = rec.get("codes", {})
    mine = {e: by[coder] for e, by in codes.items() if coder in by} if coder else {}
    return {"recording": rec.get("recording", {}), "mine": mine,
            "others": {e: n for e, by in codes.items() if (n := sum(c != coder for c in by))},
            "compare": {e: {c: x for c, x in codes[e].items() if c != coder} for e in mine if len(codes[e]) > 1},
            "added": {e: x for e, x in rec.get("events", {}).items() if e.startswith("M-") and codes.get(e)},
            "coders": sorted({c for by in codes.values() for c in by}),
            "agreement": movement.agreement(codes)}


def save_code(video_id: str, coder: str, event: dict, code: dict) -> None:
    _check(VIDEO_ID, video_id, "video_id")
    _check(CODER_ID, coder, "coder")
    eid = _check(EVENT_ID, event.get("id"), "event")
    regions = event.get("regions")
    if not isinstance(regions, list) or not regions or any(r not in movement.REGIONS for r in regions):
        raise ValueError("regions")
    span = [event.get("start"), event.get("end")]
    if any(isinstance(x, bool) or not isinstance(x, (int, float)) for x in span) or not 0 <= span[0] < span[1] <= 86400:
        raise ValueError("event")
    side = event.get("laterality")
    if side not in movement.CODES["laterality"]:
        raise ValueError("laterality")
    clean = movement.check_code(code)
    with _LOCK:
        data = _read_json(CODES_PATH, {}, strict=True)
        rec = data.setdefault(video_id, {})
        rec.setdefault("events", {}).setdefault(eid, {
            "regions": regions, "laterality": side, "start": round(float(span[0]), 2), "end": round(float(span[1]), 2),
            "algorithm": movement.ALGORITHM_VERSION if not eid.startswith("M-") else "human"})
        if not eid.startswith("M-") and (features := movement.features(event)):
            rec["events"][eid]["features"] = features
        rec.setdefault("codes", {}).setdefault(eid, {})[coder] = {
            **clean, "codebook": movement.CODEBOOK_VERSION, "saved": _now()}
        _write_json(CODES_PATH, data)


def delete_code(video_id: str, coder: str, event_id: str) -> None:
    """Withdraw one's own code; other coders' work is untouched."""
    with _LOCK:
        data = _read_json(CODES_PATH, {}, strict=True)
        rec = data.get(video_id, {})
        by = rec.get("codes", {}).get(event_id, {})
        if by.pop(coder, None) is None:
            return
        if not by:
            rec["codes"].pop(event_id)
            rec.get("events", {}).pop(event_id, None)
        _write_json(CODES_PATH, data)


def clean_recording(details: dict) -> dict:
    out = {}
    for key, allowed in (("setting", SETTINGS), ("view", VIEWS), ("permission", PERMISSIONS)):
        if details.get(key):
            if details[key] not in allowed:
                raise ValueError(key)
            out[key] = details[key]
    if details.get("date"):
        try:
            out["date"] = datetime.strptime(str(details["date"]), "%Y-%m-%d").date().isoformat()
        except ValueError:
            raise ValueError("date") from None
    for key, most in (("source", 300), ("limitations", 1000)):
        if details.get(key):
            out[key] = str(details[key]).strip()[:most]
    return out


def save_recording(video_id: str, details: dict) -> dict:
    _check(VIDEO_ID, video_id, "video_id")
    out = clean_recording(details)
    with _LOCK:
        data = _read_json(CODES_PATH, {}, strict=True)
        data.setdefault(video_id, {})["recording"] = out
        _write_json(CODES_PATH, data)
    return out


# What an event looked like, kept beside the codes so later videos can learn from them.
def record(video_id: str) -> dict:
    _check(VIDEO_ID, video_id, "video_id")
    return _read_json(CODES_PATH, {}).get(video_id, {})


def examples() -> list[tuple[dict, bool]]:
    """(features, was it really a movement) for every proposal people have judged. Events
    on which people are split are left out."""
    out = []
    for rec in _read_json(CODES_PATH, {}).values():
        for eid, by in rec.get("codes", {}).items():
            features = rec.get("events", {}).get(eid, {}).get("features")
            real = movement.settled(by)
            if features and real is not None:
                out.append((features, real))
    return out
