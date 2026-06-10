# Callback Protocol — HR / Middle-layer Integration Contract

This document is the integration contract for the system that calls
InterviewOS (referred to here as "HR" / "the middle layer"). It covers the
three calls that make up a full session lifecycle:

1. HR → InterviewOS: `POST /api/session/start`
2. InterviewOS → HR: callback POST to `callback_url` when the session ends
3. HR → InterviewOS: `POST /api/session/{session_id}/acknowledge`

```mermaid
sequenceDiagram
    participant HR as HR / Middle-layer
    participant IOS as InterviewOS

    HR->>IOS: POST /api/session/start<br/>{system_prompt, agent_voice, agent_name,<br/>goodbye_phrases, min_questions,<br/>callback_url, session_token, ...}
    IOS-->>HR: { session_id, dev_otp: "" }

    Note over IOS: Candidate completes (or abandons)<br/>the interview — see ARCHITECTURE.md

    IOS->>HR: POST {callback_url}<br/>multipart/form-data:<br/>  metadata = JSON (8 fields)<br/>  recording = audio.ogg (if available)<br/>Authorization: Bearer {session_token}
    HR-->>IOS: 2xx

    HR->>IOS: POST /api/session/{session_id}/acknowledge<br/>X-Video-App-Secret: ...
    IOS->>IOS: delete /tmp + R2 copy<br/>state -> ACKNOWLEDGED
    IOS-->>HR: { session_id, state: "ACKNOWLEDGED" }
```

---

## 1. Starting a session

`POST /api/session/start`, header `X-Video-App-Secret: <VIDEO_APP_SECRET>`.

The fields most relevant to the callback contract:

| Field | Type | Default | Notes |
|---|---|---|---|
| `candidate_name` | `str` | *(required)* | Echoed back in the callback. |
| `job_role_name` | `str` | `""` | Echoed back as `job_title`. |
| `system_prompt` | `str \| null` | legacy fallback | Drives the entire conversation — InterviewOS executes it verbatim. |
| `agent_voice` | `str` | `"alloy"` | OpenAI TTS voice. |
| `agent_name` | `str` | `"Alex"` | Display name for the candidate's UI. |
| `goodbye_phrases` | `list[str] \| null` | built-in defaults | How InterviewOS detects the conversation is over. |
| `min_questions` | `int` | `6` | Minimum number of candidate turns before auto-ending. |
| `callback_url` | `str \| null` | `null` | **Where the result is POSTed.** If not set, no callback is ever sent. |
| `session_token` | `str \| null` | `null` | Echoed back as `Authorization: Bearer {session_token}` on the callback. |

Full field list (including pass-through-only fields like `resume_text`,
`jd_text`, `screening_scores`, `slot_time`, `expiry_time`): see `docs/API.md`.

Response:

```json
{ "session_id": "Vv6jsmqYg0ILu6OeHArztlVUHijxk1eNhj31rOafNJc", "dev_otp": "" }
```

`session_id` is an opaque, URL-safe token. The candidate's interview link is
`https://<host>/?slot_id={session_id}`.

---

## 2. The completion callback

When the session reaches `COMPLETED` (or `TERMINATED` due to proctoring),
`workers/post_session.py` calls
`recording_service.send_recording_to_hr(session_id, session, ogg_path)`,
which sends:

```
POST {callback_url}
Content-Type: multipart/form-data
Authorization: Bearer {session_token}      (only if session_token was provided)
```

with two form fields:

- **`metadata`** — a JSON string (see schema below).
- **`recording`** — the OGG audio file, field name `"recording"`, filename
  `"{session_id}.ogg"`, content-type `audio/ogg`. **Only present if a
  recording was actually produced** (i.e. `EGRESS_ENABLED=True` and the
  egress completed successfully). In local dev (`EGRESS_ENABLED=False`) this
  file field is omitted entirely.

If `callback_url` was not set on the session, no callback is sent at all
(`send_recording_to_hr` logs and returns early).

If the POST fails (network error, non-2xx), InterviewOS logs the error and
**does not retry**. The session remains in `COMPLETED`/`TERMINATED` state, so
`GET /api/report/{session_id}` can still be polled as a fallback (see
`docs/API.md`).

### `metadata` JSON schema

| Field | Type | Description |
|---|---|---|
| `session_id` | `string` | Same ID returned from `/api/session/start`. |
| `state` | `string` | `"COMPLETED"` or `"TERMINATED"` at the time of the callback. |
| `candidate_name` | `string` | Echoed from the start request. |
| `job_title` | `string` | Echoed from `job_role_name` in the start request. |
| `conversation_history` | `array` | Ordered list of turns — see below. |
| `proctoring` | `object` | `{ tab_switches, face_violations, warnings_issued, violation_log }`. |
| `identity_frames` | `array` | List of `{ timestamp, reason, image_b64 }` — base64 JPEG snapshots captured during proctoring. Empty if none were captured. |
| `recording_available` | `boolean` | `true` if a `recording` file is attached to this request. |

Each `conversation_history` entry:

| Field | Type | Description |
|---|---|---|
| `speaker` | `string` | `"ai"` or `"candidate"`. |
| `text` | `string` | Transcribed/spoken text for this turn. |
| `timestamp` | `string` | ISO-8601 UTC timestamp. |
| `question_number` | `int` | Value of `questions_asked` at the time this turn was recorded (increments once per **candidate** turn). |

Each `proctoring.violation_log` entry:

| Field | Type | Description |
|---|---|---|
| `type` | `string` | `"tab_switch"` or `"face_{violation}"` (e.g. `"face_no_face"`, `"face_multiple_faces"`). |
| `timestamp` | `string` | ISO-8601 timestamp from the browser. |

### Worked example (real captured payload, local dev — `EGRESS_ENABLED=False`)

This is an actual `metadata` payload captured during local end-to-end
testing (`tools/mock_callback_receiver.py`, `Authorization: Bearer
test-token-123`), trimmed for length:

```json
{
  "session_id": "WIoMGXdEBMjawNDFnHv-JCaZZcbSkhW3frCNtIoboX8",
  "state": "COMPLETED",
  "candidate_name": "Test Candidate",
  "job_title": "Backend Engineer",
  "conversation_history": [
    {
      "speaker": "ai",
      "text": "Hello Test Candidate! I'm Riya, your interviewer today. Welcome to the Backend Engineer interview. I'll be asking you several questions — please speak clearly and take your time. Let's get started.",
      "timestamp": "2026-06-10T10:45:53.806446+00:00",
      "question_number": 0
    },
    {
      "speaker": "ai",
      "text": "First question: In Python, what is the difference between a list and a tuple?",
      "timestamp": "2026-06-10T10:46:05.835138+00:00",
      "question_number": 0
    },
    {
      "speaker": "candidate",
      "text": "Hmm",
      "timestamp": "2026-06-10T10:46:10.557610+00:00",
      "question_number": 0
    },
    {
      "speaker": "candidate",
      "text": "I'm not really sure what is the difference between a disk and a tuple.",
      "timestamp": "2026-06-10T10:46:15.875894+00:00",
      "question_number": 1
    },
    {
      "speaker": "ai",
      "text": "Sure, no problem! Let me rephrase that. In Python, how do lists and tuples differ? What makes them different?",
      "timestamp": "2026-06-10T10:46:41.761784+00:00",
      "question_number": 3
    },
    {
      "speaker": "candidate",
      "text": "I'm not really sure about that, I don't know the answer to this question.",
      "timestamp": "2026-06-10T10:46:51.079502+00:00",
      "question_number": 3
    },
    {
      "speaker": "ai",
      "text": "No worries, let's move on. Next question: Can you explain what a REST API is and why it is used?",
      "timestamp": "2026-06-10T10:46:58.913716+00:00",
      "question_number": 4
    },
    {
      "speaker": "candidate",
      "text": "I just know REST API is something that it's like a framework for Python and it is used for faster communication, stronger builds and easier builds for software development. That's pretty much all I know.",
      "timestamp": "2026-06-10T10:47:16.324461+00:00",
      "question_number": 4
    },
    {
      "speaker": "ai",
      "text": "Thank you for sharing that. That brings us to the end of our interview today. Thank you so much, it was great speaking with you.",
      "timestamp": "2026-06-10T10:47:25.429978+00:00",
      "question_number": 5
    }
  ],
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

In production (`EGRESS_ENABLED=True`), the same request would additionally
include a `recording` file field containing the OGG audio, and
`recording_available` would be `true`.

---

## 3. Acknowledging receipt

Once HR has durably stored the callback payload (and recording, if any), it
must call:

```
POST /api/session/{session_id}/acknowledge
X-Video-App-Secret: <VIDEO_APP_SECRET>
```

**Required state:** `session.state` must be `COMPLETED`, `TERMINATED`, or
`FAILED`. Otherwise InterviewOS returns `409`:

```json
{ "detail": "Session is in state 'IN_PROGRESS', not ready to acknowledge" }
```

**On success**, InterviewOS:
- Deletes `/tmp/interviewos/{session_id}/` (the OGG recording and any
  identity-frame JPEGs).
- Deletes the R2 object `interviews/{session_id}.ogg`, if it exists.
- Sets `state = "ACKNOWLEDGED"`.

```json
{ "session_id": "...", "state": "ACKNOWLEDGED" }
```

After this, InterviewOS holds **no data** for the session beyond the
in-memory/JSON session record itself (which has no further use and may be
pruned by a future housekeeping job — there is currently no automatic
deletion of the session record itself).

---

## Summary checklist for integrators

- [ ] Generate (or reuse) a `session_token` per session and include it in
      `/session/start`; verify the `Authorization: Bearer {session_token}`
      header on incoming callbacks matches it.
- [ ] Expose an HTTPS endpoint as `callback_url` that accepts
      `multipart/form-data` with a `metadata` field (JSON string) and an
      optional `recording` file field.
- [ ] Treat `recording_available: false` / missing `recording` field as
      "transcript-only" — this is normal in local/dev deployments without R2
      configured.
- [ ] After persisting the callback payload, call `/acknowledge` so
      InterviewOS can clean up its temporary storage.
- [ ] Use `GET /api/report/{session_id}` only as a fallback/debugging tool —
      the callback is the primary delivery mechanism and is not retried on
      failure.
