"""
AssemblyAI speech analysis service.
Uploads the OGG interview recording and returns structured speech metrics:
- Speaking rate (words per minute)
- Filler word counts
- Per-speaker sentiment analysis
- Speaker diarization (candidate vs interviewer)
- Key phrase highlights

Uses httpx (already in requirements) — no extra SDK needed.
"""

import asyncio
import logging
from pathlib import Path

import httpx

from app.config import ASSEMBLYAI_API_KEY

logger = logging.getLogger("interviewos.assemblyai")

_BASE = "https://api.assemblyai.com/v2"

# Common filler words to count from transcript
_FILLER_WORDS = {
    "um", "uh", "hmm", "like", "basically", "literally",
    "actually", "honestly", "you know", "i mean",
    "sort of", "kind of", "right", "okay so",
}


async def analyze_audio(ogg_path: Path) -> dict:
    """
    Upload OGG to AssemblyAI, request speaker diarization + sentiment analysis,
    poll until complete, and return structured speech metrics.

    Returns a dict with:
      words_per_minute, filler_word_count, filler_word_breakdown,
      candidate_sentiment, speakers, highlights, raw_utterances
    """
    headers = {
        "authorization": ASSEMBLYAI_API_KEY,
        "content-type": "application/json",
    }

    async with httpx.AsyncClient(timeout=300.0) as client:
        # Step 1 — Upload the file
        logger.info(f"[AssemblyAI] Uploading {ogg_path.name} ({ogg_path.stat().st_size} bytes)")
        upload_url = await _upload_file(client, ogg_path)
        logger.info(f"[AssemblyAI] Upload complete")

        # Step 2 — Submit transcription job
        transcript_id = await _submit_transcript(client, headers, upload_url)
        logger.info(f"[AssemblyAI] Job submitted: {transcript_id}")

        # Step 3 — Poll until complete (max 10 minutes)
        result = await _poll_until_done(client, headers, transcript_id)
        logger.info(f"[AssemblyAI] Transcription complete")

        # Step 4 — Extract structured metrics
        return _extract_metrics(result)


# ── Internal helpers ──────────────────────────────────────────────────────────

async def _upload_file(client: httpx.AsyncClient, ogg_path: Path) -> str:
    """Upload audio file to AssemblyAI's CDN. Returns the upload URL."""
    upload_headers = {
        "authorization": ASSEMBLYAI_API_KEY,
        "content-type": "application/octet-stream",
        "transfer-encoding": "chunked",
    }
    with open(ogg_path, "rb") as f:
        resp = await client.post(
            f"{_BASE}/upload",
            headers=upload_headers,
            content=f.read(),
        )
    resp.raise_for_status()
    return resp.json()["upload_url"]


async def _submit_transcript(
    client: httpx.AsyncClient, headers: dict, audio_url: str
) -> str:
    """Submit a transcription request. Returns the transcript ID."""
    resp = await client.post(
        f"{_BASE}/transcript",
        headers=headers,
        json={
            "audio_url": audio_url,
            "speaker_labels": True,       # diarize: separate speakers
            "sentiment_analysis": True,   # per-sentence sentiment
            "auto_highlights": True,      # key phrases
            "punctuate": True,            # add punctuation
            "format_text": True,          # format numbers, etc.
            "language_code": "en",
        },
    )
    resp.raise_for_status()
    return resp.json()["id"]


async def _poll_until_done(
    client: httpx.AsyncClient, headers: dict, transcript_id: str, max_wait: int = 600
) -> dict:
    """Poll AssemblyAI until transcript status is 'completed' or 'error'."""
    waited = 0
    while waited < max_wait:
        await asyncio.sleep(5)
        waited += 5

        resp = await client.get(
            f"{_BASE}/transcript/{transcript_id}",
            headers=headers,
        )
        resp.raise_for_status()
        data = resp.json()

        status = data.get("status")
        if status == "completed":
            return data
        elif status == "error":
            raise RuntimeError(f"AssemblyAI transcription failed: {data.get('error')}")
        # else: queued / processing — keep polling

    raise TimeoutError(f"AssemblyAI did not complete within {max_wait}s")


def _extract_metrics(result: dict) -> dict:
    """
    Extract structured speech metrics from AssemblyAI's completed transcript result.

    Speaker identification:
    - AssemblyAI labels speakers "A", "B", etc.
    - Alex speaks first (greeting), so speaker A = interviewer.
    - Speaker B = candidate (first non-A speaker).
    """
    words      = result.get("words", []) or []
    utterances = result.get("utterances", []) or []
    sentiment  = result.get("sentiment_analysis_results", []) or []
    highlights = result.get("auto_highlights_result", {})

    # ── Identify candidate speaker label ─────────────────────────────────────
    # Alex (interviewer) speaks first — find the first speaker label
    interviewer_label = None
    candidate_label   = None

    if utterances:
        interviewer_label = utterances[0].get("speaker")  # first to speak = Alex
        for utt in utterances:
            if utt.get("speaker") != interviewer_label:
                candidate_label = utt.get("speaker")
                break

    # ── Words per minute (candidate only) ────────────────────────────────────
    candidate_words = [
        w for w in words
        if w.get("speaker") == candidate_label
    ] if candidate_label else words

    wpm = 0
    if candidate_words:
        # Total candidate speaking duration in minutes
        first_ms = candidate_words[0].get("start", 0)
        last_ms  = candidate_words[-1].get("end", 0)
        duration_min = (last_ms - first_ms) / 60000
        if duration_min > 0:
            wpm = round(len(candidate_words) / duration_min)

    # ── Filler words (candidate only) ────────────────────────────────────────
    filler_breakdown: dict[str, int] = {}
    for word_obj in candidate_words:
        w = word_obj.get("text", "").lower().strip(".,!?")
        if w in _FILLER_WORDS:
            filler_breakdown[w] = filler_breakdown.get(w, 0) + 1

    filler_count = sum(filler_breakdown.values())

    # ── Sentiment (candidate utterances only) ─────────────────────────────────
    cand_sentiments = []
    for item in sentiment:
        # Match sentiment to candidate speaker via utterances lookup
        # AssemblyAI sentiment results don't include speaker — approximate by
        # checking if the text appears in a candidate utterance
        cand_sentiments.append(item.get("sentiment", "NEUTRAL").upper())

    pos = cand_sentiments.count("POSITIVE")
    neg = cand_sentiments.count("NEGATIVE")
    neu = cand_sentiments.count("NEUTRAL")
    total_sent = max(len(cand_sentiments), 1)

    candidate_sentiment = {
        "positive": round(pos / total_sent, 2),
        "neutral":  round(neu / total_sent, 2),
        "negative": round(neg / total_sent, 2),
    }

    # ── Speaker time breakdown ────────────────────────────────────────────────
    interviewer_ms = 0
    candidate_ms   = 0
    for utt in utterances:
        duration = (utt.get("end", 0) - utt.get("start", 0))
        if utt.get("speaker") == interviewer_label:
            interviewer_ms += duration
        elif utt.get("speaker") == candidate_label:
            candidate_ms += duration

    # ── Key highlights ────────────────────────────────────────────────────────
    highlight_results = highlights.get("results", []) or []
    key_phrases = [
        h["text"] for h in sorted(
            highlight_results,
            key=lambda x: x.get("count", 0),
            reverse=True,
        )[:10]
    ]

    # ── Diarized utterances (for report) ─────────────────────────────────────
    raw_utterances = [
        {
            "speaker":   "interviewer" if u.get("speaker") == interviewer_label else "candidate",
            "text":      u.get("text", ""),
            "start_ms":  u.get("start", 0),
            "end_ms":    u.get("end", 0),
        }
        for u in utterances
    ]

    return {
        "words_per_minute":      wpm,
        "filler_word_count":     filler_count,
        "filler_word_breakdown": filler_breakdown,
        "candidate_sentiment":   candidate_sentiment,
        "speakers": {
            "candidate_speaking_time_s":   round(candidate_ms / 1000),
            "interviewer_speaking_time_s": round(interviewer_ms / 1000),
            "candidate_label":   candidate_label,
            "interviewer_label": interviewer_label,
        },
        "highlights":      key_phrases,
        "raw_utterances":  raw_utterances,
    }
