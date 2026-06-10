"""
Post-session worker.

InterviewOS no longer scores interviews — that's owned by a separate scoring
service. This worker's job is just:
  1. Load identity frames captured during proctoring (base64 JPEGs).
  2. Confirm/locate the OGG recording (if egress was enabled).
  3. Mark the session COMPLETED.
  4. Push the result (OGG + conversation_history transcript + proctoring +
     identity frames) to the HR/middle-layer's `callback_url`.

Cleanup of /tmp and the R2 recording happens later, when the middle layer
calls POST /api/session/{session_id}/acknowledge (see routers/session.py).
"""

import base64
import logging
from pathlib import Path

from app.session_store import sessions, persist
from app.services import recording_service

logger = logging.getLogger("interviewos.post_session")

TMP_BASE = Path("/tmp/interviewos")


async def run_post_session(session_id: str) -> None:
    # Try in-memory first, fall back to disk
    from app.session_store import load_all
    session = sessions.get(session_id)
    if not session:
        all_sessions = load_all()
        session = all_sessions.get(session_id)
    if not session:
        return

    logger.info(f"[post_session] starting — {session_id}")

    # 1. Load identity frames from disk into session for the callback
    session["frames_b64"] = _load_frames(session)

    # 2. Locate the OGG recording (if egress was enabled)
    ogg_path = Path(session.get("ogg_path", "")) if session.get("ogg_path") else None
    if not ogg_path or not ogg_path.exists():
        ogg_path = TMP_BASE / session_id / "audio.ogg"

    has_recording = ogg_path.exists() and ogg_path.stat().st_size > 0
    session["recording_available"] = has_recording
    if has_recording:
        logger.info(f"[post_session] recording found ({ogg_path.stat().st_size} bytes)")
    else:
        logger.info("[post_session] no recording found — proceeding with transcript only")

    # 3. Mark complete
    if session.get("state") in ("COMPLETING", "IN_PROGRESS"):
        session["state"] = "COMPLETED"
    persist(session_id, session)
    logger.info(f"[post_session] done — {session_id} → {session['state']}")

    # 4. Push results to the HR/middle-layer module
    await recording_service.send_recording_to_hr(session_id, session, ogg_path if has_recording else None)


# ─── Helpers ──────────────────────────────────────────────────────────────────

def _load_frames(session: dict) -> list[dict]:
    """Read JPEG frame files from disk and base64-encode them."""
    result = []
    for meta in session.get("frames", []):
        path = Path(meta.get("path", ""))
        if not path.exists():
            continue
        try:
            result.append({
                "timestamp": meta.get("timestamp", ""),
                "reason":    meta.get("reason", "periodic"),
                "image_b64": base64.b64encode(path.read_bytes()).decode(),
            })
        except Exception as exc:
            logger.error(f"[post_session] frame read error {path}: {exc}")
    return result
