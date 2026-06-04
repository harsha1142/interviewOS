"""
Session store:
- FastAPI process: keeps sessions in memory (fast, supports websocket objects)
- Agent process: reads session info from a shared JSON file on disk

FastAPI writes to the JSON file on session creation.
The agent reads from the JSON file to find session metadata.
"""

import json
import os
from pathlib import Path
from typing import Any, Dict

# ── Shared file path (both processes read/write this) ─────────────────────────
_DEFAULT_PATH = (
    "C:/tmp/interviewos/sessions.json"
    if os.name == "nt"
    else "/tmp/interviewos/sessions.json"
)
STORE_PATH = Path(os.environ.get("SESSION_STORE_PATH", _DEFAULT_PATH))


def _ensure_dir():
    STORE_PATH.parent.mkdir(parents=True, exist_ok=True)


def load_all() -> Dict[str, Any]:
    try:
        if STORE_PATH.exists():
            return json.loads(STORE_PATH.read_text())
    except Exception:
        pass
    return {}


def persist(session_id: str, session: Dict[str, Any]):
    """Write a single session to disk (called by FastAPI on create/update)."""
    try:
        _ensure_dir()
        data = load_all()
        # Never persist non-serializable objects
        clean = {k: v for k, v in session.items() if k != "websocket"}
        data[session_id] = clean
        STORE_PATH.write_text(json.dumps(data, default=str))
    except Exception as e:
        print(f"[SessionStore] persist error: {e}")


# ── In-memory store (FastAPI process only) ────────────────────────────────────

class _Sessions(dict):
    """
    Regular dict with an extra hook: whenever a session is created via
    __setitem__, it also writes to disk so the agent process can find it.
    """

    def __setitem__(self, key: str, value: Dict[str, Any]):
        super().__setitem__(key, value)
        persist(key, value)


sessions: _Sessions = _Sessions()
