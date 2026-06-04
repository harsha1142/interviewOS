import asyncio
import base64
import json
from datetime import datetime, timezone
from pathlib import Path

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from app.services import llm_service, stt_service, tts_service
from app.session_store import sessions
from app.workers import post_session

router = APIRouter()

TMP_BASE = Path("/tmp/interviewos")
NUDGE_SECS  = 180   # 3 min — show gentle nudge
LIMIT_SECS  = 300   # 5 min — force move to next question

# Per-session asyncio timer tasks
_timers: dict[str, asyncio.Task] = {}


def _session_dir(session_id: str) -> Path:
    d = TMP_BASE / session_id
    d.mkdir(parents=True, exist_ok=True)
    return d


# ─── WebSocket entry point ────────────────────────────────────────────────────

@router.websocket("/ws/{session_id}")
async def websocket_endpoint(websocket: WebSocket, session_id: str):
    session = sessions.get(session_id)
    if not session:
        await websocket.close(code=4004)
        return

    await websocket.accept()
    session["websocket"]  = websocket
    session["state"]      = "IN_PROGRESS"
    session["ai_speaking"] = False
    session["started_at"] = datetime.now(timezone.utc).isoformat()

    audio_path = _session_dir(session_id) / "audio.pcm"
    session["audio_path"] = audio_path          # timer tasks need this
    audio_file = open(audio_path, "ab")

    # Kick off the first AI message without blocking the receive loop
    asyncio.create_task(_ask_next_question(websocket, session, session_id))

    try:
        while True:
            message = await websocket.receive()

            # Starlette's low-level receive() returns a disconnect dict instead
            # of raising WebSocketDisconnect — catch it here so the next
            # receive() call doesn't throw RuntimeError.
            if message.get("type") == "websocket.disconnect":
                break

            # Binary = raw PCM audio chunk from the browser
            if "bytes" in message and message["bytes"]:
                if not session.get("ai_speaking"):   # drop audio while AI speaks
                    audio_file.write(message["bytes"])
                    audio_file.flush()
                    session["last_activity"] = datetime.now(timezone.utc).isoformat()

            elif "text" in message:
                try:
                    data = json.loads(message["text"])
                except json.JSONDecodeError:
                    continue

                msg_type = data.get("type")

                if msg_type == "submit":
                    await _handle_submit(
                        websocket, session, session_id, audio_file, audio_path
                    )

                elif msg_type == "ai_speaking_start":
                    session["ai_speaking"] = True
                    print(f"[AI_SPEAKING] START")
                    # Clear the PCM buffer — we only want the candidate's answer
                    audio_file.flush()
                    audio_path.write_bytes(b"")

                elif msg_type == "ai_speaking_end":
                    session["ai_speaking"] = False
                    print(f"[AI_SPEAKING] END")

                elif msg_type == "tab_switch":
                    await _handle_tab_switch(websocket, session, session_id, data)

                elif msg_type == "face_violation":
                    await _handle_face_violation(websocket, session, session_id, data)

                elif msg_type == "frame":
                    _handle_frame(session, session_id, data)

                elif msg_type in ("speaking_start", "speaking_end"):
                    session["last_activity"] = datetime.now(timezone.utc).isoformat()

                elif msg_type == "disconnect":
                    break

    except WebSocketDisconnect:
        pass
    finally:
        audio_file.close()
        session["websocket"]   = None
        session["ai_speaking"] = False
        _cancel_timer(session_id)


# ─── Submit ───────────────────────────────────────────────────────────────────

async def _handle_submit(
    websocket: WebSocket,
    session: dict,
    session_id: str,
    audio_file,
    audio_path: Path,
):
    # Safety reset — ensures audio is recorded even if ai_speaking_end was never received
    session["ai_speaking"] = False
    _cancel_timer(session_id)
    audio_file.flush()

    await websocket.send_json({"type": "ai_thinking", "data": {}})

    # STT
    pcm_data = audio_path.read_bytes() if audio_path.exists() else b""
    print(f"[SUBMIT] Q{session['questions_asked']}: audio file size = {len(pcm_data)} bytes")
    transcript = ""
    if pcm_data:
        try:
            transcript = await stt_service.transcribe_pcm(pcm_data)
        except Exception as exc:
            print(f"[STT error] {session_id}: {exc}")
    NO_SPEECH = "[no speech detected]"
    transcript = transcript or NO_SPEECH

    q_num = session["questions_asked"]

    # Struggle detection for Phase 4 scoring (skip STT failures)
    if llm_service.is_struggling(transcript):
        session["struggle_log"].append({
            "question_number": q_num,
            "transcript_snippet": transcript[:120],
        })

    # When STT captures nothing, replace with a clear instruction so GPT-4o
    # briefly acknowledges the issue and repeats the question rather than
    # treating silence as a real answer.
    history_text = (
        "[Candidate's audio was not captured. Acknowledge this very briefly "
        "and repeat your previous question.]"
        if transcript == NO_SPEECH else transcript
    )

    # Store candidate turn
    session["conversation_history"].append({
        "speaker": "candidate",
        "text": history_text,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "question_number": q_num,
    })
    session["questions_asked"] += 1

    # Echo transcript to frontend so the candidate can see what was heard
    await websocket.send_json({
        "type": "transcript",
        "data": {"speaker": "candidate", "text": transcript},
    })

    # Clear audio for the next question
    audio_path.write_bytes(b"")

    # GPT-4o → next question
    await _ask_next_question(websocket, session, session_id)


# ─── Core: GPT-4o + TTS → send question to frontend ─────────────────────────

async def _ask_next_question(websocket: WebSocket, session: dict, session_id: str):
    # GPT-4o (retry once on failure)
    text, is_complete = "", False
    for attempt in range(2):
        try:
            text, is_complete = await llm_service.get_next_message(session)
            break
        except Exception as exc:
            print(f"[LLM error] attempt {attempt + 1} — {session_id}: {exc}")
            if attempt == 1:
                await websocket.send_json({
                    "type": "ai_error",
                    "data": {"message": "Interviewer is momentarily unavailable. Please hold."},
                })
                return

    # TTS (graceful fallback to text-only if it fails)
    audio_b64: str | None = None
    try:
        print(f"[TTS] Starting synthesis for Q{session['questions_asked']}: {text[:80]}...")
        audio_bytes = await tts_service.synthesize(text)
        print(f"[TTS] Success: {len(audio_bytes)} bytes")
        audio_b64 = base64.b64encode(audio_bytes).decode()
    except Exception as exc:
        print(f"[TTS] ERROR for Q{session['questions_asked']}: {exc}")

    # Store AI turn
    session["conversation_history"].append({
        "speaker": "ai",
        "text": text,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "question_number": session["questions_asked"],
    })

    # Send question to frontend
    payload: dict = {
        "text": text,
        "question_number": session["questions_asked"],
        "has_audio": audio_b64 is not None,
    }
    if audio_b64:
        payload["audio_b64"] = audio_b64

    await websocket.send_json({"type": "question", "data": payload})

    # Safety: only end interview if we've asked at least 6 questions
    min_questions = 6
    if is_complete and session["questions_asked"] >= min_questions:
        session["state"] = "COMPLETING"
        await websocket.send_json({
            "type": "interview_end",
            "data": {"message": f"Thank you {session['candidate_name']}, your interview is complete."},
        })
        asyncio.create_task(post_session.run_post_session(session_id))
        return
    elif is_complete:
        # GPT-4o tried to end too early — ignore and continue
        print(f"[LLM] Premature interview_end at Q{session['questions_asked']} (need {min_questions}) — continuing")
        return

    # Start per-question timer
    _reset_question_timer(session_id, session["questions_asked"])


# ─── Per-question timer ───────────────────────────────────────────────────────

def _reset_question_timer(session_id: str, question_number: int):
    _cancel_timer(session_id)
    _timers[session_id] = asyncio.create_task(
        _question_timer_task(session_id, question_number)
    )


def _cancel_timer(session_id: str):
    task = _timers.pop(session_id, None)
    if task and not task.done():
        task.cancel()


async def _question_timer_task(session_id: str, question_number: int):
    try:
        # 3-minute nudge
        await asyncio.sleep(NUDGE_SECS)
        session = sessions.get(session_id)
        ws = session and session.get("websocket")
        if ws and session.get("questions_asked") == question_number \
                and session.get("state") == "IN_PROGRESS":
            await ws.send_json({
                "type": "question_nudge",
                "data": {"message": "Take your time — click Submit when you're ready."},
            })

        # 2 more minutes (5 total) → force move on
        await asyncio.sleep(LIMIT_SECS - NUDGE_SECS)
        session = sessions.get(session_id)
        ws = session and session.get("websocket")
        if ws and session.get("questions_asked") == question_number \
                and session.get("state") == "IN_PROGRESS":
            await ws.send_json({
                "type": "question_timeout",
                "data": {"message": "Time limit reached — moving to the next question."},
            })
            # Force-submit a timed-out turn
            session["conversation_history"].append({
                "speaker": "candidate",
                "text": "[time limit reached — no answer submitted]",
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "question_number": question_number,
                "timed_out": True,
            })
            session["questions_asked"] += 1
            audio_path: Path | None = session.get("audio_path")
            if audio_path and audio_path.exists():
                audio_path.write_bytes(b"")
            await _ask_next_question(ws, session, session_id)

    except asyncio.CancelledError:
        pass


# ─── Frame capture ───────────────────────────────────────────────────────────

def _handle_frame(session: dict, session_id: str, data: dict) -> None:
    """Save a browser-captured JPEG frame to /tmp/session_{id}/frames/."""
    frame_data = data.get("data", {})
    image_b64  = frame_data.get("image_b64", "")
    if not image_b64:
        return

    frames_dir = _session_dir(session_id) / "frames"
    frames_dir.mkdir(exist_ok=True)

    frame_num  = len(session.get("frames", [])) + 1
    frame_path = frames_dir / f"frame_{frame_num:03d}.jpg"

    try:
        frame_path.write_bytes(base64.b64decode(image_b64))
    except Exception as exc:
        print(f"[Frame] save error {session_id}: {exc}")
        return

    session.setdefault("frames", []).append({
        "path":      str(frame_path),
        "timestamp": frame_data.get("timestamp", _now()),
        "reason":    frame_data.get("reason", "periodic"),
    })


# ─── Proctoring ───────────────────────────────────────────────────────────────

async def _handle_tab_switch(
    websocket: WebSocket, session: dict, session_id: str, data: dict
):
    session["warnings"].append({
        "type": "tab_switch",
        "timestamp": data.get("data", {}).get("timestamp", _now()),
    })
    await _apply_warning(websocket, session, session_id, "tab_switch")


async def _handle_face_violation(
    websocket: WebSocket, session: dict, session_id: str, data: dict
):
    violation = data.get("data", {}).get("violation", "unknown")
    session["warnings"].append({
        "type": f"face_{violation}",
        "timestamp": data.get("data", {}).get("timestamp", _now()),
    })
    await _apply_warning(websocket, session, session_id, violation)


async def _apply_warning(
    websocket: WebSocket, session: dict, session_id: str, reason: str
):
    count = len(session["warnings"])
    if count >= 3:
        session["state"] = "TERMINATED"
        _cancel_timer(session_id)
        await websocket.send_json({
            "type": "terminate",
            "data": {"reason": f"{reason} — 3rd violation", "warning_count": count},
        })
        asyncio.create_task(post_session.run_post_session(session_id))
    else:
        await websocket.send_json({
            "type": "warning",
            "data": {"number": count, "reason": reason},
        })


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()
