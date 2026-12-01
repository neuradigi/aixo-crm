"""AI-assistant uploads that fail at the storage write log the real cause
and answer a 500 whose body carries a readable ``message`` (a bare
``{"reason": ...}`` left the frontend toast at "Upload failed.")."""

from __future__ import annotations

import logging

from src.app.core.ai_assistants import service as ai_service


def test_storage_write_failed_logs_cause_and_returns_readable_detail(caplog) -> None:
    caplog.set_level(logging.ERROR, logger=ai_service.__name__)
    try:
        raise PermissionError("[Errno 13] Permission denied: '/app/storage/org'")
    except PermissionError:
        exc = ai_service._storage_write_failed("org/ai_assistants/k.bin")

    assert exc.status_code == 500
    assert exc.detail["reason"] == "storage_write_failed"
    assert exc.detail["message"]
    record = caplog.records[-1]
    assert "org/ai_assistants/k.bin" in record.getMessage()
    assert record.exc_info is not None
    assert record.exc_info[0] is PermissionError
