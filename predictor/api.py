"""HTTP API over the scoring engine, for the Angular front-end to consume.

Run:  uvicorn predictor.api:app --reload
Docs: http://127.0.0.1:8000/docs

Endpoints return the engine's structured output verbatim (counts, matched
phrases, bands, norming stats) so the front-end can render as much or as little
detail as it wants, and so later scoring-science work has everything exposed.
"""
from __future__ import annotations

import json
import os

import httpx
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

from .lta import TRAITS as LTA_TRAITS
from .vics import score_vics
from .score import analyze_with_bands, build_norm
from .mock_speeches import MOCK_SPEECHES
from . import llm
from . import stakeholders as stk
from . import auth
from . import dossier
from . import context as ctx
from . import entities
from . import ingroup
from . import labels_sync
from . import movement
from . import movement_store
from . import nonverbal
from . import videos
from .extract import ExtractError, MAX_BYTES, extract_text
from .highlight import scorer_spans
from .speeches import split_speeches
from .store import SharedFileConflict

app = FastAPI(title="PoliticalPredictor", version="0.1.0",
              summary="LTA + VICS at-a-distance speech scoring")


@app.exception_handler(SharedFileConflict)
async def shared_file_conflict(request: Request, exc: SharedFileConflict):
    """A shared data file is broken (usually a git merge conflict): say which, change nothing."""
    from fastapi.responses import JSONResponse
    return JSONResponse(status_code=409, content={"detail": str(exc)})


@app.middleware("http")
async def security_headers(request: Request, call_next):
    """Baseline hardening headers on every response (OWASP A05 / XSS defense)."""
    resp = await call_next(request)
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["X-Frame-Options"] = "DENY"
    resp.headers["Referrer-Policy"] = "no-referrer"
    resp.headers["Content-Security-Policy"] = "default-src 'none'; frame-ancestors 'none'"
    return resp

# CORS: defaults to "*" for local dev; set ALLOWED_ORIGINS (comma-separated) in
# production to restrict to your frontend domain(s).
_origins_env = os.environ.get("ALLOWED_ORIGINS", "*").strip()
_allow_origins = ["*"] if _origins_env == "*" else [
    o.strip() for o in _origins_env.split(",") if o.strip()
]
app.add_middleware(
    CORSMiddleware,
    allow_origins=_allow_origins,
    allow_methods=["*"],
    allow_headers=["*"],
)


class AnalyzeRequest(BaseModel):
    text: str = Field(..., min_length=1, description="Speech / interview text")
    norming_corpus: list[str] | None = Field(
        None, description="Optional texts to norm LTA bands against; "
                          "defaults to the bundled mock-speech corpus.")
    language: str = Field("en", description="Language for LLM prose output (e.g. en, ar)")
    speaker: str | None = Field(None, description="Stakeholder id of the speaker; their own "
                                                  "country is left out of the places named")
    reactors: list[str] | None = Field(None, description="Stakeholder ids the AI reacts for "
                                                         "(up to 12); the rest get the keyword guess")
    setting: dict | None = Field(None, description="Speech metadata for the in-group analysis: "
                                                   "event, host, audience, location, date")


class BatchRequest(BaseModel):
    texts: list[str] = Field(..., min_length=1)
    norming_corpus: list[str] | None = None


class NewStakeholder(BaseModel):
    name: str = Field(..., min_length=1)
    role: str = ""
    category: str | None = None  # organization / state / government / other; guessed if empty
    scope: str = ""
    personality: str = ""
    values: list[str] = []
    supports: list[str] = []
    opposes: list[str] = []
    concerns: list[str] = []
    responses: list[str] = []
    speech_text: str | None = Field(None, description="Paste a new baseline speech")
    speech_from: str | None = Field(None, description="Reuse an existing baseline speech id")
    language: str = "en"


class LoginRequest(BaseModel):
    username: str = Field(..., min_length=1)
    password: str = Field(..., min_length=1)
    captcha_id: str = Field("", description="Self-hosted captcha challenge id")
    captcha_answer: str = Field("", description="The user's captcha answer")


class PasswordCheck(BaseModel):
    password: str = Field(..., min_length=1)


def _norm_for(corpus: list[str] | None):
    # None lets analyze_with_bands pick the default norm for the text's language.
    return build_norm(corpus) if corpus else None


@app.get("/health")
def health() -> dict:
    return {"status": "ok"}


@app.get("/auth/captcha")
def captcha() -> dict:
    """Issue a fresh self-hosted captcha challenge (public)."""
    return auth.new_captcha()


@app.post("/auth/login")
def login(req: LoginRequest, request: Request) -> dict:
    """Verify captcha + credentials, then issue a session token."""
    ip = request.client.host if request.client else "unknown"
    auth.rate_limit(ip)
    if not auth.check_captcha(req.captcha_id, req.captcha_answer):
        raise HTTPException(status_code=400, detail="captcha")
    if not auth.verify_password(req.username, req.password):
        raise HTTPException(status_code=401, detail="Invalid username or password.")
    auth.clear_attempts(ip)
    return {"token": auth.issue_token(req.username), "username": req.username}


@app.post("/auth/verify-password")
def verify_password(body: PasswordCheck, user: str = Depends(auth.require_auth)) -> dict:
    """Re-confirm the logged-in user's password (used to gate the PDF export)."""
    return {"ok": auth.verify_password(user, body.password)}


@app.get("/meta")
def meta(user: str = Depends(auth.require_auth)) -> dict:
    """Static metadata the UI can use to lay out results."""
    return {
        "lta_traits": list(LTA_TRAITS),
        "vics_indices": list(score_vics("placeholder text").keys()),
        "norming_corpus_default": list(MOCK_SPEECHES.keys()),
        "llm_available": llm.available(),
        "max_ai_reactors": stk.MAX_AI_REACTORS,
        "default_reactors": stk.DEFAULT_REACTORS,
    }


@app.get("/mock-speeches")
def mock_speeches(user: str = Depends(auth.require_auth)) -> dict:
    """The labelled synthetic speeches (handy as front-end demo input)."""
    return MOCK_SPEECHES


@app.post("/analyze")
def analyze_endpoint(req: AnalyzeRequest, user: str = Depends(auth.require_auth)) -> dict:
    norm = _norm_for(req.norming_corpus)
    home = _home(req.speaker)
    # `spans`: where each counted word sits in the text, for highlighting;
    # `entities`: where countries/organizations are named, and what is said of them.
    # `ingroup`: who "we" are in each sentence and the in-group bias per group (predictor.ingroup).
    return {**analyze_with_bands(req.text, norm), "spans": scorer_spans(req.text),
            "entities": entities.find(req.text, home),
            "entity_summary": entities.summarize(req.text, exclude=home), "home": [entities.info(k) for k in home],
            "ingroup": ingroup.analyze(req.text, req.speaker or None, req.setting)}


def _home(speaker: str | None) -> tuple:
    """The speaker's own country, to leave out of the places named."""
    key = stk.home_country(speaker)
    return (key,) if key else ()


# --- Context check ---------------------------------------------------------
class ContextRequest(BaseModel):
    text: str = Field(..., min_length=1)
    decisions: dict | None = None
    norming_corpus: list[str] | None = None
    source: str = "person"
    speaker: str | None = None
    setting: dict | None = None


@app.post("/context/review")
def context_review(req: ContextRequest, user: str = Depends(auth.require_auth)) -> dict:
    """Every sentence with a marked word or a named country/organization."""
    return ctx.review(req.text, _home(req.speaker))


@app.post("/context/rescore")
def context_rescore(req: ContextRequest, user: str = Depends(auth.require_auth)) -> dict:
    """The word-scorer result again, with the context decisions applied."""
    out = ctx.rescore(req.text, req.decisions, _norm_for(req.norming_corpus))
    home = _home(req.speaker)
    return {**out, "spans": scorer_spans(req.text), "entities": entities.find(req.text, home),
            "entity_summary": entities.summarize(req.text, ctx.tone_map(req.decisions), exclude=home),
            "home": [entities.info(k) for k in home],
            "ingroup": ingroup.analyze(req.text, req.speaker or None, req.setting,
                                       (req.decisions or {}).get("groups"))}


# --- In-group bias in context ----------------------------------------------
class InGroupRequest(BaseModel):
    text: str = Field(..., min_length=1)
    speaker: str | None = None
    setting: dict | None = None
    decisions: list[dict] | None = Field(None, description="Reviewed sentences: "
                                         "{sentence, group, voice, cats, source}")


@app.post("/ingroup")
def ingroup_endpoint(req: InGroupRequest, user: str = Depends(auth.require_auth)) -> dict:
    """The contextual in-group analysis again, with reviewed sentences applied."""
    return ingroup.analyze(req.text, req.speaker or None, req.setting, req.decisions)


def _ingroup_ai(req: InGroupRequest) -> dict:
    try:
        return ingroup.ai_check(req.text, req.speaker or None, req.setting, req.decisions)
    except llm.LLMNotConfigured as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    except httpx.ConnectError:
        raise HTTPException(status_code=503, detail=llm.not_running_reason())


@app.post("/jobs/ingroup")
def job_ingroup(req: InGroupRequest, user: str = Depends(auth.require_auth)) -> dict:
    """Karnak checks the ambiguous and borderline sentences (referent, voice, categories);
    the rule-based scorer then recomputes. Poll GET /jobs/{id}."""
    return {"job": _start_job("ingroup", _ingroup_ai, req)}


@app.post("/context/ai")
def context_ai_start(req: ContextRequest, user: str = Depends(auth.require_auth)) -> dict:
    """Start Karnak's sentence-by-sentence context check; poll GET /context/ai/{job}."""
    # The saved examples go with it: reused for sentences decided before, shown to Karnak for the rest.
    # Examples that arrived with a `git pull` are read in first.
    labels_sync.pull_in(stk._store)
    return {"job": ctx.start_ai(req.text, stk._store.labels(), _home(req.speaker))}


@app.get("/context/ai/{job_id}")
def context_ai_status(job_id: str, user: str = Depends(auth.require_auth)) -> dict:
    job = ctx.job_status(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="No such job.")
    return job


@app.delete("/context/ai/{job_id}")
def context_ai_cancel(job_id: str, user: str = Depends(auth.require_auth)) -> dict:
    return {"cancelled": ctx.cancel(job_id)}


@app.post("/context/labels")
def context_save_labels(req: ContextRequest, user: str = Depends(auth.require_auth)) -> dict:
    """Keep the reviewed sentences as labelled examples, for training a model later."""
    records = ctx.label_records(req.text, req.decisions or {}, req.source[:20])
    labels_sync.pull_in(stk._store)
    stk._store.save_labels(records)
    # Mirror to shared/context_labels.jsonl, which travels with the repository.
    total = labels_sync.export(stk._store)
    return {"saved": len(records), "total": total}


@app.get("/context/labels")
def context_labels(user: str = Depends(auth.require_auth)) -> dict:
    """Every labelled sentence saved so far (download for training)."""
    labels_sync.pull_in(stk._store)
    rows = stk._store.labels()
    return {"total": len(rows), "labels": rows, "sync": labels_sync.last_report}


# On start: take in examples that came with the repository, then make sure the shared
# file holds this computer's examples too (so they go out with the next push).
try:
    labels_sync.pull_in(stk._store, force=True)
    labels_sync.export(stk._store)
except Exception as _exc:  # never stop the server over the shared file
    print(f"[labels] could not sync shared/context_labels.jsonl: {_exc}")


@app.post("/extract-text")
async def extract_text_endpoint(filename: str, request: Request,
                                user: str = Depends(auth.require_auth)) -> dict:
    """The speech text of an uploaded .txt, .pdf or .docx (the file is the raw body)."""
    data = bytearray()
    async for chunk in request.stream():
        data += chunk
        if len(data) > MAX_BYTES:
            raise HTTPException(status_code=413, detail="file-too-big")
    try:
        text = await run_in_threadpool(extract_text, filename, bytes(data))
    except ExtractError as exc:
        raise HTTPException(status_code=422, detail=exc.code) from exc
    return {"text": text, "speeches": split_speeches(text)}


@app.post("/split-speeches")
def split_speeches_endpoint(req: AnalyzeRequest, user: str = Depends(auth.require_auth)) -> dict:
    """The separate speakers in a pasted document (empty if there aren't several)."""
    return {"speeches": split_speeches(req.text)}


@app.post("/analyze/batch")
def analyze_batch(req: BatchRequest, user: str = Depends(auth.require_auth)) -> dict:
    norm = _norm_for(req.norming_corpus)
    return {"results": [analyze_with_bands(t, norm) for t in req.texts]}


@app.get("/stakeholders")
def stakeholders_list(language: str = "en", user: str = Depends(auth.require_auth)) -> dict:
    """The stakeholder panel (built-in + user-added), in the interface language."""
    lang = "ar" if language == "ar" else "en"
    removed = stk.REMOVED_BUILTINS
    if lang == "ar":
        from .stakeholders_ar import AR
        removed = [{**r, "name": AR.get(r["id"], {}).get("name", r["name"])} for r in removed]
    return {"stakeholders": stk.public_list(lang), "removed": removed}


@app.get("/stakeholders/speeches")
def stakeholder_speeches(user: str = Depends(auth.require_auth)) -> dict:
    """Baseline speeches on disk, for the 'reuse an existing speech' picker."""
    return {"speeches": stk.list_speeches()}


@app.post("/stakeholders")
def add_stakeholder_endpoint(req: NewStakeholder, user: str = Depends(auth.require_auth)) -> dict:
    """Add a stakeholder; calibrate it if a baseline speech is provided."""
    try:
        return stk.add_stakeholder(req.model_dump(), language=req.language)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.delete("/stakeholders/{sid}")
def delete_stakeholder_endpoint(sid: str, user: str = Depends(auth.require_auth)) -> dict:
    """Remove a stakeholder from the panel."""
    built_in = any(s["id"] == sid for s in stk._BUILTIN)
    if not stk.delete_stakeholder(sid):
        raise HTTPException(status_code=404, detail="No such stakeholder.")
    if not built_in:  # a built-in one can be restored, videos and all
        videos.remove_speaker(sid)
    return {"deleted": sid}


@app.get("/stakeholders/{sid}/dossier")
def stakeholder_dossier(sid: str, language: str = "en",
                        user: str = Depends(auth.require_auth)) -> dict:
    """Profile of one stakeholder: compiled background, leadership style and alliances,
    plus recent coverage from trusted outlets in their country and abroad."""
    person = next((s for s in stk.STAKEHOLDERS if s["id"] == sid), None)
    if person is None:
        raise HTTPException(status_code=404, detail="No such stakeholder.")
    lang = "ar" if language == "ar" else "en"
    out = dossier.build(person, language=lang)
    prof = dossier.in_arabic(sid, out["profile"]) if lang == "ar" else out["profile"]
    out = {**out, "profile": dossier.with_edits(sid, prof, stk.profile_edit(sid))}
    return {**out, "person": stk._public(stk.localized(person, lang)), "word_profile": stk.word_profile(sid),
            "entities": stk.entity_profile(sid), "ingroup": stk.ingroup_profile(sid)}


@app.get("/stakeholders/{sid}/ingroup")
def stakeholder_ingroup_profile(sid: str, user: str = Depends(auth.require_auth)) -> dict:
    """In-group bias per group (country, each recorded organisation, collectives) across
    this person's speeches on file, each speech read in its own setting."""
    if not any(s["id"] == sid for s in stk.STAKEHOLDERS):
        raise HTTPException(status_code=404, detail="No such stakeholder.")
    return stk.ingroup_profile(sid)


@app.get("/stakeholders/{sid}/ingroup/{key}")
def stakeholder_ingroup(sid: str, key: str, user: str = Depends(auth.require_auth)) -> dict:
    """This person's in-group bias toward one group (their country, an organisation they
    belong to, a collective), with the passages from their speeches on file."""
    if not any(s["id"] == sid for s in stk.STAKEHOLDERS):
        raise HTTPException(status_code=404, detail="No such stakeholder.")
    out = stk.ingroup_group(sid, key)
    if not out:
        raise HTTPException(status_code=404, detail="No such group for this person.")
    return out


@app.get("/stakeholders/{sid}/entities/{key}")
def stakeholder_entity(sid: str, key: str, user: str = Depends(auth.require_auth)) -> dict:
    """Everything this person said about one country/organization in their speeches on file."""
    found = next((e for e in stk.entity_profile(sid) if e["key"] == key), None)
    if found is None:
        raise HTTPException(status_code=404, detail="Not named in this person's speeches.")
    return found


class NewSpeech(BaseModel):
    text: str
    title: str = ""
    context: dict | None = None
    setting: dict | None = None   # event, host, audience, location, date


@app.post("/stakeholders/{sid}/speeches")
def add_stakeholder_speech(sid: str, req: NewSpeech, user: str = Depends(auth.require_auth)) -> dict:
    """Save one of this person's speeches; returns the updated word-scorer profile."""
    if not any(s["id"] == sid for s in stk.STAKEHOLDERS):
        raise HTTPException(status_code=404, detail="No such stakeholder.")
    try:
        return stk.add_speech(sid, req.text, req.title, req.context, req.setting)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.delete("/stakeholders/{sid}/speeches/{speech_id}")
def delete_stakeholder_speech(sid: str, speech_id: str, user: str = Depends(auth.require_auth)) -> dict:
    """Remove a saved speech; returns the updated word-scorer profile."""
    if not stk.delete_speech(sid, speech_id):
        raise HTTPException(status_code=404, detail="No such saved speech.")
    return stk.word_profile(sid)


@app.get("/stakeholders/{sid}/mentions/{country}")
def stakeholder_mentions(sid: str, country: str, user: str = Depends(auth.require_auth)) -> dict:
    """What a built-in stakeholder said about one of their partner or rival countries."""
    prof = {**(dossier.PROFILES.get(sid) or {}), **stk.profile_edit(sid)}
    listed = {dossier.country_of(l) for l in (prof.get("partners", []) + prof.get("frictions", []))}
    if country not in listed or sid not in dossier.ALIASES:
        raise HTTPException(status_code=404, detail="No such country in this profile.")
    return dossier.mentions(sid, country)


class EditStakeholder(BaseModel):
    name: str | None = None
    role: str | None = None
    category: str | None = None
    personality: str | None = None
    values: list[str] | None = None
    supports: list[str] | None = None
    opposes: list[str] | None = None
    concerns: list[str] | None = None
    profile: dict | None = None  # background, leadership_style, personality_type, memberships, partners, frictions


@app.put("/stakeholders/{sid}")
def edit_stakeholder(sid: str, req: EditStakeholder, user: str = Depends(auth.require_auth)) -> dict:
    """Change a stakeholder's details and profile; the original stays and can be restored."""
    try:
        return {"stakeholder": stk.edit_stakeholder(sid, req.model_dump(exclude_none=True))}
    except KeyError:
        raise HTTPException(status_code=404, detail="No such stakeholder.")


@app.delete("/stakeholders/{sid}/edits")
def reset_stakeholder(sid: str, user: str = Depends(auth.require_auth)) -> dict:
    """Undo every change made in this stakeholder's profile."""
    stk.reset_stakeholder(sid)
    return {"ok": True}


@app.post("/stakeholders/{sid}/restore")
def restore_stakeholder_endpoint(sid: str, user: str = Depends(auth.require_auth)) -> dict:
    """Put a removed built-in stakeholder back on the panel."""
    if not stk.restore_stakeholder(sid):
        raise HTTPException(status_code=404, detail="No such removed stakeholder.")
    return {"restored": sid}


@app.post("/analyze/stakeholders")
def analyze_stakeholders(req: AnalyzeRequest, user: str = Depends(auth.require_auth)) -> dict:
    """Predict how each stakeholder reacts to the speech / policy text, with what
    each of them thinks of the countries and organizations the text names."""
    out = stk.react(req.text, language=req.language, reactors=req.reactors)
    keys = [e["key"] for e in entities.summarize(req.text, exclude=_home(req.speaker))]
    for r in out.get("reactions", []):
        r["views"] = stk.views_on(r["id"], keys, req.language) if keys else []
    return out


# --- Background jobs -------------------------------------------------------
# Karnak can take many minutes; run the AI steps on the server so a page refresh
# or another tab doesn't lose them. The page polls GET /jobs/{id}.
import threading as _threading
import time as _time
import hashlib as _hashlib
import tempfile as _tempfile
import uuid as _uuid
from pathlib import Path as _Path

_JOBS: dict[str, dict] = {}


def _start_job(kind: str, fn, *args, with_job: bool = False) -> str:
    """Run fn(*args) in the background. `with_job` hands fn the job itself first, to
    report job["progress"] and to notice that job["status"] is no longer "running"."""
    # A new request of the same kind (a re-run, or the same text in another language)
    # replaces the old one: Karnak would otherwise do both, one after the other.
    for old in _JOBS.values():
        if old["kind"] == kind and old["status"] == "running":
            old.update(status="stopped", error="Replaced by a newer request.", code=499)
            llm.cancel_job(old["id"])
    job = {"id": _uuid.uuid4().hex[:12], "kind": kind, "status": "running",
           "started": _time.time(), "result": None, "error": "", "code": 0, "progress": None}
    for old in sorted(_JOBS, key=lambda k: _JOBS[k]["started"])[:-20]:
        _JOBS.pop(old, None)
    _JOBS[job["id"]] = job

    def run():
        llm.begin_job(job["id"])
        try:
            result = fn(job, *args) if with_job else fn(*args)
            if job["status"] == "running":
                job["result"] = result
                job["status"] = "done"
        except HTTPException as exc:
            if job["status"] == "running":
                job.update(status="failed", error=str(exc.detail), code=exc.status_code)
        except llm.Stopped:
            job.update(status="stopped", error=llm.STOPPED_MESSAGE, code=499)
        except Exception as exc:  # keep the server up; report what went wrong
            if job["status"] == "running":
                job.update(status="failed", error=f"{type(exc).__name__}: {exc}"[:300], code=500)
    _threading.Thread(target=run, daemon=True).start()
    return job["id"]


@app.post("/ai/stop")
def stop_ai(user: str = Depends(auth.require_auth)) -> dict:
    """Stop AI: end every AI job and cut off the request Karnak is working on, so the
    next analysis starts straight away. Measuring a video doesn't use Karnak and goes on."""
    jobs = 0
    for job in _JOBS.values():
        if job["status"] == "running" and job["kind"] != "video":
            job.update(status="stopped", error=llm.STOPPED_MESSAGE, code=499)
            jobs += 1
    jobs += ctx.cancel_all()
    return {"stopped_jobs": jobs, "cut_off_requests": llm.stop_all()}


@app.post("/jobs/llm")
def job_llm(req: AnalyzeRequest, user: str = Depends(auth.require_auth)) -> dict:
    return {"job": _start_job("llm", analyze_llm, req, user)}


@app.post("/jobs/stakeholders")
def job_stakeholders(req: AnalyzeRequest, user: str = Depends(auth.require_auth)) -> dict:
    jid = _start_job("stakeholders", analyze_stakeholders, req, user)
    _JOBS[jid]["reactors_n"] = len(stk.chosen_reactors(req.reactors))
    return {"job": jid}


@app.get("/jobs/{job_id}")
def job_status(job_id: str, user: str = Depends(auth.require_auth)) -> dict:
    job = _JOBS.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="No such job (the server may have restarted).")
    if job["status"] == "running" and job["kind"] == "stakeholders":
        # For the loading meter: about 80 words of JSON per stakeholder.
        n = job.get("reactors_n") or stk.MAX_AI_REACTORS
        return {**job, "progress": {**llm.progress(job_id, 80 * n + 20), "people": n}}
    if job["status"] == "running" and job["kind"] == "video-text":
        return {**job, "progress": llm.progress(job_id, 250)}
    return job


@app.delete("/jobs/{job_id}")
def stop_job(job_id: str, user: str = Depends(auth.require_auth)) -> dict:
    """Stop one job: measuring a video, or Karnak's text about it."""
    job = _JOBS.get(job_id)
    if job is None or job["status"] != "running":
        return {"stopped": False}
    job.update(status="stopped", error=llm.STOPPED_MESSAGE, code=499)
    llm.cancel_job(job_id)
    return {"stopped": True}


# --- Video: face and movement analysis --------------------------------------
# The clip is kept in a temporary folder only while it is being measured. The body
# landmarks (numbers, no pictures) stay there for up to six hours, for the skeleton
# drawing and the CSV export.
_VIDEO_DIR = _Path(_tempfile.gettempdir()) / "cortex_video"


def _clear_old_videos() -> None:
    """Delete clips left behind if the server was closed in the middle of an analysis."""
    for f in _VIDEO_DIR.glob("*"):
        try:
            if _time.time() - f.stat().st_mtime > 6 * 3600:
                f.unlink()
        except OSError:
            pass


class VideoAbout(BaseModel):
    """Who is in a video, chosen by the person uploading it, and what the framework wants
    recorded about it. Without a speaker the video joins nobody's profile."""
    speaker: str = ""
    new_name: str = Field("", max_length=120)
    role: str = Field("", max_length=200)
    setting: str = ""
    permission: str = ""
    date: str = ""
    source: str = Field("", max_length=300)
    keep: bool = True
    language: str = "en"

    def named(self) -> bool:
        return bool(self.speaker or self.new_name.strip())


def _check_about(about: VideoAbout) -> None:
    if not about.named():
        return
    if about.speaker and not any(s["id"] == about.speaker for s in stk.STAKEHOLDERS):
        raise HTTPException(status_code=404, detail="video-no-person")
    if not about.setting or not about.permission:
        raise HTTPException(status_code=422, detail="code-details")
    _coding(movement_store.clean_recording, about.model_dump(include={"setting", "permission", "date", "source"}))


def _speaker_of(about: VideoAbout) -> str:
    """The stakeholder's ID; a new name is added to the panel, unless they are on it already."""
    if about.speaker:
        return about.speaker
    name = " ".join(about.new_name.split())
    same = lambda s: name.casefold() in {str(stk.localized(s, lang)["name"]).casefold() for lang in ("en", "ar")}
    if found := next((s for s in stk.STAKEHOLDERS if same(s)), None):
        return found["id"]
    if removed := next((s for s in stk.REMOVED_BUILTINS if same(s)), None):
        stk.restore_stakeholder(removed["id"])
        return removed["id"]
    stk.add_stakeholder({"name": name, "role": about.role}, language=about.language)
    return next(s["id"] for s in reversed(stk.STAKEHOLDERS) if s["name"] == name)


def _add_to_profile(video_id: str, about: VideoAbout, title: str, result: dict,
                    clip: _Path | None = None, raw: _Path | None = None) -> str:
    speaker = _speaker_of(about)
    details = about.model_dump(include={"setting", "permission", "date", "source"})
    movement_store.save_recording(video_id, {**movement_store.record(video_id).get("recording", {}),
                                             **{k: v for k, v in details.items() if v}})
    videos.save(video_id, speaker, title, result, clip, raw)
    return speaker


def _measure_video(job: dict, path: _Path, video_id: str, about: VideoAbout, title: str) -> dict:
    raw = _VIDEO_DIR / f"{job['id']}.npz"
    try:
        known = videos.get(video_id)
        if known and known.get("algorithm") == movement.ALGORITHM_VERSION and videos.landmarks(video_id).exists():
            result = known["result"]  # the same file, measured before by the same rules
        else:
            result = {**nonverbal.analyze(str(path), lambda p: job.__setitem__("progress", p),
                                          lambda: job["status"] != "running", raw_to=raw), "video_id": video_id}
        if job["status"] != "running":
            raise llm.Stopped("The video analysis was stopped.")
        if about.named():
            speaker = _add_to_profile(video_id, about, title, result, path if about.keep else None, raw)
            return {**result, "speaker": speaker}
        return {**result, "speaker": known["speaker"] if known else None}
    except nonverbal.VideoError as exc:
        raise HTTPException(status_code=422, detail=exc.code) from exc
    finally:
        path.unlink(missing_ok=True)


def _not_someone_elses(video_id: str, about: VideoAbout) -> None:
    known = videos.get(video_id)
    if known and about.named() and known["speaker"] != about.speaker:
        name = next((s["name"] for s in stk.public_list(about.language) if s["id"] == known["speaker"]), "")
        if name.casefold() != " ".join(about.new_name.split()).casefold():
            raise HTTPException(status_code=409, detail="video-other-person")


@app.post("/video")
async def video_start(filename: str, request: Request, about: VideoAbout = Depends(),
                      user: str = Depends(auth.require_auth)) -> dict:
    """Measure the speaker's face and movements in an uploaded video (the file is the raw
    body), and add it to the named speaker's profile. Poll GET /jobs/{id}; then POST
    /video/{id}/text for Karnak's description."""
    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    if ext not in nonverbal.EXTENSIONS:
        raise HTTPException(status_code=422, detail="video-type")
    _check_about(about)
    size = request.headers.get("content-length", "")
    if size.isdigit() and int(size) > nonverbal.MAX_BYTES:
        raise HTTPException(status_code=413, detail="video-too-big")
    _VIDEO_DIR.mkdir(parents=True, exist_ok=True)
    _clear_old_videos()
    path = _VIDEO_DIR / f"{_uuid.uuid4().hex}.{ext}"
    try:
        total, digest = 0, _hashlib.sha256()
        with open(path, "wb") as out:
            async for chunk in request.stream():
                total += len(chunk)
                digest.update(chunk)
                if total > nonverbal.MAX_BYTES:
                    raise HTTPException(status_code=413, detail="video-too-big")
                await run_in_threadpool(out.write, chunk)
        video_id = digest.hexdigest()[:12]
        _not_someone_elses(video_id, about)
        return {"job": _start_job("video", _measure_video, path, video_id, about,
                                  videos.clean_title(filename), with_job=True)}
    except BaseException:  # refused, or the browser went away mid-upload
        path.unlink(missing_ok=True)
        raise


def _finished_video(some_id: str) -> dict:
    """The result of a finished job, or of a video on file (both IDs work)."""
    job = _JOBS.get(some_id)
    if job and job["kind"] == "video" and job["status"] == "done":
        return job["result"]
    if movement_store.VIDEO_ID.fullmatch(some_id) and (rec := videos.get(some_id)):
        return rec["result"]
    raise HTTPException(status_code=404, detail="video-gone")


@app.post("/video/{job_id}/profile")
def video_to_profile(job_id: str, about: VideoAbout, title: str = "", user: str = Depends(auth.require_auth)) -> dict:
    """Add a finished analysis to someone's profile afterwards. Its clip is already deleted."""
    if not about.named():
        raise HTTPException(status_code=422, detail="video-no-person")
    _check_about(about)
    result = _finished_video(job_id)
    _not_someone_elses(result["video_id"], about)
    clean = {k: v for k, v in result.items() if k != "speaker"}
    return {"speaker": _add_to_profile(result["video_id"], about, videos.clean_title(title), clean,
                                       raw=_VIDEO_DIR / f"{job_id}.npz")}


@app.get("/stakeholders/{sid}/videos")
def stakeholder_videos(sid: str, user: str = Depends(auth.require_auth)) -> dict:
    """This person's videos and their usual movement level in each kind of setting."""
    return videos.portfolio(sid)


@app.get("/videos/{video_id}")
def video_on_file(video_id: str, user: str = Depends(auth.require_auth)) -> dict:
    """A video on file: its whole result, and an address to watch the clip if it is here."""
    rec = _coding(videos.get, video_id)
    if not rec:
        raise HTTPException(status_code=404, detail="video-gone")
    key = videos.ticket(video_id)
    return {"title": rec["title"], "result": {**rec["result"], "speaker": rec["speaker"]},
            "clip": f"/videos/clip/{key}" if key else None}


@app.get("/videos/clip/{key}")
def video_clip(key: str):
    """The clip itself. No login header (a <video> can't send one): the address is the key,
    handed out only to signed-in users and valid for a few hours."""
    from fastapi.responses import FileResponse
    path = videos.clip_for(key)
    if not path:
        raise HTTPException(status_code=404, detail="video-gone")
    kinds = {".webm": "video/webm", ".mov": "video/quicktime", ".mkv": "video/x-matroska", ".avi": "video/x-msvideo"}
    return FileResponse(path, media_type=kinds.get(path.suffix, "video/mp4"), headers={"Cache-Control": "private, no-store"})


@app.delete("/videos/{video_id}")
def video_remove(video_id: str, user: str = Depends(auth.require_auth)) -> dict:
    return {"removed": _coding(videos.remove, video_id)}


class VideoTextRequest(BaseModel):
    language: str = "en"


def _video_text(result: dict, language: str) -> dict:
    try:
        return nonverbal.write_up(result, language)
    except llm.LLMNotConfigured as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    except httpx.ConnectError:
        raise HTTPException(status_code=503, detail=llm.not_running_reason())


@app.post("/video/{job_id}/text")
def video_text(job_id: str, req: VideoTextRequest, user: str = Depends(auth.require_auth)) -> dict:
    """Karnak describes the measurements of a finished video job, in the page's language."""
    return {"job": _start_job("video-text", _video_text, _finished_video(job_id), req.language)}


# --- Movement coding: raw landmarks, people's codes, speaker baselines ---------
def _raw_landmarks(job_id: str) -> dict:
    # The ID must be one of our jobs, or have a video ID's form, before it becomes a path.
    places = [_VIDEO_DIR / f"{job_id}.npz"] if _JOBS.get(job_id, {}).get("kind") == "video" else []
    if movement_store.VIDEO_ID.fullmatch(job_id):
        places.append(videos.landmarks(job_id))
        done = (_JOBS.get(job_id, {}).get("result") or {}).get("video_id")
        if done:
            places.append(videos.landmarks(done))
    for place in places:
        try:
            return movement.load_raw(place)
        except OSError:
            pass
    raise HTTPException(status_code=404, detail="video-gone")


@app.get("/video/{job_id}/landmarks.csv")
def video_landmarks(job_id: str, user: str = Depends(auth.require_auth)):
    """The raw body landmarks, a row per landmark per frame."""
    from fastapi.responses import StreamingResponse
    return StreamingResponse(movement.landmarks_csv(_raw_landmarks(job_id)), media_type="text/csv")


@app.get("/video/{job_id}/skeleton")
def video_skeleton(job_id: str, user: str = Depends(auth.require_auth)) -> dict:
    """Shoulder, arm and hand points per frame, to draw over the clip and check the tracking."""
    return movement.skeleton(_raw_landmarks(job_id))


class CodeRequest(BaseModel):
    coder: str
    event: dict
    code: dict


class AdviceRequest(BaseModel):
    events: list[dict] = Field(..., max_length=5000)


def _coding(fn, *args):
    """Run a movement_store call; a value outside the codebook is a 422 naming the field."""
    try:
        return fn(*args)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=f"code-{exc}") from exc


@app.get("/movement/{video_id}")
def movement_view(video_id: str, coder: str = "", user: str = Depends(auth.require_auth)) -> dict:
    """Recording details, this coder's codes, and agreement between coders."""
    return _coding(movement_store.view, video_id, coder)


@app.put("/movement/{video_id}/codes")
def movement_code(video_id: str, req: CodeRequest, user: str = Depends(auth.require_auth)) -> dict:
    _coding(movement_store.save_code, video_id, req.coder, req.event, req.code)
    return _coding(movement_store.view, video_id, req.coder)


@app.delete("/movement/{video_id}/codes/{event_id}")
def movement_uncode(video_id: str, event_id: str, coder: str, user: str = Depends(auth.require_auth)) -> dict:
    movement_store.delete_code(video_id, coder, event_id)
    return _coding(movement_store.view, video_id, coder)


@app.put("/movement/{video_id}/recording")
def movement_recording(video_id: str, details: dict, user: str = Depends(auth.require_auth)) -> dict:
    return _coding(movement_store.save_recording, video_id, details)


@app.get("/movement/{video_id}/compare")
def movement_compare(video_id: str, user: str = Depends(auth.require_auth)) -> dict:
    """Against the same speaker's other videos on file."""
    return _coding(videos.compare, video_id)


@app.post("/movement/advice")
def movement_advice(req: AdviceRequest, user: str = Depends(auth.require_auth)) -> dict:
    """What people's earlier checks of similar movements suggest about these."""
    return movement.learn(movement_store.examples(), req.events)


@app.post("/analyze/llm")
def analyze_llm(req: AnalyzeRequest, user: str = Depends(auth.require_auth)) -> dict:
    """Semantic LTA scoring by the local AI (reads meaning, not keywords)."""
    try:
        return llm.score_llm(req.text, language=req.language)
    except llm.LLMNotConfigured as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    except httpx.ConnectError:
        raise HTTPException(status_code=503, detail=llm.not_running_reason())
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=502, detail=f"LLM provider error: {exc}")
    except (json.JSONDecodeError, KeyError) as exc:
        raise HTTPException(status_code=502, detail=f"LLM returned malformed output: {exc}")
