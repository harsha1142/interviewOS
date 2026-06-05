import secrets
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, Header, HTTPException
from fastapi.responses import FileResponse

from app.config import LIVEKIT_URL, VIDEO_APP_SECRET
from app.models.schemas import SessionStartRequest, SessionStartResponse
from app.services import livekit_service, scoring_service, stt_service, tts_service
from app.session_store import sessions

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
    }

    return SessionStartResponse(session_id=session_id)


@router.get("/session/info")
async def get_session_info(slot_id: str):
    session = _get_or_404(slot_id)
    _check_expiry(session)

    if session["state"] == "COMPLETED":
        raise HTTPException(status_code=403, detail="This interview has already been completed")

    return {
        "candidate_name": session["candidate_name"],
        "job_role_name": session["job_title"],
        "expiry_time": session["expiry_time"],
        "state": session["state"],
    }


@router.get("/session/join")
async def join_session(slot_id: str):
    session = _get_or_404(slot_id)
    _check_expiry(session)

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
    session = _get_or_404(session_id)

    if session["state"] not in ("COMPLETED", "TERMINATED", "FAILED"):
        return {"status": "not_ready"}

    report = session.get("report", {"status": session["state"]})

    # Inject PDF download URL if the file exists
    pdf_path = session.get("transcript_pdf_path", "")
    if pdf_path and Path(pdf_path).exists():
        report["transcript_pdf_url"] = f"/api/report/{session_id}/transcript.pdf"

    # Inject recording URL endpoint if recording is available
    if session.get("ogg_path"):
        report["recording_url_endpoint"] = f"/api/report/{session_id}/recording-url"

    return report


@router.get("/report/{session_id}/recording-url", dependencies=[Depends(require_secret)])
async def get_recording_url(session_id: str):
    """
    Generate a short-lived presigned URL for the OGG recording stored in Cloudflare R2.
    URL is valid for 1 hour. HR can use it to stream or download the recording directly
    from R2 without going through this server.
    """
    session = _get_or_404(session_id)

    if not session.get("ogg_path"):
        raise HTTPException(status_code=404, detail="No recording available for this session")

    from app.services.r2_service import generate_recording_url
    url = generate_recording_url(session_id)

    if not url:
        raise HTTPException(
            status_code=503,
            detail="Recording storage not configured (R2 credentials missing)"
        )

    return {
        "session_id": session_id,
        "download_url": url,
        "expires_in_seconds": 3600,
        "format": "audio/ogg",
        "candidate_name": session.get("candidate_name"),
    }


@router.get("/report/{session_id}/transcript.pdf", dependencies=[Depends(require_secret)])
async def download_transcript_pdf(session_id: str):
    """Download the interview transcript as a formatted PDF."""
    session = _get_or_404(session_id)

    pdf_path_str = session.get("transcript_pdf_path", "")
    if not pdf_path_str:
        raise HTTPException(status_code=404, detail="Transcript PDF not yet generated")

    pdf_path = Path(pdf_path_str)
    if not pdf_path.exists():
        raise HTTPException(status_code=404, detail="Transcript PDF file not found on disk")

    safe_name = session.get("candidate_name", "candidate").replace(" ", "_")
    return FileResponse(
        path=str(pdf_path),
        media_type="application/pdf",
        filename=f"interview_transcript_{safe_name}.pdf",
    )


# ── helpers ───────────────────────────────────────────────────────────────────

def _get_or_404(session_id: str) -> dict[str, Any]:
    session = sessions.get(session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Invalid session link")
    return session


def _check_expiry(session: dict[str, Any]) -> None:
    expiry_str = session.get("expiry_time", "")
    if not expiry_str:
        return
    try:
        expiry = datetime.fromisoformat(expiry_str.replace("Z", "+00:00"))
        if expiry.tzinfo is None:
            expiry = expiry.replace(tzinfo=timezone.utc)
        if datetime.now(timezone.utc) > expiry:
            raise HTTPException(status_code=403, detail="This interview link has expired")
    except ValueError:
        pass


# ── DEV ONLY — remove before production ───────────────────────────────────────

_MOCK_HISTORY = [
    {"speaker": "ai",        "text": "Hi, I'm Alex! Great to meet you. Let's start — can you tell me a bit about yourself?", "timestamp": None, "question_number": 0},
    {"speaker": "candidate", "text": "Sure! I've been a backend engineer for five years, mostly Python and FastAPI. I've built REST APIs, worked with PostgreSQL, and recently got into async systems.", "timestamp": None, "question_number": 1},
    {"speaker": "ai",        "text": "Nice. Walk me through a time you designed a system that needed to scale.", "timestamp": None, "question_number": 1},
    {"speaker": "candidate", "text": "We had a webhook ingestion service that was hitting 10k events per second at peak. I broke it into an async consumer using Redis Streams, fan-out workers, and a dead-letter queue for retries. Throughput went from 2k to 15k per second.", "timestamp": None, "question_number": 2},
    {"speaker": "ai",        "text": "Good. How do you approach database migrations in a production environment?", "timestamp": None, "question_number": 2},
    {"speaker": "candidate", "text": "I don't really know much about that honestly.", "timestamp": None, "question_number": 3},
    {"speaker": "ai",        "text": "No worries — let's move on. What's your approach to API versioning?", "timestamp": None, "question_number": 3},
    {"speaker": "candidate", "text": "I prefer URL path versioning — /v1/, /v2/ — because it's explicit. We keep deprecated versions alive for one release cycle with deprecation headers so clients have time to migrate.", "timestamp": None, "question_number": 4},
]


@router.post("/dev/trigger-scoring/{session_id}", dependencies=[Depends(require_secret)])
async def dev_trigger_scoring(session_id: str):
    """
    DEV ONLY — injects mock transcript if session has no history,
    runs GPT-4o scoring, returns the full Area 10 report.
    Remove this endpoint before production.
    """
    session = _get_or_404(session_id)

    # Inject mock data if nothing has been recorded yet
    if not session.get("conversation_history"):
        now = datetime.now(timezone.utc).isoformat()
        session["started_at"] = session["started_at"] or now
        history = []
        for entry in _MOCK_HISTORY:
            history.append({**entry, "timestamp": now})
        session["conversation_history"] = history
        session["questions_asked"] = 4

    try:
        session["state"] = "COMPLETING"          # set before scoring so status is correct
        report = await scoring_service.score_session(session)
        session["state"] = "COMPLETED"
        session["report"] = report
        return report
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Scoring failed: {exc}")
