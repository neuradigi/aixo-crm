"""`LocalStorage.check_reachable` flags an unwritable storage root at boot
instead of letting it surface later as a failed upload."""

from __future__ import annotations

import pytest

from src.app.shared.storage import local as local_module
from src.app.shared.storage.local import LocalStorage


async def test_check_reachable_passes_for_writable_root(tmp_path) -> None:
    await LocalStorage(root=str(tmp_path)).check_reachable()


async def test_check_reachable_probes_parent_before_root_exists(tmp_path) -> None:
    await LocalStorage(root=str(tmp_path / "not-created-yet")).check_reachable()


async def test_check_reachable_raises_for_unwritable_root(tmp_path, monkeypatch) -> None:
    # Patch the permission check rather than chmod the dir: under root
    # (some CI runners) `os.access` answers True for every path.
    probed = []

    def _deny(path, mode) -> bool:
        probed.append(path)
        return False

    monkeypatch.setattr(local_module.os, "access", _deny)
    with pytest.raises(PermissionError):
        await LocalStorage(root=str(tmp_path)).check_reachable()
    assert probed == [tmp_path.resolve()]
