import json

from livekit import api

from app.config import LIVEKIT_API_KEY, LIVEKIT_API_SECRET, LIVEKIT_API_URL, LIVEKIT_URL


async def create_room(room_name: str) -> None:
    async with api.LiveKitAPI(
        url=LIVEKIT_API_URL,
        api_key=LIVEKIT_API_KEY,
        api_secret=LIVEKIT_API_SECRET,
    ) as lk:
        await lk.room.create_room(
            api.CreateRoomRequest(
                name=room_name,
                empty_timeout=300,   # delete empty room after 5 min
                max_participants=5,  # candidate + AI agent + buffer
            )
        )


async def dispatch_agent(room_name: str, session_metadata: dict) -> None:
    async with api.LiveKitAPI(
        url=LIVEKIT_API_URL,
        api_key=LIVEKIT_API_KEY,
        api_secret=LIVEKIT_API_SECRET,
    ) as lk:
        await lk.agent_dispatch.create_dispatch(
            api.CreateAgentDispatchRequest(
                agent_name="interviewos-agent",
                room=room_name,
                metadata=json.dumps(session_metadata),
            )
        )


def generate_candidate_token(room_name: str, candidate_name: str, session_id: str) -> str:
    token = (
        api.AccessToken(LIVEKIT_API_KEY, LIVEKIT_API_SECRET)
        .with_identity(f"candidate_{session_id[:8]}")
        .with_name(candidate_name)
        .with_grants(
            api.VideoGrants(
                room_join=True,
                room=room_name,
                can_publish=True,
                can_subscribe=True,
            )
        )
    )
    return token.to_jwt()
