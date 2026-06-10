"""
Recording service — centralizes everything related to capturing, delivering,
and cleaning up the interview's OGG recording.

This consolidates logic that was previously spread across:
  - services/livekit_service.py (egress start/stop primitives — kept, called from here)
  - app/agent.py (egress start/stop call sites)
  - routers/webhook.py (egress-complete download handling)
  - workers/post_session.py (callback delivery)
  - routers/session.py (acknowledge cleanup)

Purely organisational (Change 5) — no behavior change from Changes 1/2/4.
"""

import logging
import shutil
from pathlib import Path

import httpx

from app.config import EGRESS_ENABLED
from app.services import livekit_service
from app.services.r2_service import delete_recording as _r2_delete_recording

logger = logging.getLogger("interviewos.recording")

TMP_BASE = Path("/tmp/interviewos")


# ─── Start / stop egress ───────────────────────────────────────────────────────

async def start_recording(room_name: str, session_id: str) -> str:
    """Start LiveKit room-composite audio egress. Returns the egress_id."""
    return await livekit_service.start_audio_egress(room_name, session_id)


async def stop_recording(egress_id: str) -> None:
    """Stop an active LiveKit egress recording."""
    await livekit_service.stop_egress(egress_id)


# ─── Egress-complete handling (called from routers/webhook.py) ────────────────

async def on_egress_complete(session_id: str, session: dict, download_url: str | None) -> None:
    """
    Download the finished OGG recording from R2 to local /tmp, recording its
    path on the session dict (`session["ogg_path"]`).
    """
    if not download_url:
        logger.warning(f"[recording] no download URL for session {session_id}")
        return

    ogg_dir = TMP_BASE / session_id
    ogg_dir.mkdir(parents=True, exist_ok=True)
    ogg_path = ogg_dir / "audio.ogg"

    await _download_file(download_url, ogg_path)
    logger.info(f"[recording] OGG saved to {ogg_path} ({ogg_path.stat().st_size} bytes)")
    session["ogg_path"] = str(ogg_path)


async def _download_file(url: str, dest: Path) -> None:
    """Download a file from URL to local path."""
    async with httpx.AsyncClient(timeout=120.0, follow_redirects=True) as client:
        async with client.stream("GET", url) as resp:
            resp.raise_for_status()
            with open(dest, "wb") as f:
                async for chunk in resp.aiter_bytes(chunk_size=65536):
                    f.write(chunk)


# ─── Delivery to the HR/middle-layer module (called from workers/post_session.py) ──

async def send_recording_to_hr(session_id: str, session: dict, ogg_path: Path | None) -> None:
    """
    POST the completion payload to session["callback_url"] as
    multipart/form-data: a JSON metadata field plus the OGG recording (if any)
    as field "recording". Authenticated via session["session_token"].
    """
    callback_url = session.get("callback_url")
    if not callback_url:
        logger.info(f"[recording] no callback_url for {session_id} — skipping callback")
        return

    payload = {
        "session_id": session_id,
        "state": session["state"],
        "candidate_name": session.get("candidate_name"),
        "job_title": session.get("job_title"),
        "conversation_history": session.get("conversation_history", []),
        "proctoring": _proctoring_summary(session),
        "identity_frames": session.get("frames_b64", []),
        "recording_available": session.get("recording_available", False),
    }

    headers = {}
    session_token = session.get("session_token")
    if session_token:
        headers["Authorization"] = f"Bearer {session_token}"

    files = None
    file_handle = None
    try:
        data = {"metadata": _to_json(payload)}

        if ogg_path is not None:
            file_handle = open(ogg_path, "rb")
            files = {"recording": (f"{session_id}.ogg", file_handle, "audio/ogg")}

        async with httpx.AsyncClient(timeout=120.0) as client:
            resp = await client.post(callback_url, data=data, files=files, headers=headers)
            resp.raise_for_status()

        logger.info(f"[recording] callback delivered for {session_id} -> {callback_url} ({resp.status_code})")
    except Exception as exc:
        logger.error(f"[recording] callback failed for {session_id} -> {callback_url}: {exc}")
    finally:
        if file_handle:
            file_handle.close()


def _to_json(payload: dict) -> str:
    import json
    return json.dumps(payload, default=str)


def _proctoring_summary(session: dict) -> dict:
    warnings = session.get("warnings", [])
    return {
        "tab_switches": sum(1 for w in warnings if w.get("type") == "tab_switch"),
        "face_violations": sum(1 for w in warnings if str(w.get("type", "")).startswith("face_")),
        "warnings_issued": len(warnings),
        "violation_log": warnings,
    }


# ─── Cleanup after acknowledgment (called from routers/session.py) ────────────

def cleanup_recording(session_id: str) -> None:
    """Delete local /tmp files and the R2 copy of the recording."""
    session_dir = TMP_BASE / session_id
    if session_dir.exists():
        shutil.rmtree(session_dir, ignore_errors=True)

    try:
        _r2_delete_recording(session_id)
    except Exception as exc:
        logger.error(f"[recording] R2 delete failed for {session_id}: {exc}")
