"""OpenAI TTS — converts text to WAV audio bytes."""

from openai import AsyncOpenAI

from app.config import OPENAI_API_KEY

_client = AsyncOpenAI(api_key=OPENAI_API_KEY)


async def synthesize(text: str) -> bytes:
    if not text.strip():
        return b""
    response = await _client.audio.speech.create(
        model="tts-1",
        voice="nova",
        input=text[:4096],
        response_format="wav",
    )
    return response.content
