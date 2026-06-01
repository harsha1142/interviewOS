"""
Post-session worker — Phase 5.
Order: load frames → FFmpeg audio → scoring → store report → cleanup /tmp
"""

import base64
import shutil
from datetime import datetime, timezone
from pathlib import Path

from app.services import ffmpeg_service, scoring_service
from app.session_store import sessions

TMP_BASE = Path("/tmp/interviewos")


async def run_post_session(session_id: str) -> None:
    session = sessions.get(session_id)
    if not session:
        return

    print(f"[post_session] starting — {session_id}")

    # 1. Load frames from disk into session for scoring_service to embed
    session["frames_b64"] = _load_frames(session)

    # 2. FFmpeg: convert raw PCM → MP3
    mp3_path = await ffmpeg_service.process_audio(session_id)
    if mp3_path:
        print(f"[post_session] audio → {mp3_path.name}")

    # 3. GPT-4o scoring
    try:
        report = await scoring_service.score_session(session)
        if session.get("state") == "COMPLETING":
            session["state"] = "COMPLETED"
        session["report"] = report
        print(f"[post_session] done — {session_id} → {session['state']}")
    except Exception as exc:
        print(f"[post_session] scoring failed — {session_id}: {exc}")
        session["state"] = "FAILED"
        session["report"] = {
            "session_id":   session_id,
            "status":       "failed",
            "candidate_name": session.get("candidate_name", ""),
            "failure_reason": str(exc),
            "questions_completed": session.get("questions_asked", 0),
            "partial_transcript_available": bool(session.get("conversation_history")),
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }
        return  # keep /tmp on failure for debugging

    # 4. Cleanup raw files (frames now in report as base64, PCM converted to MP3)
    _cleanup(session_id)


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
            print(f"[post_session] frame read error {path}: {exc}")
    return result


def _cleanup(session_id: str) -> None:
    """Delete raw /tmp files — frames are in the report, audio converted to MP3."""
    session_dir = TMP_BASE / session_id

    # Delete raw PCM (large; MP3 version kept if it exists)
    pcm = session_dir / "audio.pcm"
    if pcm.exists():
        pcm.unlink()

    # Delete individual JPEG files (base64 copies are now in the report)
    frames_dir = session_dir / "frames"
    if frames_dir.exists():
        shutil.rmtree(frames_dir)

    print(f"[post_session] cleanup done — {session_id}")
