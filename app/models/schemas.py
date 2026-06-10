from typing import Any, Dict, Optional

from pydantic import BaseModel


class ScreeningScores(BaseModel):
    overall_score: Optional[float] = None
    skill_score: Optional[float] = None
    experience_score: Optional[float] = None
    screening_summary: Optional[str] = None


class SessionStartRequest(BaseModel):
    candidate_name: str
    resume_text: Optional[str] = ""
    jd_text: Optional[str] = ""
    job_role_id: Optional[str] = ""
    job_role_name: Optional[str] = ""
    written_test: Optional[str] = ""
    screening_scores: Optional[ScreeningScores] = None
    slot_time: Optional[str] = None
    expiry_time: Optional[str] = None

    # Push-based callback lifecycle (Change 1)
    callback_url: Optional[str] = None
    session_token: Optional[str] = None

    # Generic prompt-based blackbox (Change 4)
    system_prompt: Optional[str] = None
    agent_voice: Optional[str] = "alloy"
    agent_name: Optional[str] = "Alex"
    goodbye_phrases: Optional[list[str]] = None
    min_questions: Optional[int] = 6


class SessionStartResponse(BaseModel):
    session_id: str
    dev_otp: str = ""
