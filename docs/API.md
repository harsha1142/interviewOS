# API Reference

All endpoints are served by the FastAPI app (`app/main.py`) on
`http://localhost:8000` by default.

Endpoints marked **Auth required** must include:

```
X-Video-App-Secret: <VIDEO_APP_SECRET>
```

(checked by `require_secret()` in `app/routers/session.py` against
`VIDEO_APP_SECRET` from `app/config.py`).

---

## `GET /api/health`

Plain health check, no auth.

```bash
curl http://localhost:8000/api/health
```

```json
{ "status": "healthy" }
```

---

## `GET /api/health/services` — Auth required

Live connectivity check for the smallest.ai TTS/STT services
(`app/services/tts_service.py`, `app/services/stt_service.py`). Useful for
distinguishing API-key/network failures from code bugs.

```bash
curl http://localhost:8000/api/health/services \
  -H "X-Video-App-Secret: $SECRET"
```

```json
{ "tts": "ok (12345 bytes)", "stt": "ok" }
```

---

## `POST /api/session/start` — Auth required

Creates a new session and a LiveKit room. This is the entry point used by the
HR / middle-layer system.

**Request body** (`SessionStartRequest`, see `app/models/schemas.py`):

| Field | Type | Default | Description |
|---|---|---|---|
| `candidate_name` | `str` | *(required)* | Displayed to the candidate and used in the greeting/transcript. |
| `resume_text` | `str` | `""` | Candidate's CV text. Only used by the legacy fallback prompt (`_build_system_prompt`). |
| `jd_text` | `str` | `""` | Job description text. Only used by the legacy fallback prompt. |
| `job_role_id` | `str` | `""` | Opaque ID, passed through, not used internally. |
| `job_role_name` | `str` | `""` | Displayed as the job title on the frontend and in the greeting's "Welcome to the {job_title} interview" line. |
| `written_test` | `str` | `""` | Only used by the legacy fallback prompt. |
| `screening_scores` | `ScreeningScores \| null` | `null` | Pass-through only (`overall_score`, `skill_score`, `experience_score`, `screening_summary`); not used by the agent. |
| `slot_time` | `str \| null` | `null` | Pass-through only. |
| `expiry_time` | `str \| null` | `null` | Pass-through only — **no longer enforced**. |
| `callback_url` | `str \| null` | `null` | Where the completion payload (transcript + recording) is POSTed when the session ends. If omitted, no callback is sent. |
| `session_token` | `str \| null` | `null` | Sent back as `Authorization: Bearer {session_token}` on the callback request. |
| `system_prompt` | `str \| null` | `null` (falls back to `_build_system_prompt()`) | Full LLM instructions — see `docs/ARCHITECTURE.md` § Generic agent. |
| `agent_voice` | `str \| null` | `"alloy"` | OpenAI TTS voice name. |
| `agent_name` | `str \| null` | `"Alex"` | Display name shown to the candidate. |
| `goodbye_phrases` | `list[str] \| null` | `null` (falls back to built-in defaults) | Substrings used to detect the agent's farewell. |
| `min_questions` | `int \| null` | `6` | Minimum `questions_asked` before the interview can auto-end. |

**Response** (`SessionStartResponse`):

```json
{ "session_id": "string", "dev_otp": "" }
```

**Example:**

```bash
curl -X POST http://localhost:8000/api/session/start \
  -H "Content-Type: application/json" \
  -H "X-Video-App-Secret: $SECRET" \
  --data-binary @tools/test_session_payload.json
```

where `tools/test_session_payload.json` looks like:

```json
{
  "candidate_name": "Test Candidate",
  "job_role_name": "Backend Engineer",
  "system_prompt": "You are a friendly professional AI interviewer named Riya conducting a short technical screening for a Backend Engineer role.\n\nINTERVIEW RULES:\n- Ask exactly 2 short questions, one at a time: one about Python, one about REST APIs.\n- Keep your responses concise, you are speaking out loud, not writing.\n- Do not repeat a question already asked.\n\nSTRUGGLE DETECTION:\nIf the candidate says they do not know the answer, gives a very short answer, or seems confused:\n  1. First, briefly rephrase the question in simpler terms.\n  2. If they still do not know, say \"No worries, lets move on\" and proceed to the next question.\n  NEVER answer your own question for the candidate. NEVER explain the answer yourself.\n\nENDING THE INTERVIEW:\nAfter the candidate has answered or skipped both questions, thank them warmly and say exactly: \"That brings us to the end of our interview today. Thank you so much, it was great speaking with you.\" Then stop.",
  "agent_voice": "alloy",
  "agent_name": "Riya",
  "min_questions": 2,
  "callback_url": "http://localhost:8001/callback",
  "session_token": "test-token-123"
}
```

> Note: pass JSON via `--data-binary @file.json` rather than an inline `-d`
> string with embedded `\n` — curl mangles literal newlines inside an inline
> `-d` argument and FastAPI returns `{"detail":"There was an error parsing the
> body"}`.

---

## `GET /api/session/info?slot_id=`

No auth — called by the candidate's browser on page load
(`app/frontend/room.js`).

```bash
curl "http://localhost:8000/api/session/info?slot_id=$SESSION_ID"
```

```json
{
  "candidate_name": "Test Candidate",
  "job_role_name": "Backend Engineer",
  "agent_name": "Riya",
  "state": "CREATED"
}
```

Returns `403 {"detail": "This interview has already been completed"}` if
`state == "COMPLETED"`. Returns `404 {"detail": "Invalid session link"}` if
the `slot_id` doesn't match any session.

---

## `GET /api/session/join?slot_id=`

No auth — called when the candidate clicks "I agree" / begins the interview.
Generates a LiveKit access token and transitions `CREATED -> WAITING`.

```bash
curl "http://localhost:8000/api/session/join?slot_id=$SESSION_ID"
```

```json
{
  "livekit_url": "wss://your-project.livekit.cloud",
  "token": "<jwt>",
  "session_id": "..."
}
```

Returns `403` if `state` is `COMPLETED` (`"Interview already completed"`) or
`TERMINATED` (`"Session was terminated"`).

---

## `GET /api/report/{session_id}` — Auth required

Lightweight polling/debugging endpoint. The full result (including the OGG
recording) is **pushed** to `callback_url` when the session completes — see
`docs/CALLBACK_PROTOCOL.md`. This endpoint is not required for normal
integration.

```bash
curl "http://localhost:8000/api/report/$SESSION_ID" \
  -H "X-Video-App-Secret: $SECRET"
```

While the session is still running:

```json
{ "status": "not_ready", "state": "IN_PROGRESS" }
```

Once `state` is one of `COMPLETED`, `TERMINATED`, `FAILED`, `ACKNOWLEDGED`:

```json
{
  "session_id": "...",
  "state": "COMPLETED",
  "candidate_name": "Test Candidate",
  "job_title": "Backend Engineer",
  "conversation_history": [ { "speaker": "ai", "text": "...", "timestamp": "...", "question_number": 0 }, "..." ],
  "proctoring": {
    "tab_switches": 0,
    "face_violations": 0,
    "warnings_issued": 0,
    "violation_log": []
  },
  "identity_frames": [],
  "recording_available": false
}
```

(Same shape as the callback's `metadata` field, minus the `recording` file —
see `docs/CALLBACK_PROTOCOL.md`.)

---

## `POST /api/session/{session_id}/acknowledge` — Auth required

Called by the HR / middle-layer module **after** it has durably stored the
callback payload (transcript + recording). Tells InterviewOS it can delete its
local copies.

**Preconditions:** `state` must be `COMPLETED`, `TERMINATED`, or `FAILED` —
otherwise returns `409`:

```json
{ "detail": "Session is in state 'IN_PROGRESS', not ready to acknowledge" }
```

**Effects** (`recording_service.cleanup_recording`):
- Deletes `/tmp/interviewos/{session_id}/` (recording + identity frames).
- Deletes the R2 object `interviews/{session_id}.ogg` (if `EGRESS_ENABLED`).
- Sets `state = "ACKNOWLEDGED"`.

```bash
curl -X POST "http://localhost:8000/api/session/$SESSION_ID/acknowledge" \
  -H "X-Video-App-Secret: $SECRET"
```

```json
{ "session_id": "...", "state": "ACKNOWLEDGED" }
```

---

## `POST /webhook/livekit` — internal

Receives LiveKit server webhooks (signed; verified via
`livekit.api.WebhookReceiver` using `LIVEKIT_API_KEY` /
`LIVEKIT_API_SECRET`). Not called by the HR module directly — configured as
LiveKit Cloud's webhook URL.

On an `egress_ended` event, downloads the OGG recording from R2
(`recording_service.on_egress_complete`) and triggers
`workers/post_session.run_post_session()`. Only relevant when
`EGRESS_ENABLED = True`.

---

## `GET /` and static frontend

Serves `app/frontend/index.html` and associated static assets
(`room.js`, `proctoring.js`, `face-api.min.js`, face-detection model files).
The candidate opens `http://localhost:8000/?slot_id=<session_id>`.

---

## `WS /ws/{session_id}`

Bidirectional WebSocket used for proctoring signals and UI control messages —
**not** for audio (audio goes over LiveKit). See `docs/MESSAGE_SPEC.md` for
the full message catalogue (`tab_switch`, `face_violation`, `frame`,
`disconnect`, `warning`, `terminate`).
