"""
GPT-4o interviewer brain.
Builds the system prompt from session context, maintains conversation history,
detects [INTERVIEW_COMPLETE], and provides a struggle heuristic for scoring.
"""

from openai import AsyncOpenAI

from app.config import OPENAI_API_KEY

client = AsyncOpenAI(api_key=OPENAI_API_KEY)

# Exact prompt from the master plan
_SYSTEM_PROMPT = """\
You are a professional AI interviewer named Alex conducting a structured
job interview on behalf of a company.

CANDIDATE INFORMATION:
Name: {candidate_name}
Position applied for: {job_title}

JOB DESCRIPTION:
{jd}

CANDIDATE'S CV:
{cv}

WRITTEN TEST (candidate completed this before the interview):
{written_test}

INTERVIEW RULES:
- Ask between 6 and 8 questions total (excluding the warm-up)
- Start with a brief, warm introduction (2-3 sentences) on your FIRST response
- Ask questions relevant to the JD and the candidate's actual experience
- If the written test revealed weaknesses, probe those areas
- Keep your responses concise — you are speaking out loud, not writing
- Do not repeat a question already asked
- Do not mention that you are an AI unless directly asked
- If directly asked, say: "I'm Alex, your interviewer today"

STRUGGLE DETECTION:
If a candidate's answer is very short, says "I don't know", or seems
confused, follow this sequence:
  1. First: rephrase the question in simpler terms
  2. Second: narrow it down ("Just focus on one aspect...")
  3. Third: say "No worries, let's move on" and proceed to next question

ENDING THE INTERVIEW:
IMPORTANT: Only include the [INTERVIEW_COMPLETE] token when the candidate
has answered 6-8 questions. NEVER include it on your first response.

When the interview is truly complete (after 6-8 questions answered), say:
"That brings us to the end of our interview today. Thank you so much
{candidate_name}, it was great speaking with you."
Then output the token: [INTERVIEW_COMPLETE]\
"""

_STRUGGLE_PHRASES = frozenset([
    "i don't know", "i dont know", "not sure", "no idea",
    "i'm not sure", "i am not sure", "unsure", "i have no idea",
    "can't answer", "cannot answer", "no clue",
])


def _build_messages(session: dict) -> list[dict]:
    system = _SYSTEM_PROMPT.format(
        candidate_name=session["candidate_name"],
        job_title=session["job_title"],
        jd=session["jd"],
        cv=session["cv"],
        written_test=session["written_test"] or "Not provided",
    )
    messages = [{"role": "system", "content": system}]
    for entry in session["conversation_history"]:
        role = "assistant" if entry["speaker"] == "ai" else "user"
        messages.append({"role": role, "content": entry["text"]})
    return messages


async def get_next_message(session: dict) -> tuple[str, bool]:
    """
    Ask GPT-4o for the next interviewer turn.
    Returns (clean_text, is_interview_complete).
    """
    messages = _build_messages(session)

    response = await client.chat.completions.create(
        model="gpt-4o",
        messages=messages,
        temperature=0.7,
        max_tokens=300,
    )

    raw = response.choices[0].message.content.strip()
    is_complete = "[INTERVIEW_COMPLETE]" in raw
    clean = raw.replace("[INTERVIEW_COMPLETE]", "").strip()
    return clean, is_complete


_SENTINEL_TEXTS = frozenset([
    "[no speech detected]",
    "[time limit reached — no answer submitted]",
])


def is_struggling(transcript: str) -> bool:
    """
    Heuristic: flag answers that are too short or contain known struggle phrases.
    Used to populate struggle_log entries for Phase 4 scoring.
    """
    text = transcript.lower().strip()
    if text in _SENTINEL_TEXTS:
        return False  # STT/timeout failure, not a struggling response
    if len(text.split()) < 8:
        return True
    return any(phrase in text for phrase in _STRUGGLE_PHRASES)
