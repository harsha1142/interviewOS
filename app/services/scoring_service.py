"""
GPT-4o scoring engine — Phase 4.
Uses the exact prompt from the master plan (Area 9).
Scores ONLY interview responses — never CV or resume.
"""

import json
from datetime import datetime, timezone

from openai import AsyncOpenAI

from app.config import OPENAI_API_KEY

client = AsyncOpenAI(api_key=OPENAI_API_KEY)

# Exact prompt from the master plan
_SCORING_PROMPT = """\
You are evaluating a candidate's live interview performance.
Score ONLY based on what was said during this interview.
Do not factor in the candidate's CV, resume, or background.

JOB DESCRIPTION (use only to judge answer relevance):
{jd_text}

INTERVIEW TRANSCRIPT:
{full_transcript}

SPEECH METRICS (measured from audio recording — use these for fluency, confidence, stress scores):
{speech_metrics_section}

Return ONLY a valid JSON object. No explanation, no markdown.

{{
  "fluency_score": <0-100>,
  "confidence_score": <0-100>,
  "confidence_label": <"Low"|"Medium"|"High">,
  "stress_level": <"Low"|"Medium"|"High">,
  "engagement_level": <"Low"|"Medium"|"High">,
  "confusion_flags": [{{"timestamp": "...", "quote": "..."}}],
  "answer_relevance": {{"q1": <0-10>, "q2": <0-10>}},
  "answer_depth": <"Shallow"|"Moderate"|"Deep">,
  "coherence_score": <0-100>,
  "skepticism_flags": [{{"timestamp": "...", "quote": "..."}}],
  "struggle_log": [{{"question_number": <n>, "tier_reached": <1|2|3>}}],
  "summary": "<3-4 sentence summary based on interview responses only>",
  "overall_recommendation": <"Proceed"|"Review"|"Reject">,
  "recommendation_reason": "<one sentence based on interview performance only>"
}}\
"""


async def score_session(session: dict) -> dict:
    """
    Run GPT-4o scoring on a session's transcript.
    Uses Whisper audio transcript if available, falls back to conversation_history.
    Returns the complete Area 10 report dict.
    """
    # Prefer Whisper audio transcript (more complete), fall back to conversation_history
    audio_transcript = session.get("audio_transcript")
    if audio_transcript:
        transcript_text = (
            f"[Full interview audio transcript from Whisper]:\n{audio_transcript}\n\n"
            f"[Turn-by-turn conversation log]:\n{_format_transcript_for_prompt(session)}"
        )
    else:
        transcript_text = _format_transcript_for_prompt(session)

    # Build speech metrics section for prompt
    metrics = session.get("speech_metrics")
    if metrics:
        sentiment = metrics.get("candidate_sentiment", {})
        speakers  = metrics.get("speakers", {})
        fillers   = metrics.get("filler_word_breakdown", {})
        speech_metrics_section = (
            f"- Speaking rate: {metrics.get('words_per_minute', 'N/A')} words/min "
            f"(fluent range: 120-180 wpm)\n"
            f"- Filler words: {metrics.get('filler_word_count', 0)} total "
            f"({', '.join(f'{k}:{v}' for k,v in fillers.items()) or 'none detected'})\n"
            f"- Candidate sentiment: "
            f"{round(sentiment.get('positive',0)*100)}% positive, "
            f"{round(sentiment.get('neutral',0)*100)}% neutral, "
            f"{round(sentiment.get('negative',0)*100)}% negative\n"
            f"- Candidate speaking time: {speakers.get('candidate_speaking_time_s', 'N/A')}s "
            f"vs interviewer: {speakers.get('interviewer_speaking_time_s', 'N/A')}s\n"
            f"- Key phrases mentioned: {', '.join(metrics.get('highlights', [])) or 'none'}"
        )
    else:
        speech_metrics_section = (
            "Not available — no audio recording or analysis failed. "
            "Estimate fluency, confidence, and stress from transcript text only."
        )

    prompt = _SCORING_PROMPT.format(
        jd_text=session["jd"],
        full_transcript=transcript_text or "(no transcript available)",
        speech_metrics_section=speech_metrics_section,
    )

    response = await client.chat.completions.create(
        model="gpt-4o",
        messages=[{"role": "user", "content": prompt}],
        temperature=0,          # deterministic scoring
        max_tokens=1500,
        response_format={"type": "json_object"},
    )

    raw = response.choices[0].message.content
    scores = json.loads(raw)

    return _build_report(session, scores)


# ─── Transcript formatter ─────────────────────────────────────────────────────

def _format_transcript_for_prompt(session: dict) -> str:
    started_at = session.get("started_at")
    lines = []
    for entry in session.get("conversation_history", []):
        if entry.get("timed_out"):
            continue
        speaker = "Alex (Interviewer)" if entry["speaker"] == "ai" else "Candidate"
        ts = _relative_ts(started_at, entry.get("timestamp", ""))
        lines.append(f"[{ts}] {speaker}: {entry['text']}")
    return "\n".join(lines)


def _relative_ts(started_at: str | None, timestamp: str) -> str:
    if not started_at or not timestamp:
        return "00:00:00"
    try:
        start = datetime.fromisoformat(started_at)
        event = datetime.fromisoformat(timestamp)
        if start.tzinfo is None:
            start = start.replace(tzinfo=timezone.utc)
        if event.tzinfo is None:
            event = event.replace(tzinfo=timezone.utc)
        delta = max(0, int((event - start).total_seconds()))
        h, rem = divmod(delta, 3600)
        m, s = divmod(rem, 60)
        return f"{h:02d}:{m:02d}:{s:02d}"
    except (ValueError, TypeError):
        return "00:00:00"


# ─── Area 10 report builder ───────────────────────────────────────────────────

def _build_report(session: dict, scores: dict) -> dict:
    raw_state = session.get("state", "COMPLETED")
    state = "COMPLETED" if raw_state == "COMPLETING" else raw_state
    started_at = session.get("started_at")

    # Elapsed duration
    duration_seconds: int | None = None
    if started_at:
        try:
            start = datetime.fromisoformat(started_at)
            if start.tzinfo is None:
                start = start.replace(tzinfo=timezone.utc)
            duration_seconds = int((datetime.now(timezone.utc) - start).total_seconds())
        except (ValueError, TypeError):
            pass

    # Clean transcript for the report
    transcript = [
        {
            "speaker": e["speaker"],
            "text": e["text"],
            "timestamp": _relative_ts(started_at, e.get("timestamp", "")),
        }
        for e in session.get("conversation_history", [])
        if not e.get("timed_out")
    ]

    # Proctoring summary
    warnings = session.get("warnings", [])
    tab_switches   = sum(1 for w in warnings if w.get("type") == "tab_switch")
    face_violations = sum(1 for w in warnings if "face_" in w.get("type", ""))

    violation_log = [
        {
            "type": w.get("type", "unknown"),
            "timestamp": w.get("timestamp", ""),
            "warning_number": i + 1,
        }
        for i, w in enumerate(warnings)
    ]

    # Termination details
    is_terminated = state == "TERMINATED"
    termination: dict = {"terminated": False, "reason": None}
    if is_terminated and warnings:
        last = warnings[-1]
        termination = {
            "terminated": True,
            "reason": last.get("type", "unknown"),
            "timestamp": last.get("timestamp", ""),
            "partial_scores_available": True,
        }

    return {
        "session_id":        session["session_id"],
        "status":            state.lower(),
        "candidate_name":    session["candidate_name"],
        "job_title":         session["job_title"],
        "interview_date":    datetime.now(timezone.utc).date().isoformat(),
        "duration_seconds":  duration_seconds,
        "questions_completed": session.get("questions_asked", 0),

        "transcript":  transcript,
        "scores":      scores,

        "proctoring": {
            "tab_switches":    tab_switches,
            "face_violations": face_violations,
            "warnings_issued": len(warnings),
            "violation_log":   violation_log,
        },

        "termination": termination,

        # Frames loaded from disk by post_session before scoring runs
        "identity_frames":    session.get("frames_b64", []),
        "recording_available": bool(session.get("ogg_path")),
        "recording_path":      session.get("ogg_path"),
        "audio_transcript":    session.get("audio_transcript"),  # raw Whisper output
        "speech_metrics":      session.get("speech_metrics"),    # AssemblyAI analysis
    }
