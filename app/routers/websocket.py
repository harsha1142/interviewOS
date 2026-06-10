"""
WebSocket router — handles proctoring and UI signals only.
Audio pipeline is now handled by the LiveKit Agent (app/agent.py).
"""

import asyncio
import base64
import json
from datetime import datetime, timezone
from pathlib import Path

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from app.config import EGRESS_ENABLED
from app.session_store import sessions
from app.workers import post_session

router = APIRouter()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


@router.websocket("/ws/{session_id}")
async def websocket_endpoint(websocket: WebSocket, session_id: str):
    session = sessions.get(session_id)
    if not session:
        await websocket.close(code=4004)
        return

    await websocket.accept()
    session["websocket"] = websocket
    session["started_at"] = session.get("started_at") or _now()

    try:
        while True:
            message = await websocket.receive()

            if message.get("type") == "websocket.disconnect":
                break

            if "text" not in message:
                continue

            try:
                data = json.loads(message["text"])
            except json.JSONDecodeError:
                continue

            msg_type = data.get("type")

            if msg_type == "tab_switch":
                await _handle_tab_switch(websocket, session, session_id, data)

            elif msg_type == "face_violation":
                await _handle_face_violation(websocket, session, session_id, data)

            elif msg_type == "frame":
                _handle_frame(session, session_id, data)

            elif msg_type == "disconnect":
                break

    except WebSocketDisconnect:
        pass
    finally:
        session["websocket"] = None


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
        await websocket.send_json({
            "type": "terminate",
            "data": {"reason": f"{reason} — 3rd violation", "warning_count": count},
        })

        egress_id = session.get("egress_id")
        if egress_id and EGRESS_ENABLED:
            # Stop egress — EgressEnded webhook will trigger post_session
            # after the OGG file is downloaded from R2. This ensures scoring
            # always has the full recording even on abrupt termination.
            async def _stop_and_wait():
                try:
                    from app.services import recording_service
                    await recording_service.stop_recording(egress_id)
                except Exception as exc:
                    print(f"[Proctoring] stop_egress failed: {exc}")
                    # Fall back to direct post_session if egress stop fails
                    asyncio.create_task(post_session.run_post_session(session_id))
            asyncio.create_task(_stop_and_wait())
        else:
            # No egress configured — trigger post_session directly
            asyncio.create_task(post_session.run_post_session(session_id))
    else:
        await websocket.send_json({
            "type": "warning",
            "data": {"number": count, "reason": reason},
        })


# ─── Frame capture ────────────────────────────────────────────────────────────

def _handle_frame(session: dict, session_id: str, data: dict) -> None:
    frame_data = data.get("data", {})
    image_b64 = frame_data.get("image_b64", "")
    if not image_b64:
        return

    tmp_dir = Path("/tmp/interviewos") / session_id / "frames"
    tmp_dir.mkdir(parents=True, exist_ok=True)

    frame_num = len(session.get("frames", [])) + 1
    frame_path = tmp_dir / f"frame_{frame_num:03d}.jpg"

    try:
        frame_path.write_bytes(base64.b64decode(image_b64))
    except Exception as exc:
        print(f"[Frame] save error {session_id}: {exc}")
        return

    session.setdefault("frames", []).append({
        "path": str(frame_path),
        "timestamp": frame_data.get("timestamp", _now()),
        "reason": frame_data.get("reason", "periodic"),
    })
