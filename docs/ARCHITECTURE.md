# Architecture

InterviewOS is a **generic, stateless voice-agent execution service**. A caller
(an HR platform, a recruiting tool, or any other "middle-layer" system) hands
it a `system_prompt`, a candidate name, and a `callback_url`. InterviewOS runs
a live voice conversation with the candidate over LiveKit, records it, and
pushes the transcript + recording back to the caller. It does not score
interviews, generate reports, or store anything long-term.

## Overview

InterviewOS is two cooperating Python processes that share state through a
JSON file on disk:

1. **FastAPI app** (`app/main.py`, run via `uvicorn`) — serves the candidate
   frontend, the HTTP API (`app/routers/session.py`), the proctoring/UI
   WebSocket (`app/routers/websocket.py`), and the LiveKit webhook
   (`app/routers/webhook.py`).
2. **LiveKit Agent worker** (`app/agent.py`, run via `python -m app.agent
   dev`) — a separate process managed by the `livekit-agents` framework. It
   joins the LiveKit room as a participant, runs the STT → LLM → TTS voice
   pipeline, and drives the interview conversation.

These two processes never call each other directly. Instead:

- The FastAPI process writes new sessions to `app/session_store.py`'s
  `sessions` dict (in-memory) **and** to a shared JSON file
  (`/tmp/interviewos/sessions.json` on Linux/macOS, `C:/tmp/interviewos/sessions.json`
  on Windows — overridable via `SESSION_STORE_PATH`).
- The Agent worker process has no access to the FastAPI in-memory dict, so it
  polls/reads that same JSON file (`load_all()`) to find the session that
  matches the LiveKit room it was assigned to, and calls `persist()` to write
  back updates (transcript entries, state changes).

LiveKit Cloud is the real-time transport: the candidate's browser and the
Agent worker both join the same LiveKit room as participants. Audio flows
browser ⇄ LiveKit ⇄ Agent directly — the FastAPI process is not in that path.

Cloudflare R2 (S3-compatible storage) is used only as a temporary relay for
the OGG recording produced by LiveKit Egress, when egress is enabled.

### System / component diagram

```mermaid
flowchart TB
    HR["HR / Middle-layer system<br/>(callback_url)"]

    subgraph Browser["Candidate Browser"]
        FE["Frontend<br/>(index.html, room.js, proctoring.js)"]
    end

    subgraph FastAPIProc["FastAPI process (app/main.py)"]
        SessionRouter["routers/session.py<br/>/api/session/*"]
        WSRouter["routers/websocket.py<br/>/ws/{session_id}"]
        WebhookRouter["routers/webhook.py<br/>/webhook/livekit"]
        RecordingSvc["services/recording_service.py"]
        PostSession["workers/post_session.py"]
    end

    subgraph AgentProc["Agent worker process (app/agent.py)"]
        Agent["LiveKit Agent<br/>STT -> LLM -> TTS"]
    end

    Store[("session_store.py<br/>shared JSON file<br/>/tmp/interviewos/sessions.json")]

    LiveKit["LiveKit Cloud<br/>(room, data channel, egress)"]
    R2[("Cloudflare R2<br/>interviews/{session_id}.ogg")]

    HR -- "1. POST /api/session/start" --> SessionRouter
    SessionRouter -- "writes session" --> Store
    SessionRouter -- "create_room / token" --> LiveKit

    FE -- "GET /api/session/info, /api/session/join" --> SessionRouter
    FE -- "connect (audio/video)" --> LiveKit
    FE <-- "data channel msgs<br/>(question, transcript, interview_end)" --> LiveKit
    FE <-- "/ws/{session_id}<br/>(tab_switch, face_violation, frame, warning, terminate)" --> WSRouter

    AgentProc -- "load_all() / persist()" --> Store
    Agent -- "join room, audio" --> LiveKit
    Agent -- "start/stop egress" --> LiveKit

    LiveKit -- "EgressEnded webhook" --> WebhookRouter
    LiveKit -- "uploads OGG" --> R2
    WebhookRouter -- "download OGG" --> R2
    WebhookRouter --> RecordingSvc
    RecordingSvc --> PostSession
    PostSession -- "POST callback_url<br/>(metadata + recording)" --> HR
    SessionRouter -- "POST /acknowledge<br/>cleanup" --> RecordingSvc
    RecordingSvc -- "delete object" --> R2
```

## Session state machine

Each session moves through a single `state` field stored in
`session_store.py`. There is no automatic expiry — sessions only move forward
based on real events (the candidate joining, the agent finishing, proctoring
violations, and the HR callback being acknowledged).

```mermaid
stateDiagram-v2
    [*] --> CREATED

    CREATED --> WAITING: candidate calls\nGET /api/session/join\n(routers/session.py)
    WAITING --> IN_PROGRESS: agent joins room,\ncandidate participant detected\n(app/agent.py entrypoint)

    IN_PROGRESS --> COMPLETING: agent detects goodbye phrase\n+ min_questions reached\n_finish_interview() (app/agent.py)

    COMPLETING --> COMPLETED: post_session.run_post_session()\nmarks complete after\nframes/recording are gathered

    IN_PROGRESS --> TERMINATED: 3rd proctoring violation\n_apply_warning() (routers/websocket.py)
    WAITING --> TERMINATED: 3rd proctoring violation\n(rare, pre-agent-join)

    COMPLETED --> ACKNOWLEDGED: HR calls\nPOST /api/session/{id}/acknowledge\n(routers/session.py)
    TERMINATED --> ACKNOWLEDGED: HR calls\nPOST /api/session/{id}/acknowledge
    FAILED --> ACKNOWLEDGED: HR calls\nPOST /api/session/{id}/acknowledge

    ACKNOWLEDGED --> [*]

    note right of FAILED
        Reserved for future use —
        not currently set by any
        code path, but accepted
        by /acknowledge.
    end note
```

| State | Set by | Meaning |
|---|---|---|
| `CREATED` | `routers/session.py: start_session()` | Session record exists; candidate has not opened the link yet. |
| `WAITING` | `routers/session.py: join_session()` | Candidate fetched a LiveKit token; waiting for the agent + room to be ready. |
| `IN_PROGRESS` | `app/agent.py: entrypoint()` (after `wait_for_participant()`) | Agent has joined and the candidate participant is present; interview is live. |
| `COMPLETING` | `app/agent.py: _finish_interview()` | Agent detected a goodbye phrase and `min_questions` was reached; egress is being stopped. |
| `COMPLETED` | `workers/post_session.py: run_post_session()` | Frames + recording gathered, callback about to be (or already) sent. |
| `TERMINATED` | `routers/websocket.py: _apply_warning()` | 3rd proctoring violation (tab switch / face violation) — interview ended early. |
| `FAILED` | *(reserved, unused)* | Accepted by `/report` and `/acknowledge` for forward compatibility. |
| `ACKNOWLEDGED` | `routers/session.py: acknowledge_session()` | HR confirmed receipt of the callback; local files and R2 copy deleted. |

## End-to-end sequence

```mermaid
sequenceDiagram
    participant HR as HR / Middle-layer
    participant API as FastAPI (session.py)
    participant LK as LiveKit Cloud
    participant Browser as Candidate Browser
    participant Agent as Agent worker

    HR->>API: POST /api/session/start (system_prompt, agent_voice,<br/>agent_name, goodbye_phrases, min_questions,<br/>callback_url, session_token)
    API->>LK: create_room()
    API-->>HR: { session_id }

    Browser->>API: GET /api/session/info?slot_id=
    API-->>Browser: candidate_name, job_role_name, agent_name, state

    Browser->>API: GET /api/session/join?slot_id=
    API->>API: state CREATED -> WAITING
    API-->>Browser: { livekit_url, token, session_id }

    Browser->>LK: connect (audio/video) + open /ws/{session_id}

    Agent->>LK: connect to room (load_all() found matching session)
    opt EGRESS_ENABLED
        Agent->>LK: start_room_composite_egress() -> egress_id
    end
    Agent->>Agent: wait_for_participant()
    Agent->>Agent: state -> IN_PROGRESS, started_at = now

    loop Q&A turns
        Agent->>Browser: say(greeting / question) via TTS audio
        Agent->>Browser: data channel "question" {text, agent_name}
        Browser->>Agent: candidate audio
        Agent->>Agent: user_input_transcribed -> append conversation_history
        Agent->>Browser: data channel "transcript" {speaker: candidate, text}
    end

    Agent->>Agent: conversation_item_added (assistant) matches\ngoodbye_phrases AND questions_asked >= min_questions
    Agent->>Agent: _finish_interview(): state -> COMPLETING
    opt EGRESS_ENABLED
        Agent->>LK: stop_egress(egress_id)
    end
    Agent->>Browser: data channel "interview_end"

    alt EGRESS_ENABLED
        LK->>API: POST /webhook/livekit (EgressEnded)
        API->>API: recording_service.on_egress_complete()\ndownload OGG to /tmp/interviewos/{id}/audio.ogg
        API->>API: post_session.run_post_session(session_id)
    else egress disabled (local dev)
        Agent->>API: post_session.run_post_session(session_id)\n(direct call, same file-backed session_store)
    end

    API->>API: state -> COMPLETED
    API->>HR: POST callback_url (multipart:<br/>metadata JSON + recording file)<br/>Authorization: Bearer {session_token}

    HR->>API: POST /api/session/{id}/acknowledge
    API->>API: recording_service.cleanup_recording()\n(delete /tmp + R2 object)
    API->>API: state -> ACKNOWLEDGED
    API-->>HR: { session_id, state: ACKNOWLEDGED }
```

## File lifecycle (recording)

```mermaid
flowchart LR
    A["Agent starts egress<br/>(app/agent.py, EGRESS_ENABLED)"] --> B["LiveKit Egress records<br/>room-composite audio"]
    B --> C["Egress uploads OGG to R2<br/>interviews/{session_id}.ogg"]
    C --> D["LiveKit sends EgressEnded webhook<br/>routers/webhook.py"]
    D --> E["recording_service.on_egress_complete()<br/>downloads to<br/>/tmp/interviewos/{session_id}/audio.ogg"]
    E --> F["post_session.run_post_session()<br/>session.ogg_path set,<br/>recording_available = true"]
    F --> G["recording_service.send_recording_to_hr()<br/>multipart POST to callback_url<br/>(metadata + recording file)"]
    G --> H["HR POST /acknowledge"]
    H --> I["recording_service.cleanup_recording()<br/>delete /tmp/interviewos/{session_id}/<br/>+ delete R2 object"]
```

Identity proctoring frames follow a similar but simpler path: the browser
posts base64 JPEGs over the `/ws/{session_id}` WebSocket
(`routers/websocket.py: _handle_frame`), which are written to
`/tmp/interviewos/{session_id}/frames/`. `post_session._load_frames()` reads
them back, base64-encodes them into `frames_b64`, and they're included in the
callback payload as `identity_frames`. They're deleted by the same
`cleanup_recording()` call (it removes the whole `/tmp/interviewos/{session_id}/`
directory).

## The generic, prompt-based agent

`app/agent.py` no longer hardcodes an interview persona. At session-start
time, the caller can supply (all in `SessionStartRequest`, see `docs/API.md`):

| Field | Default | Purpose |
|---|---|---|
| `system_prompt` | *(none — falls back to `_build_system_prompt()`)* | The full instructions given to the LLM (`Agent(instructions=system_prompt)`). InterviewOS executes this verbatim — it has no opinion on interview structure, question count, tone, etc. |
| `agent_voice` | `"alloy"` | Passed to `openai.TTS(voice=agent_voice)`. |
| `agent_name` | `"Alex"` | Used in `/api/session/info` and in the `question` data-channel payload so the frontend can display the right name. Has no effect on the LLM unless referenced inside `system_prompt`. |
| `goodbye_phrases` | `_DEFAULT_GOODBYE_PHRASES` (`"end of our interview"`, `"brings us to the end"`, `"thank you so much"`, `"great speaking with you"`) | Substrings checked (case-insensitive) against each assistant turn to detect that the conversation is ending. |
| `min_questions` | `6` | The interview can only auto-end once `questions_asked >= min_questions` **and** a goodbye phrase is detected. |

`_build_system_prompt(session)` is a **legacy fallback only** — it
reconstructs the old job-interview-specific prompt (using `jd`, `cv`,
`written_test`, `job_title`, etc.) for callers that don't pass
`system_prompt`. New integrations should always pass a complete
`system_prompt`.

### How a turn is captured

- `agent_session.on("user_input_transcribed")` — fires for the candidate's
  speech. Final transcripts (`ev.is_final`) are appended to
  `conversation_history` as `{"speaker": "candidate", ...}`, increment
  `questions_asked`, and are broadcast to the browser as a `transcript` data
  message.
- `agent_session.on("conversation_item_added")` — fires for **both** roles
  once a chat-context item is committed (this includes the agent's `say()`
  greeting and `generate_reply()` outputs). Assistant turns
  (`item.role == "assistant"`) are appended to `conversation_history` as
  `{"speaker": "ai", ...}`, broadcast as a `question` data message (including
  `agent_name`), and checked against `goodbye_phrases` + `min_questions` to
  decide whether to call `_finish_interview()`.

  Note: `livekit-agents` 1.x removed the older `agent_speech_committed` event
  — `conversation_item_added` is the correct event in this version
  (`livekit-agents>=1.x`, tested against 1.5.17).

## Local dev vs. production

Whether LiveKit Egress recording is active is derived entirely from R2
configuration (`app/config.py`):

```python
EGRESS_ENABLED = bool(R2_ACCESS_KEY_ID and R2_SECRET_ACCESS_KEY and R2_ENDPOINT)
```

**Local dev (`EGRESS_ENABLED = False`, e.g. R2 vars unset)**:
- `app/agent.py` skips `start_recording()` / `stop_recording()`.
- `_finish_interview()` calls `post_session.run_post_session(session_id)`
  directly via `asyncio.create_task(...)`.
- `post_session` finds no `ogg_path` / no `audio.ogg` on disk, sets
  `recording_available = false`, and pushes the callback **without** a
  `recording` file field — transcript + proctoring + identity frames only.
- `routers/webhook.py` is effectively unused (no egress → no `EgressEnded`
  events).

**Production (`EGRESS_ENABLED = True`, R2 fully configured)**:
- `app/agent.py` starts a room-composite audio egress to R2 right after
  joining the room, and stops it in `_finish_interview()` (or, on the 3rd
  proctoring violation, in `routers/websocket.py: _apply_warning()`).
- LiveKit sends an `EgressEnded` webhook to `POST /webhook/livekit`, which
  downloads the OGG from R2 and then calls
  `post_session.run_post_session(session_id)`.
- The callback includes the `recording` file, and
  `recording_service.cleanup_recording()` (called from `/acknowledge`) also
  deletes the R2 object.

## Legacy / unused code

The following modules remain in the repo but are **not imported anywhere**
after the architecture overhaul (Changes 1, 2, 4, 5). They're kept for
reference but have no effect on runtime behavior:

- `app/services/scoring_service.py` — old GPT-4o post-session scoring.
- `app/services/pdf_service.py` — old PDF report generation.
- `app/services/assemblyai_service.py` — old fluency/sentiment analysis via AssemblyAI.
- `app/services/ffmpeg_service.py` — old PCM → MP3 conversion.

`ASSEMBLYAI_API_KEY` / `ASSEMBLYAI_ENABLED` in `app/config.py` are similarly
unused.
