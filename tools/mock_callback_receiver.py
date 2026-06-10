"""
Tiny local stand-in for the HR/middle-layer module's callback endpoint.

Run with:
    python tools/mock_callback_receiver.py

Listens on http://localhost:8001/callback for the multipart POST that
interviewOS sends when a session completes (recording_service.send_recording_to_hr).
Logs the JSON metadata and saves the OGG recording (if present) to ./received/.
"""

import json
from pathlib import Path

from fastapi import FastAPI, Request
import uvicorn

app = FastAPI()

OUT_DIR = Path(__file__).parent / "received"
OUT_DIR.mkdir(exist_ok=True)


@app.post("/callback")
async def callback(request: Request):
    auth = request.headers.get("authorization", "")
    print(f"\n=== Callback received === (Authorization: {auth!r})")

    form = await request.form()

    metadata_raw = form.get("metadata")
    metadata = json.loads(metadata_raw) if metadata_raw else {}
    print(json.dumps(metadata, indent=2)[:4000])

    recording = form.get("recording")
    if recording is not None:
        session_id = metadata.get("session_id", "unknown")
        out_path = OUT_DIR / f"{session_id}.ogg"
        data = await recording.read()
        out_path.write_bytes(data)
        print(f"Saved recording -> {out_path} ({len(data)} bytes)")
    else:
        print("No recording field in payload.")

    return {"ok": True}


if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=8001)
