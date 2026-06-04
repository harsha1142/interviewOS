"""
smallest.ai Waves TTS — HTTP synthesis.
Used in Phase 3 (GPT-4o interviewer loop).
"""

import httpx

from app.config import SMALLEST_AI_API_KEY

TTS_URL = "https://waves-api.smallest.ai/api/v1/lightning/get_speech"
DEFAULT_VOICE = "emily"


async def synthesize(text: str, voice_id: str = DEFAULT_VOICE) -> bytes:
    """
    Convert text to speech via smallest.ai Waves Lightning.
    Returns raw WAV audio bytes.
    Smallest.ai has a text length limit (~300 chars), so truncate if needed.
    """
    MAX_CHARS = 200  # Smallest.ai has strict limit, use safety margin
    if len(text) > MAX_CHARS:
        text = text[:MAX_CHARS].rsplit(' ', 1)[0] + '.'
        print(f"[TTS] Text truncated to {len(text)} chars (was longer)")

    async with httpx.AsyncClient(timeout=30.0) as client:
        resp = await client.post(
            TTS_URL,
            headers={"Authorization": f"Bearer {SMALLEST_AI_API_KEY}"},
            json={
                "text": text,
                "voice_id": voice_id,
                "sample_rate": 24000,
                "speed": 1.0,
                "add_wav_header": True,
            },
        )
        resp.raise_for_status()
        return resp.content
