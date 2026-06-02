"""
smallest.ai Atom STT — WebSocket streaming transcription.
Sends raw PCM (int16, mono, 16 kHz) and collects the final transcript.

If the exact endpoint or message format differs from your Atom API docs,
adjust ATOM_WS_URL and the response parsing in _collect_transcript() only.
"""

import asyncio
import json

import websockets

from app.config import SMALLEST_AI_API_KEY

ATOM_WS_URL = "wss://atom.smallest.ai/listen"
CHUNK_BYTES = 8192          # ~256 ms of int16 audio at 16 kHz
RECEIVE_TIMEOUT_S = 30      # max seconds to wait for final transcript


async def transcribe_pcm(pcm_data: bytes, sample_rate: int = 16000) -> str:
    """
    Transcribe raw PCM audio (int16, mono) via smallest.ai Atom.
    Returns the full transcript string (empty string on silence/failure).
    """
    if not pcm_data:
        return ""

    url = (
        f"{ATOM_WS_URL}"
        f"?api_key={SMALLEST_AI_API_KEY}"
        f"&sample_rate={sample_rate}"
        f"&language=en"
        f"&encoding=linear16"
    )

    finals: list[str] = []
    last_partial: str = ""

    async with websockets.connect(url, ping_interval=None) as ws:
        # Stream audio chunks
        for offset in range(0, len(pcm_data), CHUNK_BYTES):
            await ws.send(pcm_data[offset: offset + CHUNK_BYTES])

        # Signal end of audio
        await ws.send(json.dumps({"type": "CloseStream"}))

        # Collect transcript with timeout
        try:
            async with asyncio.timeout(RECEIVE_TIMEOUT_S):
                async for raw in ws:
                    try:
                        msg = json.loads(raw)
                    except json.JSONDecodeError:
                        continue

                    # smallest.ai Atom response fields (adjust if docs differ)
                    text = (
                        msg.get("text")
                        or msg.get("transcript")
                        or msg.get("alternatives", [{}])[0].get("transcript", "")
                    )

                    # Prefer explicit is_final=True; also accept type=="final".
                    # If the API never sends is_final, we fall back to the last
                    # partial received (see below) — this avoids collecting
                    # duplicate intermediate results while still getting output.
                    is_final = (msg.get("is_final") is True) or (
                        msg.get("type") in ("final", "done", "end")
                    )

                    if text:
                        if is_final:
                            finals.append(text.strip())
                        else:
                            last_partial = text.strip()  # rolling best partial

                    # Some APIs send a "done" / "end" / "SessionTerminated" marker
                    if msg.get("type") in ("done", "end", "SessionTerminated"):
                        break

        except (asyncio.TimeoutError, websockets.exceptions.ConnectionClosed):
            pass

    # If no explicit finals arrived (API doesn't send is_final), use the last
    # partial as the best available transcript rather than returning empty.
    result = finals if finals else ([last_partial] if last_partial else [])
    return " ".join(result).strip()
