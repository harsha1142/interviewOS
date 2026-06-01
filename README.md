# InterviewOS — AI Screening Module

Live AI interview component of a larger HR automation platform. Sits at the end of the candidate workflow:

```
HR Portal → JD/CV upload → AI written test → Email link → [THIS MODULE] → Results back to HR portal
```

---

## Tech Stack

| Tool | Role |
|---|---|
| FastAPI | Backend service |
| LiveKit Cloud | WebRTC room — audio/video streaming |
| smallest.ai | STT (speech → text) + TTS (text → speech) |
| GPT-4o | AI interviewer brain + scoring engine |
| FFmpeg | Post-session audio processing |
| Docker | Containerises everything |
| WebSockets | Real-time frontend ↔ backend communication |
| face-api.js | In-browser face detection (no server calls) |

---

## Project Structure

```
interviewos/
├── docker-compose.yml
├── .env                          ← API keys — NEVER commit this
├── Dockerfile
├── requirements.txt
└── app/
    ├── main.py                   ← FastAPI entry point
    ├── config.py                 ← loads .env variables
    ├── session_store.py          ← in-memory session dictionary
    ├── frontend/
    │   ├── index.html            ← candidate interview room UI (all screens)
    │   ├── room.js               ← LiveKit connection, audio capture, WS client
    │   ├── proctoring.js         ← tab switch + face detection + frame capture
    │   ├── face-api.min.js       ← face detection library (runs in browser)
    │   └── models/               ← TinyFaceDetector weights (served locally)
    ├── routers/
    │   ├── session.py            ← POST /api/session/start, GET /api/report/{id}
    │   ├── websocket.py          ← WebSocket endpoint — interview control channel
    │   └── webhook.py            ← LiveKit server events (stub)
    ├── services/
    │   ├── livekit_service.py    ← create rooms, generate tokens
    │   ├── stt_service.py        ← smallest.ai Atom STT
    │   ├── tts_service.py        ← smallest.ai Waves TTS
    │   ├── llm_service.py        ← GPT-4o interviewer + struggle detection
    │   ├── scoring_service.py    ← GPT-4o post-session scoring (10 parameters)
    │   └── ffmpeg_service.py     ← PCM → MP3 audio conversion
    ├── workers/
    │   └── post_session.py       ← runs after interview: score + frames + cleanup
    └── models/
        └── schemas.py            ← Pydantic data models
```

---

## Setup

### 1. Clone and configure

```bash
git clone https://github.com/harsha1142/interviewOS.git
cd interviewOS
cp .env.example .env   # then fill in your keys
```

### 2. Environment variables

Create `.env` with the following:

```env
LIVEKIT_URL=wss://your-project.livekit.cloud
LIVEKIT_API_KEY=your_key
LIVEKIT_API_SECRET=your_secret
SMALLEST_AI_API_KEY=your_key
OPENAI_API_KEY=your_key
VIDEO_APP_SECRET=a-strong-random-secret
```

> `VIDEO_APP_SECRET` is the shared header secret between this service and the HR portal. Generate one with:
> ```bash
> python3 -c "import secrets; print(secrets.token_urlsafe(32))"
> ```

### 3. Run

```bash
docker compose up --build
```

Service starts at `http://localhost:8000`.

---

## API Contract

All requests from the HR portal must include:
```
X-Video-App-Secret: <VIDEO_APP_SECRET>
```

### Endpoints

| Method | Path | Description |
|---|---|---|
| `POST` | `/api/session/start` | HR portal creates a session, receives `session_id` |
| `GET` | `/api/session/info?slot_id=` | Candidate fetches session metadata (name, role, expiry) |
| `GET` | `/api/session/join?slot_id=` | Candidate gets LiveKit token to enter the room |
| `GET` | `/api/report/{session_id}` | HR portal polls for completed results |
| `GET` | `/api/health` | Health check |
| `WS` | `/ws/{session_id}` | Real-time interview control channel |
| `GET` | `/` | Serves the candidate frontend |

### POST /api/session/start

```json
{
  "candidate_name": "Riya Sharma",
  "resume_text": "...",
  "jd_text": "...",
  "job_role_id": "123",
  "job_role_name": "Senior Backend Engineer",
  "written_test": "...",
  "screening_scores": {
    "overall_score": 72,
    "skill_score": 65,
    "experience_score": 80,
    "screening_summary": "..."
  },
  "slot_time": "2026-06-01T14:00:00",
  "expiry_time": "2026-06-01T16:00:00"
}
```

**Response:** `{ "session_id": "...", "dev_otp": "" }`

### GET /api/report/{session_id}

Returns `{ "status": "not_ready" }` while scoring is running, then the full report:

```json
{
  "session_id": "...",
  "status": "completed",
  "candidate_name": "Riya Sharma",
  "job_title": "Senior Backend Engineer",
  "interview_date": "2026-06-01",
  "duration_seconds": 847,
  "questions_completed": 7,
  "transcript": [...],
  "scores": {
    "fluency_score": 82,
    "confidence_score": 71,
    "confidence_label": "Medium",
    "stress_level": "Low",
    "engagement_level": "High",
    "confusion_flags": [],
    "answer_relevance": { "q1": 8, "q2": 7 },
    "answer_depth": "Moderate",
    "coherence_score": 77,
    "skepticism_flags": [],
    "struggle_log": [],
    "summary": "...",
    "overall_recommendation": "Proceed",
    "recommendation_reason": "..."
  },
  "proctoring": {
    "tab_switches": 0,
    "face_violations": 0,
    "warnings_issued": 0,
    "violation_log": []
  },
  "termination": { "terminated": false, "reason": null },
  "identity_frames": [{ "timestamp": "...", "reason": "periodic", "image_b64": "..." }],
  "recording_available": false
}
```

---

## Candidate Flow

1. **Landing** — name, job title, link expiry
2. **System check** — camera, mic, browser, internet
3. **Rules & consent** — recording notice, tab-switch policy
4. **Interview room** — live AI interviewer (Alex via GPT-4o + TTS), submit answer button, per-question timer
5. **End screen** — thank you message

---

## Proctoring

| Event | Behaviour |
|---|---|
| Tab switch | Warning issued; 3rd → session terminated |
| No face detected (2 consecutive checks) | Warning issued; 3rd → terminated |
| Multiple faces detected | Immediate warning; 3rd → terminated |
| All violations | Evidence frame captured and stored |

---

## Build Phases

| Phase | What was built |
|---|---|
| 1 | Docker + FastAPI scaffold + LiveKit room creation + frontend shell |
| 2 | smallest.ai STT, raw PCM audio capture, submit button flow |
| 3 | GPT-4o interviewer loop, struggle back-off, per-question timer |
| 3.5 | face-api.js proctoring — tab switch + face detection, warnings, termination |
| 4 | GPT-4o scoring engine (10 parameters), full Area 10 report schema |
| 5 | FFmpeg audio processing, JPEG frame capture pipeline, /tmp cleanup |

---

## Notes

- **No database for active sessions** — in-memory only; sessions persist until container restart.
- **Scores are interview-only** — CV/resume is never factored into the score (HR portal handles CV scoring separately).
- The `VIDEO_APP_SECRET` header must match on both sides. Share it securely with the HR portal team.
- Timestamps without timezone are treated as UTC internally.
- The dev endpoint `POST /api/dev/trigger-scoring/{session_id}` exists for testing Phase 4 scoring in isolation — remove it before production.
