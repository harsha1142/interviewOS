"""
FFmpeg service — Phase 5.
Converts raw PCM audio recorded during the interview to MP3.
Input:  /tmp/interviewos/{session_id}/audio.pcm  (int16, 16 kHz, mono)
Output: /tmp/interviewos/{session_id}/audio.mp3
"""

import asyncio
from pathlib import Path

TMP_BASE = Path("/tmp/interviewos")


async def process_audio(session_id: str) -> Path | None:
    """
    Convert the session's raw PCM file to MP3 using FFmpeg.
    Returns the MP3 path on success, None if no audio or conversion fails.
    """
    session_dir = TMP_BASE / session_id
    pcm_path    = session_dir / "audio.pcm"
    mp3_path    = session_dir / "audio.mp3"

    if not pcm_path.exists() or pcm_path.stat().st_size == 0:
        return None

    cmd = [
        "ffmpeg", "-y",
        "-f",  "s16le",          # raw signed 16-bit little-endian PCM
        "-ar", "16000",          # sample rate (matches AudioContext capture)
        "-ac", "1",              # mono
        "-i",  str(pcm_path),
        "-codec:a", "libmp3lame",
        "-qscale:a", "2",        # VBR ~190 kbps — good quality, small file
        str(mp3_path),
    ]

    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.PIPE,
    )
    _, stderr = await proc.communicate()

    if proc.returncode == 0 and mp3_path.exists():
        return mp3_path

    print(f"[FFmpeg] conversion failed for {session_id}: {stderr.decode()[-200:]}")
    return None
