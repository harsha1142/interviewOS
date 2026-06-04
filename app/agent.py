"""
InterviewOS LiveKit Agent — livekit-agents 1.x
OpenAI Whisper STT + silero VAD + GPT-4o-mini LLM + OpenAI TTS
"""

import asyncio
import json
import logging
import os

import httpx
from livekit import rtc
from livekit.agents import (
    Agent,
    AgentSession,
    AutoSubscribe,
    JobContext,
    WorkerOptions,
    cli,
)
from livekit.agents.voice.events import (
    AgentStateChangedEvent,
    ConversationItemAddedEvent,
)
from livekit.agents.voice.transcription.text_transforms import replace as tts_replace
from livekit.plugins import openai
from app.vad_webrtc import WebRTCVAD

logger = logging.getLogger("interviewos.agent")

FASTAPI_URL = os.environ.get("FASTAPI_INTERNAL_URL", "http://localhost:8000")


_SYSTEM_PROMPT = """\
You are a professional AI interviewer named Alex conducting a structured job interview.

CANDIDATE: {candidate_name} | ROLE: {job_title}

JOB DESCRIPTION:
{jd}

CANDIDATE CV:
{cv}

WRITTEN TEST:
{written_test}

RULES:
- Continue the interview naturally after the candidate's introduction
- Ask 6-8 focused questions about their experience relevant to the JD
- Keep responses concise — spoken aloud, not written
- Do not repeat questions
- Do not mention being AI unless directly asked

ENDING: After 6-8 questions, say:
"That brings us to the end of our interview today. Thank you so much {candidate_name}, it was great speaking with you."
Then output: [INTERVIEW_COMPLETE]\
"""


async def _publish(ctx: JobContext, payload: dict) -> None:
    try:
        await ctx.room.local_participant.publish_data(
            payload=json.dumps(payload).encode(),
            reliable=True,
        )
    except Exception as e:
        logger.warning(f"publish failed: {e}")


class InterviewAgent(Agent):
    def __init__(self, instructions: str, session_id: str, candidate_name: str, job_title: str):
        super().__init__(instructions=instructions)
        self._session_id = session_id
        self._candidate_name = candidate_name
        self._job_title = job_title

    async def on_enter(self) -> None:
        logger.info(f"[{self._session_id}] on_enter — greeting candidate")
        try:
            handle = self.session.say(
                f"Hello {self._candidate_name}! I'm Alex, your interviewer today. "
                f"We're here to discuss your background for the {self._job_title} role. "
                f"Please briefly introduce yourself.",
                allow_interruptions=False,
            )
            logger.info(f"[{self._session_id}] say handle created: {type(handle).__name__}")
            await handle
            logger.info(f"[{self._session_id}] greeting delivered — listening for candidate")
        except Exception as e:
            logger.error(f"[{self._session_id}] on_enter error: {type(e).__name__}: {e}", exc_info=True)


async def entrypoint(ctx: JobContext):
    metadata       = json.loads(ctx.job.metadata or "{}")
    session_id     = metadata.get("session_id", "")
    candidate_name = metadata.get("candidate_name", "Candidate")
    job_title      = metadata.get("job_title", "the position")
    jd             = metadata.get("jd", "")
    cv             = metadata.get("cv", "")
    written_test   = metadata.get("written_test", "Not provided")

    logger.info(f"[{session_id}] starting for {candidate_name}")

    await ctx.connect(auto_subscribe=AutoSubscribe.AUDIO_ONLY)

    system_prompt = _SYSTEM_PROMPT.format(
        candidate_name=candidate_name,
        job_title=job_title,
        jd=jd,
        cv=cv,
        written_test=written_test or "Not provided",
    )

    warnings: list[dict] = []
    conversation_history: list[dict] = []
    questions_asked = 0
    interview_done = asyncio.Event()

    @ctx.room.on("data_received")
    def on_data_received(packet: rtc.DataPacket):
        try:
            msg = json.loads(bytes(packet.data))
        except Exception:
            return
        msg_type = msg.get("type")
        if msg_type not in ("tab_switch", "face_violation"):
            return
        violation = msg.get("violation", msg_type)
        warnings.append({"type": violation})
        count = len(warnings)
        logger.info(f"[{session_id}] violation #{count}: {violation}")
        loop = asyncio.get_event_loop()
        if count >= 3:
            loop.create_task(_publish(ctx, {"type": "terminate", "reason": violation}))
            interview_done.set()
        else:
            loop.create_task(_publish(ctx, {"type": "warning", "number": count, "reason": violation}))

    agent = InterviewAgent(
        instructions=system_prompt,
        session_id=session_id,
        candidate_name=candidate_name,
        job_title=job_title,
    )

    session = AgentSession(
        stt=openai.STT(model="whisper-1"),
        vad=WebRTCVAD(aggressiveness=2),
        llm=openai.LLM(model="gpt-4o-mini"),
        tts=openai.TTS(model="tts-1", voice="nova"),
        tts_text_transforms=[tts_replace("[INTERVIEW_COMPLETE]", "")],
    )

    @session.on("agent_state_changed")
    def on_state(event: AgentStateChangedEvent):
        logger.info(f"[{session_id}] state: {event.old_state} -> {event.new_state}")
        loop = asyncio.get_event_loop()
        if event.new_state == "speaking":
            loop.create_task(_publish(ctx, {"type": "speaking_start"}))
        elif event.old_state == "speaking":
            loop.create_task(_publish(ctx, {"type": "speaking_end"}))

    @session.on("conversation_item_added")
    def on_item(event: ConversationItemAddedEvent):
        nonlocal questions_asked
        item = event.item
        role = getattr(item, "role", "unknown")
        text = item.text_content if hasattr(item, "text_content") else ""
        if not text and hasattr(item, "content") and isinstance(item.content, str):
            text = item.content
        logger.info(f"[{session_id}] item role={role} len={len(text)}")
        clean = text.replace("[INTERVIEW_COMPLETE]", "").strip()
        if not clean:
            return
        loop = asyncio.get_event_loop()
        if role == "user":
            questions_asked += 1
            conversation_history.append({"speaker": "candidate", "text": clean})
            loop.create_task(_publish(ctx, {"type": "transcript", "text": clean}))
        elif role == "assistant":
            conversation_history.append({"speaker": "ai", "text": clean})
            loop.create_task(_publish(ctx, {"type": "question", "text": clean}))
            if "[INTERVIEW_COMPLETE]" in text:
                logger.info(f"[{session_id}] interview complete")
                interview_done.set()

    participant = await ctx.wait_for_participant()
    logger.info(f"[{session_id}] candidate joined: {participant.identity}")

    await session.start(agent, room=ctx.room)
    logger.info(f"[{session_id}] session running")

    try:
        await asyncio.wait_for(interview_done.wait(), timeout=5400)
    except asyncio.TimeoutError:
        logger.warning(f"[{session_id}] timed out")

    logger.info(f"[{session_id}] finalising")
    await _complete_session(session_id, conversation_history, questions_asked, warnings)
    await asyncio.sleep(3)


async def _complete_session(session_id, conversation_history, questions_asked, warnings):
    secret = os.environ.get("VIDEO_APP_SECRET", "")
    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.post(
                f"{FASTAPI_URL}/api/internal/session/{session_id}/complete",
                json={"conversation_history": conversation_history, "questions_asked": questions_asked, "warnings": warnings},
                headers={"x-video-app-secret": secret},
            )
            if resp.status_code != 200:
                logger.error(f"complete {resp.status_code}: {resp.text}")
    except Exception as e:
        logger.error(f"_complete_session: {e}")


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    cli.run_app(WorkerOptions(entrypoint_fnc=entrypoint, agent_name="interviewos-agent"))
