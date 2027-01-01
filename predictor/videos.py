"""The videos on file for each stakeholder, and what they add up to.

Results (measurements and movement events, no pictures) are one small file per video in
shared/videos/, so git carries them to the team. The clips and raw landmarks are far too
large for git: they stay in videos/ on the computer that analyzed them, and only if kept.

Who is in a video is always chosen by a person. Faces are never recognized.
"""
from __future__ import annotations

import json
import re
import secrets
import shutil
import time
from datetime import date
from pathlib import Path

import numpy as np

from . import movement, movement_store
from .store import _DATA, SharedFileConflict, _read_json

RECORDS = _DATA / "videos"
CLIPS = _DATA.parent / "videos"            # not committed
TICKET_SECONDS = 6 * 3600
_tickets: dict[str, tuple[str, float]] = {}


def _path(video_id: str) -> Path:
    return RECORDS / f"{movement_store._check(movement_store.VIDEO_ID, video_id, 'video_id')}.json"


def get(video_id: str) -> dict | None:
    return _read_json(_path(video_id), None)


def clip(video_id: str) -> Path | None:
    movement_store._check(movement_store.VIDEO_ID, video_id, "video_id")
    return next((f for f in CLIPS.glob(f"{video_id}.*") if f.suffix != ".npz"), None)


def landmarks(video_id: str) -> Path:
    movement_store._check(movement_store.VIDEO_ID, video_id, "video_id")
    return CLIPS / f"{video_id}.npz"


def save(video_id: str, speaker: str, title: str, result: dict, clip_from: Path | None = None,
         raw_from: Path | None = None) -> dict:
    old = _read_json(_path(video_id), None, strict=True) or {}
    record = {"video_id": video_id, "speaker": speaker, "title": (title or old.get("title") or "")[:120],
              "added": old.get("added") or date.today().isoformat(),
              "algorithm": movement.ALGORITHM_VERSION, "result": result}
    if clip_from or raw_from:
        CLIPS.mkdir(parents=True, exist_ok=True)
    if clip_from:
        shutil.move(str(clip_from), CLIPS / f"{video_id}{clip_from.suffix.lower()}")
    if raw_from and raw_from.exists():
        shutil.copyfile(raw_from, landmarks(video_id))
    RECORDS.mkdir(parents=True, exist_ok=True)
    _path(video_id).write_text(json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n", encoding="utf-8")
    return record


def remove(video_id: str) -> bool:
    """Take a video out of its profile and delete the clip. People's movement codes stay:
    they are work of their own, and count again if the same file is added later."""
    path = _path(video_id)
    if not path.exists():
        return False
    for f in list(CLIPS.glob(f"{video_id}.*")):
        f.unlink(missing_ok=True)
    path.unlink()
    return True


def _of(speaker: str) -> list[dict]:
    found = []
    for f in RECORDS.glob("*.json"):
        try:
            rec = _read_json(f, None)
        except SharedFileConflict:
            rec = None
        if rec and rec.get("speaker") == speaker:
            found.append(rec)
    return found


def remove_speaker(speaker: str) -> None:
    for rec in _of(speaker):
        remove(rec["video_id"])


def _summary(rec: dict) -> dict:
    """One video with its figures recalculated from people's checks so far."""
    vid, result = rec["video_id"], rec["result"]
    coded = movement_store.record(vid)
    moves = result.get("movement") or {}
    figures = movement.reviewed_profile(moves, coded) if moves else {}
    checked = {e for e, by in coded.get("codes", {}).items() if by}
    return {"video_id": vid, "title": rec.get("title", ""), "added": rec.get("added", ""),
            "recording": coded.get("recording", {}), "duration": result.get("duration"),
            "speaker_seen": result.get("coverage", {}).get("speaker"), "profile": figures,
            "events": len(moves.get("events", [])), "checked": len(checked),
            "algorithm": rec.get("algorithm"), "clip": clip(vid) is not None}


def portfolio(speaker: str) -> dict:
    """This person's videos, newest first, and their usual level in each kind of setting."""
    rows = [_summary(r) for r in _of(speaker)]
    rows.sort(key=lambda r: (r["recording"].get("date") or r["added"], r["added"]), reverse=True)
    usual: dict[str, dict] = {}
    for r in rows:
        if r["algorithm"] == movement.ALGORITHM_VERSION and r["recording"].get("setting"):
            usual.setdefault(r["recording"]["setting"], []).append(r["profile"])
    return {"videos": rows, "needed": movement.LEAST_RECORDINGS, "usual": {
        s: {"videos": len(ps), "figures": {k: {"mean": round(float(np.mean(v)), 2), "n": len(v)}
            for k in movement.COMPARED if (v := [p[k] for p in ps if p.get(k) is not None])}}
        for s, ps in usual.items()}}


def compare(video_id: str) -> dict:
    """This video against the same person's other videos in the same kind of setting."""
    rec = get(video_id)
    if not rec:
        return {"speaker": None}
    now = _summary(rec)
    others = [_summary(r) for r in _of(rec["speaker"]) if r["video_id"] != video_id]
    setting = now["recording"].get("setting")
    same = [o["profile"] for o in others if setting and o["recording"].get("setting") == setting
            and o["algorithm"] == rec.get("algorithm")]
    return {"speaker": rec["speaker"], "setting": setting, "comparable": len(same), "elsewhere": len(others) - len(same),
            "needed": movement.LEAST_RECORDINGS, "profile": now["profile"], "checked": now["checked"],
            "z": movement.against_baseline(now["profile"], same)}


# A <video> element cannot send the login header, so it gets a short-lived secret address.
def ticket(video_id: str) -> str | None:
    if not clip(video_id):
        return None
    now = time.time()
    for k in [k for k, (_, until) in _tickets.items() if until < now]:
        _tickets.pop(k, None)
    key = secrets.token_urlsafe(24)
    _tickets[key] = (video_id, now + TICKET_SECONDS)
    return key


def clip_for(key: str) -> Path | None:
    video_id, until = _tickets.get(key, ("", 0.0))
    return clip(video_id) if until > time.time() else None


def clean_title(name: str) -> str:
    return re.sub(r"\.[A-Za-z0-9]{2,4}$", "", re.sub(r"[\x00-\x1f\\/]+", " ", name)).strip()[:120]
