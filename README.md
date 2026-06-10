# InterviewOS — Generic Voice-Agent Execution Service

InterviewOS runs a live, voice-based AI conversation with a candidate over
LiveKit and hands the result — an audio recording, a full transcript, and
proctoring data — back to whatever system asked for it. It is **stateless and
generic**: the caller supplies the agent's persona and instructions via a
`system_prompt`, and InterviewOS executes that conversation verbatim. It does
not score interviews, generate PDF reports, or enforce link expiry — those
concerns belong to the calling system.

```
Caller (HR platform / middle layer)
  → POST /api/session/start (system_prompt, callback_url, ...)
  → candidate opens interview link
  → live voice conversation (LiveKit + OpenAI STT/LLM/TTS)
  → POST {callback_url}  (recording + transcript + proctoring)
  → POST /api/session/{id}/acknowledge
```

For the full design, state machine, and sequence diagrams, see
**[`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md)**.

---

## Tech Stack

| Tool | Role |
|---|---|
| FastAPI | HTTP API, WebSocket, frontend hosting |
| LiveKit Cloud + `livekit-agents` | WebRTC room, real-time audio, agent worker framework |
| OpenAI (`gpt-4o`, `whisper-1`, `tts-1`) | LLM, STT, and TTS for the voice agent |
| Cloudflare R2 (S3-compatible) | Optional temporary storage for OGG recordings (LiveKit Egress) |
| httpx | Outbound callback delivery, OGG download |
| face-api.js | In-browser face/proctoring detection (no server calls) |
| Docker / docker-compose | Containerized deployment |

---

## Project Structure

```
interviewOS/
├── docker-compose.yml
├── Dockerfile
├── requirements.txt
├── .env                          ← API keys — never commit this
├── docs/
│   ├── ARCHITECTURE.md           ← system design, state machine, sequence diagrams
│   ├── API.md                    ← HTTP/WebSocket endpoint reference
│   ├── MESSAGE_SPEC.md           ← LiveKit data-channel + WebSocket message catalogue
│   └── CALLBACK_PROTOCOL.md      ← HR/middle-layer integration contract
├── tools/
│   ├── mock_callback_receiver.py ← local stand-in for the HR callback endpoint
│   └── test_session_payload.json ← example /api/session/start payload
└── app/
    ├── main.py                   ← FastAPI entry point
    ├── config.py                 ← loads .env, derives EGRESS_ENABLED
    ├── session_store.py          ← shared session state (in-memory + JSON file)
    ├── agent.py                  ← LiveKit Agent worker (run separately, `python -m app.agent dev`)
    ├── frontend/
    │   ├── index.html            ← candidate interview room UI (all screens)
    │   ├── room.js                ← LiveKit connection, data-channel/WS handling
    │   ├── proctoring.js          ← tab-switch + face detection + frame capture
    │   ├── face-api.min.js        ← face detection library (runs in browser)
    │   └── models/                ← TinyFaceDetector weights (served locally)
    ├── routers/
    │   ├── session.py            ← /api/session/*, /api/report/*, /api/health
    │   ├── websocket.py          ← /ws/{session_id} — proctoring + UI control channel
    │   └── webhook.py            ← /webhook/livekit — EgressEnded handling
    ├── services/
    │   ├── livekit_service.py    ← room creation, tokens, egress primitives
    │   ├── recording_service.py  ← egress lifecycle, callback delivery, cleanup
    │   ├── r2_service.py         ← R2 recording deletion
    │   ├── stt_service.py        ← smallest.ai STT (used by /api/health/services)
    │   └── tts_service.py        ← smallest.ai TTS (used by /api/health/services)
    ├── workers/
    │   └── post_session.py       ← finalizes a session and pushes the callback
    └── models/
        └── schemas.py            ← Pydantic request/response models
```

> `app/services/scoring_service.py`, `pdf_service.py`,
> `assemblyai_service.py`, and `ffmpeg_service.py` are leftover from an
> earlier scoring-pipeline design and are no longer used — see
> `docs/ARCHITECTURE.md` § Legacy / unused code.

---

## Quickstart

### 1. Configure environment

Create a `.env` file in the project root with the following variables (read
by `app/config.py`):

```env
# Required
LIVEKIT_URL=wss://your-project.livekit.cloud
LIVEKIT_API_KEY=your_key
LIVEKIT_API_SECRET=your_secret
SMALLEST_AI_API_KEY=your_key
OPENAI_API_KEY=your_key

# Optional — defaults to "dev-secret-change-me" if unset
VIDEO_APP_SECRET=a-strong-random-secret

# Optional — recording via LiveKit Egress + Cloudflare R2.
# EGRESS_ENABLED is derived as:
#   bool(R2_ACCESS_KEY_ID and R2_SECRET_ACCESS_KEY and R2_ENDPOINT)
# Leave these unset for local dev — sessions still work, just without
# an audio recording in the callback.
R2_ACCOUNT_ID=
R2_ACCESS_KEY_ID=
R2_SECRET_ACCESS_KEY=
R2_BUCKET_NAME=interviewos-recordings
R2_ENDPOINT=

# Optional — unused by current code, kept for backward compatibility
ASSEMBLYAI_API_KEY=

# Optional — override the shared session-state file location
# (defaults to /tmp/interviewos/sessions.json, or C:/tmp/interviewos/sessions.json on Windows)
SESSION_STORE_PATH=
```

`VIDEO_APP_SECRET` is the shared header secret between InterviewOS and the
calling system (`X-Video-App-Secret`). Generate one with:

```bash
python3 -c "import secrets; print(secrets.token_urlsafe(32))"
```

### 2. Install dependencies

```bash
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt
```

### 3. Run — two processes

InterviewOS runs as **two separate processes** that communicate via the
shared session-state file (see `docs/ARCHITECTURE.md`):

```bash
# Process 1 — FastAPI app (HTTP API, WebSocket, frontend)
uvicorn app.main:app --reload --port 8000

# Process 2 — LiveKit Agent worker (voice pipeline)
python -m app.agent dev
```

Or run everything via Docker:

```bash
docker compose up --build
```

> The provided `docker-compose.yml` runs the FastAPI app only — for a full
> deployment you'll also need a process running `python -m app.agent dev`
> (e.g. a second container/service sharing the same `.env` and
> `/tmp/interviewos` volume).

### 4. End-to-end example

Start a session (reuses `tools/test_session_payload.json`, which includes a
`callback_url` pointing at the bundled mock receiver):

```bash
# Optional — run a local stand-in for the HR callback endpoint
python tools/mock_callback_receiver.py   # listens on :8001

# Create a session
SECRET=$(grep ^VIDEO_APP_SECRET= .env | cut -d= -f2)
curl -X POST http://localhost:8000/api/session/start \
  -H "Content-Type: application/json" \
  -H "X-Video-App-Secret: $SECRET" \
  --data-binary @tools/test_session_payload.json
```

This returns `{"session_id": "...", "dev_otp": ""}`. Open the candidate
interview link in a browser:

```
http://localhost:8000/?slot_id=<session_id>
```

Walk through the system check and consent screens to join the LiveKit room.
The agent worker (`python -m app.agent dev`) will join, greet the candidate
by `agent_name`, and start asking questions per `system_prompt`. When the
agent detects a goodbye phrase (after `min_questions` candidate turns), the
interview ends automatically and the transcript + proctoring summary (and
recording, if `EGRESS_ENABLED`) are POSTed to `callback_url`.

---

## Documentation

- **[`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md)** — system design,
  component diagram, session state machine, end-to-end sequence diagram, file
  lifecycle, and the generic prompt-based agent model.
- **[`docs/API.md`](docs/API.md)** — full HTTP endpoint reference with curl
  examples.
- **[`docs/MESSAGE_SPEC.md`](docs/MESSAGE_SPEC.md)** — LiveKit data-channel
  and `/ws/{session_id}` WebSocket message catalogue.
- **[`docs/CALLBACK_PROTOCOL.md`](docs/CALLBACK_PROTOCOL.md)** — the
  integration contract for HR/middle-layer systems: request shape, callback
  payload schema (with a real worked example), and the acknowledge flow.

---

## Proctoring

| Event | Behaviour |
|---|---|
| Tab switch | Warning issued; 3rd violation → session terminated |
| No face detected (consecutive checks) | Warning issued; 3rd violation → terminated |
| Multiple faces detected | Immediate warning; 3rd violation → terminated |
| Any violation | Evidence frame (JPEG) captured and included as `identity_frames` in the callback |

---

## Notes

- **No database** — session state lives in memory (FastAPI process) and in a
  shared JSON file (`session_store.py`) used to hand off to the agent worker
  process. There is currently no automatic pruning of old session records.
- **Stateless by design** — once a session reaches `ACKNOWLEDGED`, all local
  recording/frame files and the R2 copy of the recording are deleted.
- The `VIDEO_APP_SECRET` header must match on both sides — share it securely
  with the calling system.
- Timestamps are ISO-8601 UTC.
