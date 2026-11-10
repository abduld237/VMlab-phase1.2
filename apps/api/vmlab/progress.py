"""Live progress of a running analysis, step by step and agent by agent.

The progress screen used to show five named stages from the analysis row's
status. This adds what each step is doing while it runs -- the evidence read,
the issues divided, each specialist working and then finished with its point
count -- so a 30-second wait shows the work rather than a spinner.

Held in memory, not the database: it is only interesting while the analysis
runs, it changes several times a second across three parallel specialists, and
the analysis already runs as a task inside the process that accepted it. That
is the same single-replica rule the analysis itself depends on (see HANDOVER,
deployment traps). A restart loses only the live detail; the stage names still
come from the row.
"""

from __future__ import annotations

import time
from typing import Any

# Kept a while after the analysis ends so the last poll still sees the final
# state, then dropped. Bounded either way: one small dict per recent analysis.
_KEEP_SECONDS = 15 * 60
_RUNS: dict[str, dict[str, Any]] = {}


def _prune(now: float) -> None:
    for key in [k for k, run in _RUNS.items() if now - run["updated"] > _KEEP_SECONDS]:
        del _RUNS[key]


def record(analysis_id: str, step: str, state: str, detail: str | None = None) -> None:
    """Note that `step` is now `state` ("working", "done" or "failed").

    Never raises: progress is decoration on the analysis, not part of it.
    """
    try:
        now = time.time()
        _prune(now)
        run = _RUNS.setdefault(analysis_id, {"steps": {}, "updated": now})
        previous = run["steps"].get(step, {})
        entry: dict[str, Any] = {
            "state": state,
            "detail": detail if detail is not None else previous.get("detail"),
            "started_at": previous.get("started_at", now),
        }
        if state in ("done", "failed"):
            entry["seconds"] = round(now - entry["started_at"], 1)
        run["steps"][step] = entry
        run["updated"] = now
    except Exception:  # noqa: BLE001
        pass


def snapshot(analysis_id: str) -> dict[str, Any] | None:
    """Every step recorded so far, with a running time for those still working."""
    run = _RUNS.get(analysis_id)
    if run is None:
        return None
    now = time.time()
    steps = {}
    for step, entry in run["steps"].items():
        shown = {k: v for k, v in entry.items() if k != "started_at"}
        if entry["state"] == "working":
            shown["seconds"] = round(now - entry["started_at"], 1)
        steps[step] = shown
    return steps


def clear() -> None:
    """For tests."""
    _RUNS.clear()
