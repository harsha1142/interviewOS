from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.routers import session, websocket, webhook

app = FastAPI(title="InterviewOS", version="1.0.0")

app.include_router(session.router)
app.include_router(websocket.router)
app.include_router(webhook.router)

app.mount("/static", StaticFiles(directory="app/frontend"), name="static")


@app.get("/")
async def serve_frontend():
    return FileResponse("app/frontend/index.html")
