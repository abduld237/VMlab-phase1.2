"""The in-memory live progress store."""

from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from vmlab import progress  # noqa: E402


def setup_function():
    progress.clear()


def test_nothing_recorded_means_no_progress():
    assert progress.snapshot("unknown") is None


def test_a_step_moves_from_working_to_done_and_keeps_its_detail():
    progress.record("a1", "commercial", "working", "Reviewing the photo")
    working = progress.snapshot("a1")["commercial"]
    assert working["state"] == "working" and working["detail"] == "Reviewing the photo"
    assert working["seconds"] >= 0

    progress.record("a1", "commercial", "done", "4 points, 6 rules cited")
    done = progress.snapshot("a1")["commercial"]
    assert done == {"state": "done", "detail": "4 points, 6 rules cited", "seconds": done["seconds"]}


def test_analyses_do_not_see_each_others_progress():
    progress.record("a1", "plan", "done", "9 issues")
    progress.record("a2", "plan", "working", None)
    assert progress.snapshot("a1")["plan"]["state"] == "done"
    assert progress.snapshot("a2")["plan"]["state"] == "working"
