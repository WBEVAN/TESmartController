"""Confirmation log for changes to the switch's LAN address.

Changing the IP, port, gateway, or mask is the one operation that can take the
switch out of reach, and the person who accepted the risk is the person who has
to recover it. So every accepted change leaves a record that says what the
switch held, what it was told to hold, who accepted, and what the switch
reported afterwards.

Two entries are written per change, linked by ``change_id``:

* ``accepted`` is written **before** anything is sent to the switch. It carries
  the current settings, the settings requested, the full resulting settings, the
  acknowledgements given, and the notice text that was shown.
* ``result`` is written after the read-back (or after a failure).

If the ``accepted`` entry cannot be written, or the current settings cannot be
read, nothing is sent to the switch: an address change without a record is
refused. The log is JSON Lines, one object per line, next to the env file.
"""

from __future__ import annotations

import getpass
import json
import os
import socket
import threading
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import config, notices
from .version import package_version

LOG_FILE_NAME = "network-changes.jsonl"
NETWORK_KEYS = ("ip", "port", "gateway", "mask")

SOURCE_CLI = "cli"
SOURCE_PANEL = "panel"


class NetworkLogError(RuntimeError):
    """The confirmation log could not be written, so the change is refused."""


@dataclass(frozen=True)
class Acceptance:
    """Who accepted the risk, and how.

    ``source`` is where the acceptance happened. ``acknowledged`` lists the
    explicit acts the user performed, e.g. ``--yes`` on the command line, or
    both checkboxes (``confirm`` and ``accept_risk``) in the panel.
    ``client`` is the network address of a remote caller, when there is one.
    """

    source: str
    acknowledged: tuple[str, ...]
    client: str | None = None

    @classmethod
    def from_cli(cls) -> "Acceptance":
        return cls(SOURCE_CLI, ("--yes",))

    @classmethod
    def from_panel(cls, client: str | None = None) -> "Acceptance":
        return cls(SOURCE_PANEL, ("confirm", "accept_risk"), client)


@dataclass
class ConfirmedWrite:
    """A network write together with where its confirmation log went."""

    result: Any
    change_id: str
    log_file: str
    warnings: list[str] = field(default_factory=list)

    def log_summary(self) -> dict[str, str]:
        return {"change_id": self.change_id, "file": self.log_file}


class NetworkChangeLog:
    """Append-only JSON Lines file of network change entries."""

    def __init__(self, env_file: str | None = None) -> None:
        self.path = config.env_file_path(env_file).parent / LOG_FILE_NAME
        self._lock = threading.Lock()

    def record_acceptance(
        self,
        *,
        acceptance: Acceptance,
        endpoint: str | None,
        simulated: bool,
        current: dict[str, str | None],
        requested: dict[str, str],
    ) -> str:
        """Write the ``accepted`` entry and return its ``change_id``."""
        change_id = uuid.uuid4().hex
        self._append(
            {
                "event": "accepted",
                "change_id": change_id,
                "time": self._now(),
                "source": acceptance.source,
                "acknowledged": list(acceptance.acknowledged),
                "user": self._user(),
                "machine": socket.gethostname(),
                "client": acceptance.client,
                "tesmartctl": package_version(),
                "switch": endpoint,
                "simulated": simulated,
                "current": self._settings(current),
                "requested": dict(requested),
                "new": self._settings({**current, **requested}),
                "notice": notices.network_risk_text(),
            }
        )
        return change_id

    def record_outcome(
        self,
        change_id: str,
        *,
        outcome: str,
        acknowledged: dict[str, bool] | None = None,
        stored: dict[str, str | None] | None = None,
        verified: dict[str, bool] | None = None,
        error: str | None = None,
    ) -> None:
        """Write the ``result`` entry for ``change_id``.

        ``outcome`` is ``confirmed`` (every value read back), ``mismatch`` (the
        switch reports something else), or ``failed`` (the write raised).
        """
        self._append(
            {
                "event": "result",
                "change_id": change_id,
                "time": self._now(),
                "outcome": outcome,
                "acknowledged": acknowledged,
                "stored": self._settings(stored) if stored is not None else None,
                "verified": verified,
                "error": error,
            }
        )

    def _append(self, entry: dict[str, Any]) -> None:
        line = json.dumps(entry, sort_keys=True, ensure_ascii=False) + "\n"
        with self._lock:
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                # Owner-only: the file records the addresses of the network.
                descriptor = os.open(self.path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
                try:
                    os.write(descriptor, line.encode("utf-8"))
                    os.fsync(descriptor)
                finally:
                    os.close(descriptor)
            except OSError as exc:
                raise NetworkLogError(f"cannot write the confirmation log {self.path}: {exc}") from exc

    @staticmethod
    def _settings(values: dict[str, Any]) -> dict[str, str | None]:
        return {key: values.get(key) for key in NETWORK_KEYS}

    @staticmethod
    def _now() -> str:
        return datetime.now(timezone.utc).isoformat(timespec="seconds")

    @staticmethod
    def _user() -> str | None:
        try:
            return getpass.getuser()
        except (KeyError, OSError):
            return None


class ConfirmedNetworkWriter:
    """Write network settings only after the acceptance has been logged."""

    def __init__(self, log: NetworkChangeLog) -> None:
        self.log = log

    def write(self, switch: Any, values: dict[str, str], acceptance: Acceptance) -> ConfirmedWrite:
        """Log, write, read back, log the outcome.

        Raises :class:`NetworkLogError` before touching the switch when the
        acceptance cannot be recorded. Errors from reading the current settings
        also stop the change. An error during the write is logged, then raised.
        """
        current = switch.get_network_config().to_dict()
        change_id = self.log.record_acceptance(
            acceptance=acceptance,
            endpoint=getattr(switch, "endpoint", None),
            simulated=bool(getattr(switch, "simulated", False)),
            current=current,
            requested=values,
        )
        try:
            result = switch.write_network_config(**values)
        except Exception as exc:
            self._record_failure(switch, change_id, exc)
            raise
        confirmed = ConfirmedWrite(result, change_id, str(self.log.path))
        try:
            self.log.record_outcome(
                change_id,
                outcome="confirmed" if result.all_verified else "mismatch",
                acknowledged=dict(result.acknowledged),
                stored=dict(result.stored),
                verified=dict(result.verified),
            )
        except NetworkLogError as exc:
            # The write already happened; say so rather than hide the gap.
            confirmed.warnings.append(f"the change was made but its result was not logged: {exc}")
        return confirmed

    def _record_failure(self, switch: Any, change_id: str, error: Exception) -> None:
        stored: dict[str, str | None] | None = None
        try:
            # A partial write matters for recovery, so note what the switch holds now.
            stored = switch.get_network_config().to_dict()
        except Exception:  # noqa: BLE001 - best effort only
            pass
        try:
            self.log.record_outcome(change_id, outcome="failed", stored=stored, error=str(error))
        except NetworkLogError:
            pass
