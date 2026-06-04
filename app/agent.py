"""
InterviewOS LiveKit Agent
Handles the voice pipeline: OpenAI Whisper STT → GPT-4o LLM → OpenAI TTS
Runs as a separate worker process alongside the FastAPI server.
"""

import asyncio
import logging
from datetime import datetime, timezone

from livekit import rtc
from livekit.agents import (
    AutoSubscribe,
    JobContext,
    JobProcess,
    WorkerOptions,
    cli,
    llm,
)
from livekit.agents.pipeline import VoicePipelineAgent
from livekit.plugins import openai, silero

from app.config import OPENAI_API_KEY
from app.session_store import sessions

logger = logging.getLogger("interviewos.agent")


def prewarm(proc: JobProcess):
    """Load Silero VAD model once at startup (cached across jobs)."""
    proc.userdata["vad"] = silero.VAD.load()


async def entrypoint(ctx: JobContext):
    """
    Called when the agent is assigned to a LiveKit room.
    Finds the matching session and runs the interview voice pipeline.
    """
    room_name = ctx.room.name
    logger.info(f"[Agent] Joining room: {room_name}")

    # Find the session matching this room
    session = None
    session_id = None
    for sid, s in sessions.items():
        if s.get("livekit_room") == room_name:
            session = s
            session_id = sid
            break

    if not session:
        logger.error(f"[Agent] No session found for room {room_name}")
        return

    # Connect to room, subscribe to audio only
    await ctx.connect(auto_subscribe=AutoSubscribe.AUDIO_ONLY)

    # Wait for candidate to join
    participant = await ctx.wait_for_participant()
    logger.info(f"[Agent] Candidate joined: {participant.identity}")

    # Build the initial system prompt
    system_prompt = _build_system_prompt(session)

    # Set up OpenAI LLM with the interview context
    interview_llm = openai.LLM(
        model="gpt-4o",
        api_key=OPENAI_API_KEY,
    )

    # Initial chat context with system prompt
    initial_ctx = llm.ChatContext().append(
        role="system",
        text=system_prompt,
    )

    # Build voice pipeline: Whisper STT → GPT-4o → OpenAI TTS
    agent = VoicePipelineAgent(
        vad=ctx.proc.userdata["vad"],
        stt=openai.STT(
            model="whisper-1",
            api_key=OPENAI_API_KEY,
        ),
        llm=interview_llm,
        tts=openai.TTS(
            model="tts-1",
            voice="alloy",
            api_key=OPENAI_API_KEY,
        ),
        chat_ctx=initial_ctx,
    )

    # Track conversation for scoring
    @agent.on("user_speech_committed")
    def on_user_speech(msg: llm.ChatMessage):
        text = msg.content if isinstance(msg.content, str) else str(msg.content)
        logger.info(f"[Agent] Candidate said: {text[:80]}")
        session["conversation_history"].append({
            "speaker": "candidate",
            "text": text,
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "question_number": session.get("questions_asked", 0),
        })
        session["questions_asked"] = session.get("questions_asked", 0) + 1
        session["last_activity"] = datetime.now(timezone.utc).isoformat()

    @agent.on("agent_speech_committed")
    def on_agent_speech(msg: llm.ChatMessage):
        text = msg.content if isinstance(msg.content, str) else str(msg.content)
        logger.info(f"[Agent] Alex said: {text[:80]}")
        session["conversation_history"].append({
            "speaker": "ai",
            "text": text,
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "question_number": session.get("questions_asked", 0),
        })

        # Send transcript to frontend via the session websocket (for display)
        ws = session.get("websocket")
        if ws:
            asyncio.create_task(ws.send_json({
                "type": "question",
                "data": {
                    "text": text,
                    "question_number": session.get("questions_asked", 0),
                    "has_audio": True,
                }
            }))

        # Detect interview completion
        if "[INTERVIEW_COMPLETE]" in text and session.get("questions_asked", 0) >= 6:
            session["state"] = "COMPLETING"
            ws = session.get("websocket")
            if ws:
                asyncio.create_task(ws.send_json({
                    "type": "interview_end",
                    "data": {"message": f"Thank you {session['candidate_name']}, your interview is complete."},
                }))
            from app.workers import post_session
            asyncio.create_task(post_session.run_post_session(session_id))

    # Start the agent
    agent.start(ctx.room, participant)
    session["state"] = "IN_PROGRESS"
    session["started_at"] = datetime.now(timezone.utc).isoformat()

    # Say the opening greeting
    await agent.say(
        f"Hello {session['candidate_name']}, I'm Alex, your interviewer today. "
        f"Welcome to the {session['job_title']} interview. "
        f"I'll be asking you a few questions. Take your time and speak clearly. "
        f"Let's begin — can you start by telling me a bit about yourself?",
        allow_interruptions=True,
    )

    logger.info(f"[Agent] Interview started for session {session_id}")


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
When complete, thank the candidate warmly and say exactly:
"That brings us to the end of our interview today. Thank you so much
{session['candidate_name']}, it was great speaking with you."
Then output the token: [INTERVIEW_COMPLETE]
"""


if __name__ == "__main__":
    cli.run_app(
        WorkerOptions(
            entrypoint_fnc=entrypoint,
            prewarm_fnc=prewarm,
        )
    )
