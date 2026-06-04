"""
Post-session worker — Phase 5.
Order: transcribe OGG (if available) → score → store report → cleanup /tmp
"""

import asyncio
import base64
import shutil
from datetime import datetime, timezone
from pathlib import Path

from openai import AsyncOpenAI

from app.config import OPENAI_API_KEY, ASSEMBLYAI_ENABLED
from app.services import scoring_service
from app.session_store import sessions, persist

TMP_BASE = Path("/tmp/interviewos")
openai_client = AsyncOpenAI(api_key=OPENAI_API_KEY)


async def run_post_session(session_id: str) -> None:
    # Try in-memory first, fall back to disk
    from app.session_store import load_all
    session = sessions.get(session_id)
    if not session:
        all_sessions = load_all()
        session = all_sessions.get(session_id)
    if not session:
        return

    print(f"[post_session] starting — {session_id}")

    # 1. Load identity frames from disk into session for report
    session["frames_b64"] = _load_frames(session)

    # 2. Transcribe OGG with Whisper (if recording is available)
    ogg_path = Path(session.get("ogg_path", "")) if session.get("ogg_path") else None
    if not ogg_path or not ogg_path.exists():
        # Try default location
        ogg_path = TMP_BASE / session_id / "audio.ogg"

    if ogg_path.exists() and ogg_path.stat().st_size > 0:
        print(f"[post_session] transcribing OGG ({ogg_path.stat().st_size} bytes)...")
        try:
            audio_transcript = await _transcribe_audio(ogg_path)
            session["audio_transcript"] = audio_transcript
            print(f"[post_session] Whisper transcript: {len(audio_transcript)} chars")
        except Exception as exc:
            print(f"[post_session] Whisper transcription failed: {exc}")
            session["audio_transcript"] = None
    else:
        print(f"[post_session] no OGG found, using conversation_history only")
        session["audio_transcript"] = None

    # 2b. AssemblyAI speech analysis (speaking rate, filler words, sentiment)
    if ogg_path.exists() and ASSEMBLYAI_ENABLED:
        try:
            from app.services import assemblyai_service
            speech_metrics = await assemblyai_service.analyze_audio(ogg_path)
            session["speech_metrics"] = speech_metrics
            print(f"[post_session] speech analysis done: "
                  f"{speech_metrics.get('words_per_minute', '?')} wpm, "
                  f"{speech_metrics.get('filler_word_count', 0)} fillers")
        except Exception as exc:
            print(f"[post_session] AssemblyAI analysis failed: {exc}")
            session["speech_metrics"] = None
    else:
        session.setdefault("speech_metrics", None)

    # 3. GPT-4o scoring
    try:
        report = await scoring_service.score_session(session)
        if session.get("state") in ("COMPLETING", "IN_PROGRESS"):
            session["state"] = "COMPLETED"

        # 4. Generate PDF transcript
        try:
            from app.services import pdf_service
            pdf_path = pdf_service.generate_transcript_pdf(session_id, report)
            session["transcript_pdf_path"] = str(pdf_path)
            report["transcript_pdf_url"] = f"/api/report/{session_id}/transcript.pdf"
            print(f"[post_session] PDF generated: {pdf_path}")
        except Exception as pdf_exc:
            print(f"[post_session] PDF generation failed: {pdf_exc}")

        session["report"] = report
        persist(session_id, session)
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
        persist(session_id, session)
        return  # keep /tmp on failure for debugging

    # 4. Cleanup raw files
    _cleanup(session_id)


# ─── Whisper transcription ────────────────────────────────────────────────────

async def _transcribe_audio(ogg_path: Path) -> str:
    """
    Transcribe the OGG recording using OpenAI Whisper.
    Returns the full transcript as plain text.
    """
    with open(ogg_path, "rb") as f:
        response = await openai_client.audio.transcriptions.create(
            model="whisper-1",
            file=(ogg_path.name, f, "audio/ogg"),
            response_format="text",
        )
    return response if isinstance(response, str) else str(response)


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
    """Delete raw /tmp files after they've been processed."""
    session_dir = TMP_BASE / session_id

    # Delete raw PCM (legacy — may not exist anymore)
    for pcm in session_dir.glob("*.pcm"):
        pcm.unlink(missing_ok=True)

    # Delete individual JPEG frames (base64 copies are in the report)
    frames_dir = session_dir / "frames"
    if frames_dir.exists():
        shutil.rmtree(frames_dir)

    # Keep OGG file — it's the permanent recording

    print(f"[post_session] cleanup done — {session_id}")
