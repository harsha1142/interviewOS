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
