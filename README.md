# PoliticalPredictor

At-a-distance political leadership profiling. Scores a leader's speech/interview on:

- **LTA** — Hermann's Leadership Trait Analysis (7 traits)
- **VICS** — Walker's operational-code indices
- **AI (Karnak-6B)** — a semantic scorer that reads *meaning*, not keywords

Two scorers run side by side: the dictionary scorer is fast, free, and
explainable; the AI scorer handles natural prose where meaning ≠ vocabulary.
The AI is Karnak-6B (Applied Innovation Center, Egypt; Apache 2.0) running on
the same computer, so no speech text is sent anywhere.

## Architecture

```
predictor/        Python scoring engine + FastAPI  (see predictor/README.md)
frontend/         Angular app that calls the API
```

## Run it

Three terminal windows, started in this order.

**1. The AI** (one-time: install llama.cpp, e.g. `brew install llama.cpp` on a
Mac or the zip from <https://github.com/ggml-org/llama.cpp/releases> on
Windows, and download the 3.7 GB model
<https://huggingface.co/mradermacher/Karnak-6B-v1.0-GGUF/resolve/main/Karnak-6B-v1.0.Q4_K_M.gguf>):
```bash
llama-server -m Karnak-6B-v1.0.Q4_K_M.gguf -c 16384 -np 1 --port 8080 --alias karnak-6b
```

On a computer with 12 GB of memory or less, add `-ctk q8_0 -ctv q8_0 -ub 128 -cram 0`: Karnak
then needs less memory. Without them it can be many times slower while Windows swaps to disk.
If `llama-server` closes at once on Windows with no message, the Visual C++ library is too old:
`winget install Microsoft.VCRedist.2015+.x64` (needs administrator approval).

**2. Backend** (Python 3.11–3.12):
```bash
python -m venv .venv
source .venv/bin/activate              # Windows: .\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
python -m uvicorn predictor.api:app --port 8000   # http://127.0.0.1:8000  (docs at /docs)
```
It finds Karnak at `http://127.0.0.1:8080` by itself; no key or settings needed.

**3. Frontend** (Node 20.19+):
```bash
cd frontend
npm install
npx ng serve --port 4200               # http://localhost:4200
```

`-np 1` makes Karnak answer one request at a time; the trait scores, the
stakeholder reactions and the context check queue up instead of sharing memory.

Open http://localhost:4200, log in (`admin` / `predict2026` by default), paste
a speech (or pick a sample), and analyze. On an ordinary computer the AI part
takes several minutes; the dictionary results come back at once.

## Analyze video

The "Analyze video" page follows a speaker's face, head, hands and posture through a clip
(MP4, MOV, WebM, MKV or AVI, up to 500 MB and 60 minutes). MediaPipe does the tracking on
the same computer, and the uploaded copy is deleted once measured, unless it is kept for a profile. The
page shows the clip beside a timeline of each measure and the moments that stand out;
Karnak then describes the measurements in words, without having seen the video.

- It reports visible behaviour, never feelings, honesty or intentions.
- On the timeline, "usual" means the speaker's own usual level *in that clip*. There is no
  link yet to the words being said.
- It does not recognize people: a close-up of someone else is counted as the speaker.
- Thresholds were set on two public speech clips; they are not validated measures.
- An ordinary laptop needs roughly as long as the video itself.

### Movement events

Following the project's *Multimodal Behavioural Analysis Framework* (its priorities 1 to 3),
Cortex proposes arm movements, nods and head shakes with their time, direction, height,
reach and path, and **people** check and code them. The computer never fills in Laban
Effort or Shape, a gesture category or a meaning. `docs/movement-codebook.md` is the coding
manual; it is a proposed research standard, not an official Laban one.

- **Coding:** each coder uses an ID (not a name) and works without seeing the others' codes.
  Agreement is Krippendorff's alpha. Codes are in `shared/movement_codes.json`, so git
  carries them to other coders.
- **In stakeholder profiles:** whoever uploads a video says who is speaking, and it joins that
  person's profile; someone new is added to the panel. Results go to `shared/videos/`, one
  file per video, and travel through git. Clips and raw landmarks stay in `videos/` on the
  computer that analyzed them (not committed), and only if kept.
- **Usual level:** each video is compared with at least three others of the same person in the
  same setting. This is recalculated whenever a video is added or an event is checked.
- **Learning:** people's checks are examples, as in the context check. From 20 checked events
  (5 or more of each answer) Cortex advises on similar movements, but only if hiding each
  example in turn shows the advice beats guessing. No model is trained, and advice never
  changes a figure.
- **Checking the tracking:** the tracked points can be drawn on the clip, and the raw
  landmarks and the events exported as CSV.
- **Not covered yet:** matching words, voice, audiences, and meetings of several people.

The code is `predictor/nonverbal.py` (face and tracking), `predictor/movement.py` (events,
codebook, agreement, learning), `predictor/movement_store.py` and `predictor/videos.py` (profiles); the models are in `predictor/video_models/`
(MediaPipe face and pose landmarkers, Apache 2.0), and the tests are in
`tests/test_nonverbal.py` `tests/test_movement.py` and `tests/test_videos.py`. From the command line:
`python -m predictor.nonverbal path/to/clip.mp4`.

## Context-check examples, shared through git

Decisions saved with "Save these decisions as examples for Karnak" go into a local
SQLite database (`predictor/cortex.db`, not committed; Postgres when `DATABASE_URL`
is set) and are mirrored to `shared/context_labels.jsonl`, which **is** committed.
Every computer reads that file into its database on start and before each context
check, so after `git pull` the other person's examples are used at once; a sentence
saved on both computers keeps the later decision. Commit and push the file to share
your examples. It holds sentences from the speeches you reviewed, so keep the
repository private.

The rest of the team's data is committed in `shared/` too, so a push carries it to
every computer (after `git pull`, restart the backend to load it):

| File | What it holds |
|---|---|
| `shared/custom_stakeholders.json` | Stakeholders added with "Add stakeholder" |
| `shared/hidden_stakeholders.json` | Built-in stakeholders removed from the panel |
| `shared/stakeholder_edits.json` | Changes made with "Edit profile" |
| `shared/stakeholder_speeches.json` | Speeches added to profiles, and statements saved from an analysis |

If `git pull` reports a conflict in one of them, open it and keep both sides' entries;
until then Cortex shows a message and does not change that file.

## Arabic input

Paste Arabic text — Modern Standard (فصحى) or Egyptian colloquial (عامية مصرية) — and
it is scored like English. The detected language/dialect is shown above your text.

- **Dictionary scorer:** Arabic LTA word lists in `predictor/lexicons/lta_ar/`, matched
  with clitic-aware rules (`predictor/arabic.py`: و/ف/ب/ل/ال، Egyptian هـ/حـ future,
  pronoun suffixes…). Bands are normed against Arabic samples, not English ones.
  VICS is English-only and is skipped for Arabic.
- **LLM scorer + stakeholders:** told the language and dialect, and scored on the
  same scale as English.
- **Samples:** `sample_speeches_ar/` has each labelled mock speech in Fusha (`_msa`)
  and Egyptian (`_egy`). Check ordering against their labels with
  `python -m predictor.score`.
- The Arabic word lists are a first draft — have an Arabic-speaking analyst review them.

## Status

- Engine, both scorers, and API: working and live-tested.
- LLM scorer matches the labelled mock profiles closely on natural prose where
  the dictionary scorer under-signals (see `predictor/README.md` for the analysis).
- The dictionary LTA bands are **relative** to a norming corpus (default: the
  bundled mock speeches).

## Notes for deployment
- CORS is open (`*`) for dev — restrict `allow_origins` to the Angular origin.
- The AI runs on the same machine; no API key is needed or stored.

## Handing the system to another organization
`deploy/` is a self-contained kit: app, API, Postgres and the Karnak AI model
(Ollama), started with one `docker compose` command. They run it on
their own machine; [deploy/INSTALL.md](deploy/INSTALL.md) is the guide to give
them. Commit, then `bash deploy/make-bundle.sh` (add `--with-images` for an
offline server) writes the bundle to `deploy/dist/`.

The AI server is configurable (`LLM_BASE_URL`, `LLM_API_KEY`, `LLM_MODEL`,
`LLM_TIMEOUT`; local Karnak is the default), for example to point at a larger
in-house model.
