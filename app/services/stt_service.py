"""
smallest.ai Pulse STT — HTTP REST API for speech-to-text.
Sends raw PCM audio (int16, mono, 16 kHz) and returns the transcript.
"""

import httpx

from app.config import SMALLEST_AI_API_KEY

PULSE_HTTP_URL = "https://api.smallest.ai/waves/v1/pulse/get_text"


async def transcribe_pcm(pcm_data: bytes, sample_rate: int = 16000) -> str:
    """
    Transcribe raw PCM audio (int16, mono) via smallest.ai Pulse HTTP API.
    Returns the full transcript string (empty string on silence/failure).
    """
    if not pcm_data:
        return ""

    headers = {
        "Authorization": f"Bearer {SMALLEST_AI_API_KEY}",
    }

    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.post(
                PULSE_HTTP_URL,
                headers=headers,
                params={"language": "en"},  # Explicitly request English
                content=pcm_data,
            )
            if resp.status_code != 200:
                print(f"[STT] Status {resp.status_code}, Response: {resp.text[:200]}")
            resp.raise_for_status()
            data = resp.json()

            # Pulse API response: extract text field
            text = data.get("text", "").strip()
            return text

    except Exception as exc:
        print(f"[STT error] Pulse API ({len(pcm_data)} bytes): {exc}")
        return ""
