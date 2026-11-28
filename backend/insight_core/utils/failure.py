"""What a failure says, short enough to keep in a job's row and show in the app (0286): its type, its message and
the innermost frame of INSIGHT's own code it came from. `str(exc)` alone lost the type (a KeyError said only its key)
and every place (the story job said only "its log says why")."""
from __future__ import annotations

import traceback

OWN = "insight_core"


def failure_text(exc: BaseException, limit: int = 500) -> str:
    """"DeadlockDetected: deadlock detected ... (at db/repo_stories.py:424 mark_boilerplate)"."""
    message = " ".join(str(exc).split())
    text = f"{type(exc).__name__}: {message}" if message else type(exc).__name__
    frames = [f for f in traceback.extract_tb(exc.__traceback__) if OWN in f.filename]
    if frames:
        f = frames[-1]
        text += f" (at {f.filename.split(OWN + '/', 1)[-1]}:{f.lineno} {f.name})"
    return text if len(text) <= limit else text[:limit - 1] + "…"
