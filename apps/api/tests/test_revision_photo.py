"""A revision looks at the photo when it can, and never fails because it cannot."""

from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from vmlab.feedback import revise  # noqa: E402


async def test_no_stored_photo_means_no_photo():
    assert await revise._photo(None) is None
    assert await revise._photo("") is None


async def test_a_photo_that_cannot_be_loaded_costs_the_photo_not_the_revision(monkeypatch):
    class BrokenStore:
        async def get(self, path):
            raise RuntimeError("storage is down")

    monkeypatch.setattr(revise.storage_module, "for_settings", lambda settings=None: BrokenStore())
    assert await revise._photo("tenant/x/photo.jpg") is None


async def test_a_stored_photo_is_loaded(monkeypatch):
    class Store:
        async def get(self, path):
            return b"jpeg bytes for " + path.encode()

    monkeypatch.setattr(revise.storage_module, "for_settings", lambda settings=None: Store())
    assert await revise._photo("tenant/x/photo.jpg") == b"jpeg bytes for tenant/x/photo.jpg"
