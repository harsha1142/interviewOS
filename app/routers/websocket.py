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
NUDGE_SECS = 180
LIMIT_SECS = 300

_timers: dict[str, asyncio.Task] = {}


def _session_dir(session_id: str) -> Path:
    d = TMP_BASE / session_id
    d.mkdir(parents=True, exist_ok=True)
    return d


@router.websocket("/ws/{session_id}")
async def websocket_endpoint(websocket: WebSocket, session_id: str):
    session = sessions.get(session_id)
    if not session:
        await websocket.accept()
        await websocket.close(code=4004)
        return

    await websocket.accept()
    session["websocket"]   = websocket
    session["state"]       = "IN_PROGRESS"
    session["ai_speaking"] = False
    session["started_at"]  = datetime.now(timezone.utc).isoformat()

    audio_path = _session_dir(session_id) / "audio.pcm"
    session["audio_path"] = audio_path
    audio_file = open(audio_path, "ab")

    asyncio.create_task(_ask_next_question(websocket, session, session_id))

    try:
        while True:
            message = await websocket.receive()
            if message.get("type") == "websocket.disconnect":
                break

            if "bytes" in message and message["bytes"]:
                if not session.get("ai_speaking"):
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
                    await _handle_submit(websocket, session, session_id, audio_file, audio_path)
                elif msg_type == "ai_speaking_start":
                    session["ai_speaking"] = True
                    audio_file.flush()
                    audio_path.write_bytes(b"")
                elif msg_type == "ai_speaking_end":
                    session["ai_speaking"] = False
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


async def _handle_submit(websocket, session, session_id, audio_file, audio_path):
    session["ai_speaking"] = False
    _cancel_timer(session_id)
    audio_file.flush()

    await websocket.send_json({"type": "ai_thinking", "data": {}})

    pcm_data = audio_path.read_bytes() if audio_path.exists() else b""
    transcript = ""
    if pcm_data:
        try:
            transcript = await stt_service.transcribe_pcm(pcm_data)
        except Exception as exc:
            print(f"[STT error] {session_id}: {exc}")

    NO_SPEECH = "[no speech detected]"
    transcript = transcript or NO_SPEECH

    q_num = session["questions_asked"]

    if llm_service.is_struggling(transcript):
        session["struggle_log"].append({
            "question_number": q_num,
            "transcript_snippet": transcript[:120],
        })

    history_text = (
        "[Candidate's audio was not captured. Acknowledge briefly and repeat question.]"
        if transcript == NO_SPEECH else transcript
    )

    session["conversation_history"].append({
        "speaker": "candidate",
        "text": history_text,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "question_number": q_num,
    })
    session["questions_asked"] += 1

    await websocket.send_json({
        "type": "transcript",
        "data": {"speaker": "candidate", "text": transcript},
    })

    audio_path.write_bytes(b"")
    await _ask_next_question(websocket, session, session_id)


async def _ask_next_question(websocket, session, session_id):
    text, is_complete = "", False
    for attempt in range(2):
        try:
            text, is_complete = await llm_service.get_next_message(session)
            break
        except Exception as exc:
            print(f"[LLM error] attempt {attempt+1} — {session_id}: {exc}")
            if attempt == 1:
                await websocket.send_json({
                    "type": "ai_error",
                    "data": {"message": "Interviewer is momentarily unavailable. Please hold."},
                })
                return

    audio_b64: str | None = None
    try:
        audio_bytes = await tts_service.synthesize(text)
        if audio_bytes:
            audio_b64 = base64.b64encode(audio_bytes).decode()
    except Exception as exc:
        print(f"[TTS error] {session_id}: {exc}")

    session["conversation_history"].append({
        "speaker": "ai",
        "text": text,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "question_number": session["questions_asked"],
    })

    payload: dict = {
        "text": text,
        "question_number": session["questions_asked"],
        "has_audio": audio_b64 is not None,
    }
    if audio_b64:
        payload["audio_b64"] = audio_b64

    await websocket.send_json({"type": "question", "data": payload})

    if is_complete:
        session["state"] = "COMPLETING"
        await websocket.send_json({
            "type": "interview_end",
            "data": {"message": f"Thank you {session['candidate_name']}, your interview is complete."},
        })
        asyncio.create_task(post_session.run_post_session(session_id))
        return

    _reset_question_timer(session_id, session["questions_asked"])


def _reset_question_timer(session_id, question_number):
    _cancel_timer(session_id)
    _timers[session_id] = asyncio.create_task(
        _question_timer_task(session_id, question_number)
    )


def _cancel_timer(session_id):
    task = _timers.pop(session_id, None)
    if task and not task.done():
        task.cancel()


async def _question_timer_task(session_id, question_number):
    try:
        await asyncio.sleep(NUDGE_SECS)
        session = sessions.get(session_id)
        ws = session and session.get("websocket")
        if ws and session.get("questions_asked") == question_number and session.get("state") == "IN_PROGRESS":
            await ws.send_json({"type": "question_nudge", "data": {"message": "Take your time — click Submit when ready."}})

        await asyncio.sleep(LIMIT_SECS - NUDGE_SECS)
        session = sessions.get(session_id)
        ws = session and session.get("websocket")
        if ws and session.get("questions_asked") == question_number and session.get("state") == "IN_PROGRESS":
            await ws.send_json({"type": "question_timeout", "data": {"message": "Time's up — moving to next question."}})
            session["conversation_history"].append({
                "speaker": "candidate",
                "text": "[time limit reached — no answer submitted]",
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "question_number": question_number,
                "timed_out": True,
            })
            session["questions_asked"] += 1
            audio_path = session.get("audio_path")
            if audio_path and audio_path.exists():
                audio_path.write_bytes(b"")
            await _ask_next_question(ws, session, session_id)
    except asyncio.CancelledError:
        pass


def _handle_frame(session, session_id, data):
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
        print(f"[Frame] {session_id}: {exc}")
        return
    session.setdefault("frames", []).append({
        "path":      str(frame_path),
        "timestamp": frame_data.get("timestamp", _now()),
        "reason":    frame_data.get("reason", "periodic"),
    })


async def _handle_tab_switch(websocket, session, session_id, data):
    session["warnings"].append({"type": "tab_switch", "timestamp": data.get("data", {}).get("timestamp", _now())})
    await _apply_warning(websocket, session, session_id, "tab_switch")


async def _handle_face_violation(websocket, session, session_id, data):
    violation = data.get("data", {}).get("violation", "unknown")
    session["warnings"].append({"type": f"face_{violation}", "timestamp": data.get("data", {}).get("timestamp", _now())})
    await _apply_warning(websocket, session, session_id, violation)


async def _apply_warning(websocket, session, session_id, reason):
    count = len(session["warnings"])
    if count >= 3:
        session["state"] = "TERMINATED"
        _cancel_timer(session_id)
        await websocket.send_json({"type": "terminate", "data": {"reason": reason, "warning_count": count}})
        asyncio.create_task(post_session.run_post_session(session_id))
    else:
        await websocket.send_json({"type": "warning", "data": {"number": count, "reason": reason}})


def _now():
    return datetime.now(timezone.utc).isoformat()
