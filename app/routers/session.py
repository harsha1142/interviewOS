import secrets
from typing import Any

from fastapi import APIRouter, Depends, Header, HTTPException

from app.config import LIVEKIT_URL, VIDEO_APP_SECRET
from app.models.schemas import SessionStartRequest, SessionStartResponse
from app.services import livekit_service, recording_service, stt_service, tts_service
from app.session_store import persist, sessions

router = APIRouter(prefix="/api")


def require_secret(x_video_app_secret: str = Header(...)):
    if x_video_app_secret != VIDEO_APP_SECRET:
        raise HTTPException(status_code=401, detail="Unauthorized")


@router.get("/health")
async def health():
    return {"status": "healthy"}


@router.get("/health/services", dependencies=[Depends(require_secret)])
async def health_services():
    """
    Tests live connectivity to Smallest.ai TTS and STT APIs.
    Returns {"tts": "ok"|"error: ...", "stt": "ok"|"error: ..."}.
    Use this to distinguish API failures from code bugs.
    """
    results: dict[str, str] = {}

    # ── TTS ──────────────────────────────────────────────────────────────────
    try:
        audio = await tts_service.synthesize("Hello.")
        results["tts"] = f"ok ({len(audio)} bytes)"
    except Exception as exc:
        results["tts"] = f"error: {exc}"

    # ── STT ──────────────────────────────────────────────────────────────────
    # Send 0.5 s of silence (8000 int16 samples = 16000 bytes at 16 kHz).
    # A healthy STT endpoint will accept it and return an empty transcript.
    try:
        silence = bytes(16000)
        await stt_service.transcribe_pcm(silence)
        results["stt"] = "ok"
    except Exception as exc:
        results["stt"] = f"error: {exc}"

    return results


@router.post(
    "/session/start",
    response_model=SessionStartResponse,
    dependencies=[Depends(require_secret)],
)
async def start_session(payload: SessionStartRequest):
    session_id = secrets.token_urlsafe(32)
    room_name = f"room_{session_id[:12]}"

    try:
        await livekit_service.create_room(room_name)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Failed to create LiveKit room: {exc}")

    sessions[session_id] = {
        "session_id": session_id,
        "candidate_name": payload.candidate_name,
        "job_title": payload.job_role_name,
        "job_role_id": payload.job_role_id,
        "jd": payload.jd_text,
        "cv": payload.resume_text,
        "written_test": payload.written_test or "",
        "screening_scores": payload.screening_scores.model_dump() if payload.screening_scores else None,
        "slot_time": payload.slot_time,
        "expiry_time": payload.expiry_time,
        "livekit_room": room_name,
        "state": "CREATED",
        "conversation_history": [],
        "questions_asked": 0,
        "warnings": [],
        "frames": [],
        "struggle_log": [],
        "started_at": None,
        "last_activity": None,
        "websocket": None,
        # Push-based callback lifecycle (Change 1)
        "callback_url": payload.callback_url,
        "session_token": payload.session_token,
        # Generic prompt-based blackbox (Change 4)
        "system_prompt": payload.system_prompt,
        "agent_voice": payload.agent_voice or "alloy",
        "agent_name": payload.agent_name or "Alex",
        "goodbye_phrases": payload.goodbye_phrases,
        "min_questions": payload.min_questions or 6,
    }

    return SessionStartResponse(session_id=session_id)


@router.get("/session/info")
async def get_session_info(slot_id: str):
    session = _get_or_404(slot_id)

    if session["state"] == "COMPLETED":
        raise HTTPException(status_code=403, detail="This interview has already been completed")

    return {
        "candidate_name": session["candidate_name"],
        "job_role_name": session["job_title"],
        "agent_name": session.get("agent_name") or "Alex",
        "state": session["state"],
    }


@router.get("/session/join")
async def join_session(slot_id: str):
    session = _get_or_404(slot_id)

    if session["state"] == "COMPLETED":
        raise HTTPException(status_code=403, detail="Interview already completed")
    if session["state"] == "TERMINATED":
        raise HTTPException(status_code=403, detail="Session was terminated")

    token = livekit_service.generate_candidate_token(
        session["livekit_room"],
        session["candidate_name"],
        slot_id,
    )

    if session["state"] == "CREATED":
        session["state"] = "WAITING"

    return {
        "livekit_url": LIVEKIT_URL,
        "token": token,
        "session_id": slot_id,
    }


@router.get("/report/{session_id}", dependencies=[Depends(require_secret)])
async def get_report(session_id: str):
    """
    Lightweight status/result endpoint. The full result payload (including the
    OGG recording) is pushed to `callback_url` when the session completes
    (see `recording_service.send_recording_to_hr`) — this endpoint exists
    for polling/debugging only.
    """
    session = _get_or_404(session_id)

    if session["state"] not in ("COMPLETED", "TERMINATED", "FAILED", "ACKNOWLEDGED"):
        return {"status": "not_ready", "state": session["state"]}

    return {
        "session_id": session_id,
        "state": session["state"],
        "candidate_name": session.get("candidate_name"),
        "job_title": session.get("job_title"),
        "conversation_history": session.get("conversation_history", []),
        "proctoring": _proctoring_summary(session),
        "identity_frames": session.get("frames_b64", []),
        "recording_available": session.get("recording_available", False),
    }


@router.post("/session/{session_id}/acknowledge", dependencies=[Depends(require_secret)])
async def acknowledge_session(session_id: str):
    """
    Called by the HR/middle-layer module after it has received and stored the
    completion callback (OGG + transcript + proctoring). interviewOS deletes
    its local temp files and the R2 copy of the recording, then becomes
    stateless for this session.
    """
    session = _get_or_404(session_id)

    if session["state"] not in ("COMPLETED", "TERMINATED", "FAILED"):
        raise HTTPException(
            status_code=409,
            detail=f"Session is in state '{session['state']}', not ready to acknowledge",
        )

    # Delete local /tmp files and the R2 copy of the recording
    recording_service.cleanup_recording(session_id)

    session["state"] = "ACKNOWLEDGED"
    persist(session_id, session)

    return {"session_id": session_id, "state": "ACKNOWLEDGED"}


def _proctoring_summary(session: dict) -> dict:
    warnings = session.get("warnings", [])
    return {
        "tab_switches": sum(1 for w in warnings if w.get("type") == "tab_switch"),
        "face_violations": sum(1 for w in warnings if str(w.get("type", "")).startswith("face_")),
        "warnings_issued": len(warnings),
        "violation_log": warnings,
    }


# ── helpers ───────────────────────────────────────────────────────────────────

def _get_or_404(session_id: str) -> dict[str, Any]:
    session = sessions.get(session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Invalid session link")
    return session


