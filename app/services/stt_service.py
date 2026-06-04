"""OpenAI Whisper STT — converts raw PCM audio to transcript."""

import io
import struct
import wave

from openai import AsyncOpenAI

from app.config import OPENAI_API_KEY

_client = AsyncOpenAI(api_key=OPENAI_API_KEY)


def _pcm_to_wav(pcm_data: bytes, sample_rate: int = 16000) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)  # 16-bit
        wf.setframerate(sample_rate)
        wf.writeframes(pcm_data)
    return buf.getvalue()


async def transcribe_pcm(pcm_data: bytes, sample_rate: int = 16000) -> str:
    if not pcm_data:
        return ""
    wav_bytes = _pcm_to_wav(pcm_data, sample_rate)
    audio_file = io.BytesIO(wav_bytes)
    audio_file.name = "audio.wav"
    result = await _client.audio.transcriptions.create(
        model="whisper-1",
        file=audio_file,
        language="en",
    )
    return result.text.strip()
