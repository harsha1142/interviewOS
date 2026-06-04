import asyncio
import secrets
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Depends, Header, HTTPException

from app.config import LIVEKIT_URL, VIDEO_APP_SECRET
from app.models.schemas import SessionStartRequest, SessionStartResponse
from app.services import livekit_service, scoring_service
from app.session_store import sessions
from app.workers import post_session

router = APIRouter(prefix="/api")


def require_secret(x_video_app_secret: str = Header(...)):
    if x_video_app_secret != VIDEO_APP_SECRET:
        raise HTTPException(status_code=401, detail="Unauthorized")


@router.get("/health")
async def health():
    return {"status": "healthy"}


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

    try:
        await livekit_service.dispatch_agent(
            room_name=room_name,
            session_metadata={
                "session_id": session_id,
                "candidate_name": payload.candidate_name,
                "job_title": payload.job_role_name,
                "jd": payload.jd_text,
                "cv": payload.resume_text,
                "written_test": payload.written_test or "",
            },
        )
    except Exception as exc:
        print(f"[session/start] agent dispatch failed (non-fatal): {exc}")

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

    if session["state"] in ("CREATED", "WAITING"):
        session["state"] = "IN_PROGRESS"
        session["started_at"] = datetime.now(timezone.utc).isoformat()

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

    return session.get("report", {"status": session["state"]})


# ── Internal: called by the agent when the interview finishes ─────────────────

@router.post("/internal/session/{session_id}/complete", dependencies=[Depends(require_secret)])
async def agent_complete_session(session_id: str, body: dict):
    session = _get_or_404(session_id)

    session["conversation_history"] = body.get("conversation_history", [])
    session["questions_asked"]      = body.get("questions_asked", 0)
    session["warnings"]             = body.get("warnings", [])
    session["state"]                = "COMPLETING"

    asyncio.create_task(post_session.run_post_session(session_id))
    return {"status": "ok"}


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


# ── DEV ONLY — remove before production ──────────────────────────────────────

_MOCK_HISTORY = [
    {"speaker": "ai",        "text": "Hi, I'm Alex! Great to meet you. Let's start — can you tell me a bit about yourself?"},
    {"speaker": "candidate", "text": "Sure! I've been a backend engineer for five years, mostly Python and FastAPI."},
    {"speaker": "ai",        "text": "Walk me through a time you designed a system that needed to scale."},
    {"speaker": "candidate", "text": "We had a webhook ingestion service hitting 10k events per second. I broke it into an async consumer using Redis Streams."},
    {"speaker": "ai",        "text": "How do you approach database migrations in a production environment?"},
    {"speaker": "candidate", "text": "I don't really know much about that honestly."},
    {"speaker": "ai",        "text": "No worries — let's move on. What's your approach to API versioning?"},
    {"speaker": "candidate", "text": "I prefer URL path versioning — /v1/, /v2/ — because it's explicit."},
]


@router.post("/dev/trigger-scoring/{session_id}", dependencies=[Depends(require_secret)])
async def dev_trigger_scoring(session_id: str):
    session = _get_or_404(session_id)

    if not session.get("conversation_history"):
        now = datetime.now(timezone.utc).isoformat()
        session["started_at"] = session["started_at"] or now
        session["conversation_history"] = [{**e, "timestamp": now} for e in _MOCK_HISTORY]
        session["questions_asked"] = 4

    try:
        session["state"] = "COMPLETING"
        report = await scoring_service.score_session(session)
        session["state"] = "COMPLETED"
        session["report"] = report
        return report
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Scoring failed: {exc}")
