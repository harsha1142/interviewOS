from typing import Any, Dict, Optional

from pydantic import BaseModel


class ScreeningScores(BaseModel):
    overall_score: Optional[float] = None
    skill_score: Optional[float] = None
    experience_score: Optional[float] = None
    screening_summary: Optional[str] = None


class SessionStartRequest(BaseModel):
    candidate_name: str
    resume_text: str
    jd_text: str
    job_role_id: str
    job_role_name: str
    written_test: Optional[str] = ""
    screening_scores: Optional[ScreeningScores] = None
    slot_time: str
    expiry_time: str


class SessionStartResponse(BaseModel):
    session_id: str
    dev_otp: str = ""
