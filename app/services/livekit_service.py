from livekit import api

from app.config import (
    LIVEKIT_API_KEY, LIVEKIT_API_SECRET, LIVEKIT_API_URL, LIVEKIT_URL,
    R2_ACCESS_KEY_ID, R2_SECRET_ACCESS_KEY, R2_BUCKET_NAME, R2_ENDPOINT,
)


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


async def start_audio_egress(room_name: str, session_id: str) -> str:
    """
    Start OGG audio-only recording for a room via LiveKit Egress.
    Uploads to Cloudflare R2. Returns the egress_id.
    """
    async with api.LiveKitAPI(
        url=LIVEKIT_API_URL,
        api_key=LIVEKIT_API_KEY,
        api_secret=LIVEKIT_API_SECRET,
    ) as lk:
        resp = await lk.egress.start_room_composite_egress(
            api.RoomCompositeEgressRequest(
                room_name=room_name,
                audio_only=True,
                file_outputs=[
                    api.EncodedFileOutput(
                        file_type=api.EncodedFileType.OGG,
                        filepath=f"interviews/{session_id}.ogg",
                        s3=api.S3Upload(
                            access_key=R2_ACCESS_KEY_ID,
                            secret=R2_SECRET_ACCESS_KEY,
                            bucket=R2_BUCKET_NAME,
                            endpoint=R2_ENDPOINT,
                            force_path_style=True,  # required for Cloudflare R2
                        ),
                    )
                ],
            )
        )
        return resp.egress_id


async def stop_egress(egress_id: str) -> None:
    """Stop an active LiveKit Egress recording."""
    async with api.LiveKitAPI(
        url=LIVEKIT_API_URL,
        api_key=LIVEKIT_API_KEY,
        api_secret=LIVEKIT_API_SECRET,
    ) as lk:
        await lk.egress.stop_egress(
            api.StopEgressRequest(egress_id=egress_id)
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
