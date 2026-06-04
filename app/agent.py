"""
InterviewOS LiveKit Agent (livekit-agents v1.x)
Handles the voice pipeline: OpenAI Whisper STT → GPT-4o LLM → OpenAI TTS
Run with: python -m app.agent dev
"""

import asyncio
import logging
from datetime import datetime, timezone

from livekit.agents import (
    Agent,
    AgentSession,
    AutoSubscribe,
    JobContext,
    JobProcess,
    RoomInputOptions,
    WorkerOptions,
    cli,
)
from livekit.plugins import openai, silero

from app.config import OPENAI_API_KEY, EGRESS_ENABLED
from app.session_store import sessions, load_all, persist
from app.services.livekit_service import start_audio_egress, stop_egress

logger = logging.getLogger("interviewos.agent")

# Phrases that indicate the interview is ending
_GOODBYE_PHRASES = [
    "end of our interview",
    "brings us to the end",
    "thank you so much",
    "great speaking with you",
]


def prewarm(proc: JobProcess):
    """Load Silero VAD model once at startup (cached across jobs)."""
    proc.userdata["vad"] = silero.VAD.load()


def _build_system_prompt(session: dict) -> str:
    return f"""\
You are a professional AI interviewer named Alex conducting a structured
job interview on behalf of a company.

CANDIDATE INFORMATION:
Name: {session['candidate_name']}
Position applied for: {session['job_title']}

JOB DESCRIPTION:
{session['jd']}

CANDIDATE'S CV:
{session['cv']}

WRITTEN TEST (candidate completed this before the interview):
{session.get('written_test') or 'Not provided'}

INTERVIEW RULES:
- Ask between 6 and 8 questions total
- Start with a brief warm introduction on your first turn
- Ask questions relevant to the JD and the candidate's actual experience
- Keep your responses concise — you are speaking out loud, not writing
- Do not repeat a question already asked
- Do not mention that you are an AI unless directly asked
- If directly asked, say: "I'm Alex, your interviewer today"
- Listen carefully to each answer before asking the next question

STRUGGLE DETECTION:
If a candidate's answer is very short, says "I don't know", or seems confused:
  1. First: rephrase the question in simpler terms
  2. Second: narrow it down ("Just focus on one aspect...")
  3. Third: say "No worries, let's move on" and proceed

ENDING THE INTERVIEW:
IMPORTANT: Only end the interview after 6-8 questions have been answered.
NEVER end on the first or second response.
When complete, thank the candidate warmly and say:
"That brings us to the end of our interview today. Thank you so much
{session['candidate_name']}, it was great speaking with you."
"""


async def entrypoint(ctx: JobContext):
    """Called when the agent is assigned to a LiveKit room."""
    room_name = ctx.room.name
    logger.info(f"[Agent] Joining room: {room_name}")

    # Find the matching session — read from shared file (agent is separate process)
    session = None
    session_id = None
    all_sessions = load_all()
    for sid, s in all_sessions.items():
        if s.get("livekit_room") == room_name:
            session = s
            session_id = sid
            break

    if not session:
        logger.error(f"[Agent] No session found for room: {room_name}")
        return

    logger.info(f"[Agent] Found session {session_id} for room {room_name}")

    # Connect to room (audio only — agent doesn't need video)
    await ctx.connect(auto_subscribe=AutoSubscribe.AUDIO_ONLY)

    # Start Egress recording before candidate joins (captures full session)
    if EGRESS_ENABLED:
        try:
            egress_id = await start_audio_egress(room_name, session_id)
            session["egress_id"] = egress_id
            session["recording_available"] = True
            persist(session_id, session)
            logger.info(f"[Agent] Egress started: {egress_id}")
        except Exception as e:
            logger.error(f"[Agent] Egress start failed: {e}")
            session["recording_available"] = False

    # Wait for the candidate participant
    participant = await ctx.wait_for_participant()
    logger.info(f"[Agent] Candidate joined: {participant.identity}")

    session["state"] = "IN_PROGRESS"
    session["started_at"] = datetime.now(timezone.utc).isoformat()
    persist(session_id, session)

    # Build the interview agent with OpenAI pipeline
    interview_agent = Agent(
        instructions=_build_system_prompt(session),
    )

    # Create the voice session
    agent_session = AgentSession(
        vad=ctx.proc.userdata["vad"],
        stt=openai.STT(
            model="whisper-1",
            api_key=OPENAI_API_KEY,
        ),
        llm=openai.LLM(
            model="gpt-4o",
            api_key=OPENAI_API_KEY,
        ),
        tts=openai.TTS(
            model="tts-1",
            voice="alloy",
            api_key=OPENAI_API_KEY,
        ),
    )

    # ── Event: candidate finished speaking ────────────────────────────────────

    @agent_session.on("user_input_transcribed")
    def on_user_speech(ev):
        # Only save final transcripts, not interim partials
        if not getattr(ev, "is_final", True):
            return
        text = getattr(ev, "transcript", "") or ""
        if not text.strip():
            return

        logger.info(f"[Agent] Candidate said: {text[:80]}")
        session.setdefault("conversation_history", []).append({
            "speaker": "candidate",
            "text": text.strip(),
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "question_number": session.get("questions_asked", 0),
        })
        session["questions_asked"] = session.get("questions_asked", 0) + 1
        session["last_activity"] = datetime.now(timezone.utc).isoformat()
        persist(session_id, session)  # ← persists candidate answer to disk

        # Send transcript display to frontend via LiveKit data channel
        import json as _json
        payload = _json.dumps({
            "type": "transcript",
            "data": {"speaker": "candidate", "text": text.strip()},
        }).encode()
        asyncio.create_task(
            ctx.room.local_participant.publish_data(payload, reliable=True)
        )

    # ── Event: Alex finished speaking ─────────────────────────────────────────

    @agent_session.on("agent_speech_committed")
    def on_agent_speech(ev):
        text = getattr(ev, "transcript", "") or ""
        if not text.strip():
            return

        logger.info(f"[Agent] Alex said: {text[:80]}")
        session.setdefault("conversation_history", []).append({
            "speaker": "ai",
            "text": text.strip(),
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "question_number": session.get("questions_asked", 0),
        })
        persist(session_id, session)

        # Send question text to frontend for display
        import json as _json
        payload = _json.dumps({
            "type": "question",
            "data": {
                "text": text.strip(),
                "question_number": session.get("questions_asked", 0),
                "has_audio": True,
            }
        }).encode()
        asyncio.create_task(
            ctx.room.local_participant.publish_data(payload, reliable=True)
        )

        # Detect interview end from Alex's farewell speech
        text_lower = text.lower()
        is_goodbye = any(phrase in text_lower for phrase in _GOODBYE_PHRASES)
        enough_questions = session.get("questions_asked", 0) >= 6

        if is_goodbye and enough_questions:
            asyncio.create_task(_finish_interview(ctx, session, session_id))

    # ── Start the agent session ────────────────────────────────────────────────

    await agent_session.start(
        agent=interview_agent,
        room=ctx.room,
        room_input_options=RoomInputOptions(
            participant_identity=participant.identity,
        ),
    )

    logger.info(f"[Agent] Session started, sending greeting...")

    # Build greeting text
    greeting = (
        f"Hello {session['candidate_name']}! I'm Alex, your interviewer today. "
        f"Welcome to the {session['job_title']} interview. "
        f"I'll be asking you several questions — please speak clearly and take your time. "
        f"Let's get started."
    )

    # Save greeting to conversation_history BEFORE speaking it
    # (agent_speech_committed doesn't fire for say())
    session.setdefault("conversation_history", []).append({
        "speaker": "ai",
        "text": greeting,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "question_number": 0,
    })
    persist(session_id, session)

    # Disable mic while greeting plays (avoid capturing ambient noise)
    agent_session.input.set_audio_enabled(False)
    await agent_session.say(greeting, allow_interruptions=False)
    agent_session.input.set_audio_enabled(True)

    # Generate the first real interview question
    await agent_session.generate_reply()

    logger.info(f"[Agent] Interview running for session {session_id}")


async def _finish_interview(ctx: JobContext, session: dict, session_id: str):
    """Stop egress and trigger post-session scoring."""
    logger.info(f"[Agent] Interview ending for session {session_id}")

    # Stop egress recording
    egress_id = session.get("egress_id")
    if egress_id and EGRESS_ENABLED:
        try:
            await stop_egress(egress_id)
            logger.info(f"[Agent] Egress stopped: {egress_id}")
        except Exception as e:
            logger.error(f"[Agent] Egress stop failed: {e}")

    session["state"] = "COMPLETING"
    persist(session_id, session)

    # Send interview_end to frontend
    import json as _json
    payload = _json.dumps({
        "type": "interview_end",
        "data": {"message": f"Thank you {session['candidate_name']}, your interview is complete."},
    }).encode()
    await ctx.room.local_participant.publish_data(payload, reliable=True)

    # If no egress, trigger post-session now
    # If egress is enabled, post-session is triggered by the webhook after OGG download
    if not EGRESS_ENABLED:
        from app.workers import post_session
        asyncio.create_task(post_session.run_post_session(session_id))


if __name__ == "__main__":
    cli.run_app(
        WorkerOptions(
            entrypoint_fnc=entrypoint,
            prewarm_fnc=prewarm,
        )
    )
