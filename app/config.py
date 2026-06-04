import os
from dotenv import load_dotenv

load_dotenv()

LIVEKIT_URL: str = os.environ["LIVEKIT_URL"]
LIVEKIT_API_KEY: str = os.environ["LIVEKIT_API_KEY"]
LIVEKIT_API_SECRET: str = os.environ["LIVEKIT_API_SECRET"]
SMALLEST_AI_API_KEY: str = os.environ["SMALLEST_AI_API_KEY"]
OPENAI_API_KEY: str = os.environ["OPENAI_API_KEY"]
VIDEO_APP_SECRET: str = os.environ.get("VIDEO_APP_SECRET", "dev-secret-change-me")

# Python API uses HTTPS; browser uses WSS — convert for server-side calls
LIVEKIT_API_URL: str = LIVEKIT_URL.replace("wss://", "https://").replace("ws://", "http://")

# AssemblyAI — audio-based speech analysis (fluency, filler words, sentiment)
ASSEMBLYAI_API_KEY: str  = os.environ.get("ASSEMBLYAI_API_KEY", "")
ASSEMBLYAI_ENABLED: bool = bool(ASSEMBLYAI_API_KEY)

# Cloudflare R2 (S3-compatible) — for LiveKit Egress OGG recordings
R2_ACCOUNT_ID: str     = os.environ.get("R2_ACCOUNT_ID", "")
R2_ACCESS_KEY_ID: str  = os.environ.get("R2_ACCESS_KEY_ID", "")
R2_SECRET_ACCESS_KEY: str = os.environ.get("R2_SECRET_ACCESS_KEY", "")
R2_BUCKET_NAME: str    = os.environ.get("R2_BUCKET_NAME", "interviewos-recordings")
R2_ENDPOINT: str       = os.environ.get("R2_ENDPOINT", "")
# True only when all R2 credentials are present
EGRESS_ENABLED: bool   = bool(R2_ACCESS_KEY_ID and R2_SECRET_ACCESS_KEY and R2_ENDPOINT)
