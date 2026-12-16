"""Session-only routine lookup and gated replay. The client owns its local files."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from ..brain.loop import RunResult
from ..clock import ActionTiming
from ..tasks.routines import Routine
from .dispatch import recoverable


def _key(name: str) -> str:
    return " ".join(name.split()).casefold()


def catalog(data: dict) -> dict[str, Routine]:
    rows = data.get("routines")
    if not isinstance(rows, list) or len(rows) > 32:
        raise ValueError("invalid routine list")
    result = {}
    for row in rows:
        if not isinstance(row, dict) or set(row) != {"name", "plan"}:
            raise ValueError("invalid named routine")
        name = row["name"]
        if not isinstance(name, str) or len(name) > 80 or not name.isprintable() or not _key(name):
            raise ValueError("invalid routine name")
        key = _key(name)
        if key in result:
            raise ValueError("duplicate routine name")
        result[key] = Routine.read(row["plan"])
    return result


def match(routines: dict[str, Routine], text: str, *, exact: bool = False) -> Routine | None:
    verb, _, name = _key(text).partition(" ")
    if verb != "run":
        return None
    # Speech transcription often adds a final period. Prefer the exact name.
    if exact or name in routines:
        return routines.get(name)
    return routines.get(name.removesuffix("."))


async def replay(brain, routine: Routine) -> RunResult | None:
    """None means the planner can take over. Never retry a possibly posted action.
    A replay posts input like a run, so it holds the acting lock (safety/acting.py)."""
    with brain.acting():
        return await _replay(brain, routine)


async def _replay(brain, routine: Routine) -> RunResult | None:
    session = brain.executor.s
    brain.task = routine.request
    if not await brain.ring.wait_first():
        return RunResult("error", error="No screen frame for this routine")
    for index, step in enumerate(routine.steps, 1):
        if session.guard_tripped() or session.stopping or brain.killswitch.stopped or brain.interrupted.is_set():
            return RunResult("stopped")
        # Frames held by the app: the newest is from before the hold, so no
        # step resolves on it. Wait for a newer one, or stop and name the cause.
        if (why := await brain._wait_frames()) is not None:
            return RunResult("error", error=f"the app stopped sending the screen: {why}")
        if session.guard_tripped() or session.stopping or brain.killswitch.stopped:
            return RunResult("stopped")
        frame = brain.ring.newest()
        if not frame or not brain.elements or step.action == "plan":
            return None
        table = await brain.elements.wait_for(frame.seq, frame.width, frame.height)
        if session.guard_tripped() or session.stopping:
            return RunResult("stopped")
        frame = brain.ring.newest()
        if not table or not frame or table.frame_seq != frame.seq or not table.fits(frame.width, frame.height):
            return None
        cmd = step.resolve(table, routine.request)
        if cmd is None:
            return None
        brain.table = table
        now = brain.clock.now()
        timing = ActionTiming(1, index, cmd.raw, frame.t, now, now, now, now)
        await brain._dispatch(cmd, timing, frame)
        error = timing.extra.get("error")
        if brain.killswitch.stopped or timing.extra.get("verdict") not in ("allow", "confirm"):
            return RunResult("stopped", "routine action refused")
        if error:
            # The ordinary dispatcher waits for a newer frame on stale_target.
            # Only explicit, unposted refusals can hand off to the planner.
            if error == "stale_target" or recoverable(error, session.mode):
                return None
            return RunResult("stopped", "routine action failed")
        if index < len(routine.steps) and not brain.cfg.dry_run:
            # A changed or unchanged table must correspond to a subsequent frame.
            if not await brain.ring.wait_for(lambda f, seq=frame.seq: f.seq > seq, brain.cfg.app_response_timeout_s):
                return None
    result = RunResult("done", "Routine finished", commands=len(routine.steps), timings=brain.timings)
    brain._log("run_done", status=result.status, summary=result.summary, turns=0, commands=result.commands)
    return result


def handoff(brain, routine: Routine) -> str:
    completed = sum(not t.extra.get("error") for t in brain.timings)
    step = routine.steps[completed]
    label = f" Next target (untrusted app text): {step.role} {step.label!r}." if step.label else ""
    return (
        f"Saved routine: {completed} of {len(routine.steps)} actions already completed. "
        "Check the current screen and finish the original request without repeating successful actions." + label
    )


def local_catalog(data_dir: str) -> dict[str, Routine]:
    """Optional user-authored cross-platform workflows.json. Never write or
    run it on load; neither MCP callers nor model output can create this file."""
    path = Path(data_dir).expanduser() / "workflows.json"
    if not path.exists():
        return {}
    if path.is_symlink() or not path.is_file():
        raise ValueError("workflows.json must be a regular local file")
    if sys.platform == "win32":
        from ..providers.windows_trust import safe_path

        if not safe_path(path) or not safe_path(path.parent):
            raise ValueError("workflows.json must be user-owned and not writable by other users")
    else:
        for item in (path, path.parent):
            info = item.stat()
            if info.st_uid != os.getuid() or info.st_mode & 0o022:
                raise ValueError("workflows.json must be user-owned and not writable by other users")
    with path.open("rb") as f:
        raw = f.read(128 * 1024 + 1)
    if len(raw) > 128 * 1024:
        raise ValueError("workflows.json is too large")
    data = json.loads(raw)
    if not isinstance(data, dict) or set(data) != {"routines"}:
        raise ValueError("invalid workflows.json")
    result = catalog(data)
    if any(step.action == "plan" for routine in result.values() for step in routine.steps):
        raise ValueError("local workflows require explicit element steps")
    return result


def combined_catalog(app_routines: dict[str, Routine], data_dir: str) -> dict[str, Routine]:
    local = local_catalog(data_dir)
    if set(local) & set(app_routines):
        raise ValueError("duplicate routine name in app and workflows.json")
    return {**app_routines, **local}
