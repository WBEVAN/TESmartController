"""HTTP access logging must not break responses when stderr is a dead TTY."""

from __future__ import annotations

import sys

from tesmart.web import _Handler


class _DeadStream:
    def write(self, *_args: object, **_kwargs: object) -> int:
        raise OSError(5, "Input/output error")

    def flush(self) -> None:
        raise OSError(5, "Input/output error")


def test_log_message_ignores_dead_stderr(monkeypatch) -> None:
    monkeypatch.setattr(sys, "stderr", _DeadStream())
    handler = _Handler.__new__(_Handler)
    handler.client_address = ("172.16.0.160", 54321)
    handler.log_message('"%s" %s %s', "GET /mesh HTTP/1.1", "200", "-")
