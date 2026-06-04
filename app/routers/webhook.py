"""
LiveKit webhook handler.
Receives EgressEnded events → downloads OGG from Cloudflare R2 → triggers post-session scoring.
"""

import asyncio
import logging
from pathlib import Path

import httpx
from fastapi import APIRouter, Request, HTTPException
from livekit.api import WebhookReceiver

from app.config import LIVEKIT_API_KEY, LIVEKIT_API_SECRET
from app.session_store import sessions, load_all
from app.workers import post_session

router = APIRouter(prefix="/webhook")
logger = logging.getLogger("interviewos.webhook")

TMP_BASE = Path("/tmp/interviewos")


@router.post("/livekit")
async def livekit_webhook(request: Request):
    """
    Receives LiveKit webhook events.
    On EgressEnded: downloads the OGG recording and triggers post-session scoring.
    """
    body = await request.body()
    auth_header = request.headers.get("Authorization", "")

    # Verify webhook signature using LiveKit SDK
    try:
        receiver = WebhookReceiver(
            api_key=LIVEKIT_API_KEY,
            api_secret=LIVEKIT_API_SECRET,
        )
        event = receiver.receive(body.decode(), auth_header)
    except Exception as e:
        logger.warning(f"[Webhook] Invalid signature: {e}")
        raise HTTPException(status_code=401, detail="Invalid webhook signature")

    # Handle EgressEnded event
    if event.HasField("egress_ended"):
        egress_info = event.egress_ended
        logger.info(f"[Webhook] EgressEnded: {egress_info.egress_id}, status: {egress_info.status}")

        asyncio.create_task(_handle_egress_ended(egress_info))

    return {"ok": True}


async def _handle_egress_ended(egress_info) -> None:
    """Download the OGG file and trigger post-session scoring."""
    try:
        # Extract session_id from filepath: "interviews/{session_id}.ogg"
        file_results = egress_info.file_results
        if not file_results:
            logger.error("[Webhook] No file results in egress_ended event")
            return

        file_result = file_results[0]
        filename = file_result.filename  # e.g. "interviews/abc123.ogg"
        download_url = file_result.download_url

        # Parse session_id from filename
        # filename format: "interviews/{session_id}.ogg"
        parts = filename.replace("\\", "/").split("/")
        session_id = parts[-1].replace(".ogg", "")

        logger.info(f"[Webhook] Downloading OGG for session: {session_id}")

        # Find session
        session = sessions.get(session_id)
        if not session:
            # Try loading from disk (agent process may have written it)
            all_sessions = load_all()
            session = all_sessions.get(session_id)

        if not session:
            logger.error(f"[Webhook] Session not found: {session_id}")
            return

        # Download OGG to local disk
        ogg_dir = TMP_BASE / session_id
        ogg_dir.mkdir(parents=True, exist_ok=True)
        ogg_path = ogg_dir / "audio.ogg"

        if download_url:
            await _download_file(download_url, ogg_path)
            logger.info(f"[Webhook] OGG saved to {ogg_path} ({ogg_path.stat().st_size} bytes)")
            session["ogg_path"] = str(ogg_path)
        else:
            logger.warning(f"[Webhook] No download URL for session {session_id}")

        # Trigger post-session scoring
        asyncio.create_task(post_session.run_post_session(session_id))

    except Exception as e:
        logger.error(f"[Webhook] Error handling egress_ended: {e}")


async def _download_file(url: str, dest: Path) -> None:
    """Download a file from URL to local path."""
    async with httpx.AsyncClient(timeout=120.0, follow_redirects=True) as client:
        async with client.stream("GET", url) as resp:
            resp.raise_for_status()
            with open(dest, "wb") as f:
                async for chunk in resp.aiter_bytes(chunk_size=65536):
                    f.write(chunk)
