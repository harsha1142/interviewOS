# Real-time Message Spec

Two independent real-time channels run in parallel during an interview:

- **Channel A — LiveKit Data Channel**: agent ⇄ browser, carries
  conversation/UI messages. Sent via
  `ctx.room.local_participant.publish_data(...)` in `app/agent.py` and
  received via `RoomEvent.DataReceived` in `app/frontend/room.js`.
- **Channel B — FastAPI WebSocket** (`/ws/{session_id}`): browser ⇄ server,
  carries proctoring events and session-control signals. Implemented in
  `app/routers/websocket.py` / `app/frontend/room.js`.

Audio itself never goes through either of these — it's published as LiveKit
media tracks (candidate mic ⇄ agent TTS/STT).

```mermaid
sequenceDiagram
    participant Browser
    participant LK as LiveKit (Data Channel)
    participant Agent
    participant WS as FastAPI /ws/{session_id}

    Agent->>LK: "question" {text, question_number, has_audio, agent_name}
    LK->>Browser: "question"
    Browser->>Browser: showQuestion() — display text, reset timer

    Browser->>Agent: candidate audio (LiveKit media track)
    Agent->>LK: "transcript" {speaker: "candidate", text}
    LK->>Browser: "transcript"
    Browser->>Browser: showTranscript() — show "You said: ..."

    Browser->>WS: "tab_switch" / "face_violation" / "frame"
    WS->>Browser: "warning" {number, reason}  (1st/2nd violation)
    WS->>Browser: "terminate" {reason, warning_count}  (3rd violation)

    Agent->>LK: "interview_end" {message}
    LK->>Browser: "interview_end"
    Browser->>Browser: endInterview() -> screen-end
```

---

## Channel A — LiveKit Data Channel

Sent by `app/agent.py` via `ctx.room.local_participant.publish_data(json_bytes, reliable=True)`.
Received by `app/frontend/room.js` in `handleServerMessage()`.

### `question`

**Trigger:** `conversation_item_added` event for an `assistant` chat item
(`app/agent.py`, `on_conversation_item`) — fires for the greeting, every
generated question, and any other assistant utterance.

```json
{
  "type": "question",
  "data": {
    "text": "First question: In Python, what is the difference between a list and a tuple?",
    "question_number": 0,
    "has_audio": true,
    "agent_name": "Riya"
  }
}
```

**Frontend behavior** (`showQuestion`, `room.js:391`): displays `text`,
sets the AI status line to `"{agent_name} is speaking…"`, hides the
listening indicator, clears any nudge, and resets the 5-minute
per-question timer.

### `transcript`

**Trigger:** `user_input_transcribed` event with `is_final = true`
(`app/agent.py`, `on_user_speech`) — one per final candidate utterance.

```json
{
  "type": "transcript",
  "data": { "speaker": "candidate", "text": "I'm not really sure about that." }
}
```

**Frontend behavior** (`showTranscript`, `room.js:406`): replaces the
question text area with `"You said: {text}"` and sets AI status to
`"Processing your answer…"`.

### `interview_end`

**Trigger:** `_finish_interview()` (`app/agent.py`) — once a goodbye phrase is
detected in an assistant turn and `questions_asked >= min_questions`.

```json
{
  "type": "interview_end",
  "data": { "message": "Thank you Test Candidate, your interview is complete." }
}
```

**Frontend behavior** (`endInterview(null)`, `room.js:474`): stops timers,
the visualizer and proctoring, closes the WebSocket, disconnects the LiveKit
room, and shows the `screen-end` screen.

### Handled-but-not-currently-sent (forward compatibility)

`app/frontend/room.js: handleServerMessage()` also has cases for the
following message types, but **`app/agent.py` does not currently emit any of
them**. They're left in place for forward/backward compatibility with future
agent versions or alternative `system_prompt`-driven behaviors:

| Type | Frontend behavior if received |
|---|---|
| `ai_thinking` | Sets AI status to `"{agent_name} is thinking…"`. |
| `question_nudge` | Shows a nudge banner with `data.message`. |
| `question_timeout` | Shows a nudge banner styled as a timeout. |
| `ai_error` | Sets AI status text to `data.message`. |

---

## Channel B — FastAPI WebSocket `/ws/{session_id}`

Implemented in `app/routers/websocket.py`. The browser opens this connection
right after `RoomEvent.Connected` (`room.js: connectWebSocket()`).

### Browser → Server

#### `tab_switch`

**Trigger:** `proctoring.js` detects the candidate switched tabs / lost window
focus.

```json
{ "type": "tab_switch", "data": { "timestamp": "2026-06-10T10:46:10.000Z" } }
```

**Server behavior** (`_handle_tab_switch`, `websocket.py:73`): appends
`{"type": "tab_switch", "timestamp": ...}` to `session["warnings"]`, then
calls `_apply_warning()`.

#### `face_violation`

**Trigger:** `proctoring.js` (face-api.js) detects no face / multiple faces
for the configured number of consecutive checks.

```json
{ "type": "face_violation", "data": { "violation": "no_face", "timestamp": "..." } }
```

`violation` is typically `"no_face"` or `"multiple_faces"`.

**Server behavior** (`_handle_face_violation`, `websocket.py:83`): appends
`{"type": "face_{violation}", "timestamp": ...}` to `session["warnings"]`,
then calls `_apply_warning()`.

#### `frame`

**Trigger:** periodic identity-frame capture from `proctoring.js` (and on
violations).

```json
{
  "type": "frame",
  "data": {
    "image_b64": "<base64 JPEG>",
    "timestamp": "...",
    "reason": "periodic"
  }
}
```

**Server behavior** (`_handle_frame`, `websocket.py:131`): writes the JPEG to
`/tmp/interviewos/{session_id}/frames/frame_{NNN}.jpg` and appends
`{"path", "timestamp", "reason"}` to `session["frames"]`. These are later
base64-re-encoded into `identity_frames` by
`workers/post_session.py: _load_frames()`.

#### `disconnect`

**Trigger:** sent by the browser when it intentionally tears down the
session (not currently sent by `room.js`, but handled server-side).

```json
{ "type": "disconnect" }
```

**Server behavior**: breaks out of the WebSocket receive loop (clean close).

### Server → Browser

#### `warning`

**Trigger:** `_apply_warning()` (`websocket.py:94`) on the 1st or 2nd
proctoring violation (`len(session["warnings"]) < 3`).

```json
{ "type": "warning", "data": { "number": 1, "reason": "tab_switch" } }
```

**Frontend behavior** (`showWarningBanner`, `room.js:466`): shows a banner
"Warning {number}/2: flagged for {label}. A third violation will end your
interview."

#### `terminate`

**Trigger:** `_apply_warning()` on the 3rd violation
(`len(session["warnings"]) >= 3`). Also sets `session["state"] = "TERMINATED"`
and either stops egress (triggering `post_session` via the webhook) or calls
`post_session.run_post_session()` directly if egress is disabled.

```json
{
  "type": "terminate",
  "data": { "reason": "no_face — 3rd violation", "warning_count": 3 }
}
```

**Frontend behavior** (`endInterview`, `room.js:375`): shows
`screen-end` with the message "Your interview was terminated due to a policy
violation."
