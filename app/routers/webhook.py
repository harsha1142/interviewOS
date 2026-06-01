from fastapi import APIRouter, Request

router = APIRouter(prefix="/webhook")


@router.post("/livekit")
async def livekit_webhook(request: Request):
    # Phase 2+: handle LiveKit room events (participant joined/left, recording ready, etc.)
    return {"ok": True}
