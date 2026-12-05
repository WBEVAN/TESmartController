"""Basic TESmart LAN KVM emulator for tests and manual smoke checks.

Speaks the hex protocol only (``QUERY_INPUT`` / ``SET_INPUT`` → ``INPUT_REPORT``).

Automated tests call :meth:`kill_clients`, :meth:`go_offline`, and
:meth:`go_online`. For a manual session::

    python -m tests.support.kvm_emulator
    # then: tesmartctl --host 127.0.0.1 --port <printed> status
"""

from __future__ import annotations

import argparse
import socket
import sys
import threading
import time
from dataclasses import dataclass, field

from tesmart.protocol import HEADER, Command, Frame


@dataclass
class KvmEmulator:
    """Minimal TESmart hex-protocol TCP peer with kill / offline controls."""

    host: str = "127.0.0.1"
    port: int = 0
    active_input: int = 3
    accepts: int = 0
    ready: threading.Event = field(default_factory=threading.Event)
    _bound_port: int | None = None
    _thread: threading.Thread | None = None
    _stop: threading.Event = field(default_factory=threading.Event)
    _offline: threading.Event = field(default_factory=threading.Event)
    _lock: threading.Lock = field(default_factory=threading.Lock)
    _listener: socket.socket | None = None
    _clients: list[socket.socket] = field(default_factory=list)

    @property
    def online(self) -> bool:
        return self._listener is not None and not self._offline.is_set() and not self._stop.is_set()

    @property
    def listen_port(self) -> int:
        if self._bound_port is None:
            raise RuntimeError("emulator is not bound")
        return self._bound_port

    def start(self) -> "KvmEmulator":
        """Bind and accept connections. Port ``0`` picks an ephemeral port."""
        self._stop.clear()
        self._offline.clear()
        self._bind_and_listen(self.port)
        self._thread = threading.Thread(target=self._serve, name="kvm-emulator", daemon=True)
        self._thread.start()
        self.ready.set()
        return self

    def stop(self) -> None:
        """Tear down permanently (end of test / process)."""
        self._stop.set()
        self._offline.set()
        self.kill_clients()
        self._close_listener()
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None

    def kill_clients(self) -> None:
        """Force-close every accepted client socket (peer reset).

        The listener keeps accepting afterward — only live sessions die.
        """
        with self._lock:
            clients = list(self._clients)
            self._clients.clear()
        for client in clients:
            try:
                client.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                client.close()
            except OSError:
                pass

    def go_offline(self) -> None:
        """Simulate switch powered off: drop clients and refuse new connects."""
        self._offline.set()
        self.kill_clients()
        self._close_listener()
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None

    def go_online(self) -> None:
        """Bring the listener back on the same host/port after :meth:`go_offline`."""
        if self._stop.is_set():
            raise RuntimeError("emulator was stopped; create a new instance")
        if self.online:
            return
        if self._bound_port is None:
            raise RuntimeError("emulator was never started")
        self._offline.clear()
        self._bind_and_listen(self._bound_port)
        self._thread = threading.Thread(target=self._serve, name="kvm-emulator", daemon=True)
        self._thread.start()

    def wait_accepts(self, count: int, timeout: float = 1.0) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            with self._lock:
                if self.accepts >= count:
                    return
            time.sleep(0.01)
        with self._lock:
            current = self.accepts
        raise AssertionError(f"timed out waiting for {count} accepts; have {current}")

    def _bind_and_listen(self, port: int) -> None:
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind((self.host, port))
        listener.listen(5)
        listener.settimeout(0.2)
        self._listener = listener
        self._bound_port = listener.getsockname()[1]

    def _close_listener(self) -> None:
        listener = self._listener
        self._listener = None
        if listener is not None:
            try:
                listener.close()
            except OSError:
                pass

    def _serve(self) -> None:
        while not self._stop.is_set() and not self._offline.is_set():
            listener = self._listener
            if listener is None:
                break
            try:
                client, _addr = listener.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            with self._lock:
                self.accepts += 1
                accept_no = self.accepts
                self._clients.append(client)
            threading.Thread(
                target=self._handle_client,
                args=(client,),
                name=f"kvm-emulator-client-{accept_no}",
                daemon=True,
            ).start()

    def _handle_client(self, client: socket.socket) -> None:
        client.settimeout(0.2)
        buffer = bytearray()
        try:
            while not self._stop.is_set() and not self._offline.is_set():
                try:
                    chunk = client.recv(256)
                except socket.timeout:
                    continue
                except OSError:
                    break
                if not chunk:
                    break
                buffer.extend(chunk)
                while True:
                    start = bytes(buffer).find(HEADER)
                    if start < 0:
                        buffer.clear()
                        break
                    if start:
                        del buffer[:start]
                    if len(buffer) < 6:
                        break
                    command = buffer[3]
                    value = buffer[4]
                    del buffer[:6]
                    reply = self._reply_for(command, value)
                    if reply:
                        try:
                            client.sendall(reply)
                        except OSError:
                            return
        finally:
            with self._lock:
                if client in self._clients:
                    self._clients.remove(client)
            try:
                client.close()
            except OSError:
                pass

    def _reply_for(self, command: int, value: int) -> bytes | None:
        if command == Command.QUERY_INPUT:
            return Frame(Command.INPUT_REPORT, self.active_input - 1).to_bytes()
        if command == Command.SET_INPUT:
            self.active_input = value
            return Frame(Command.INPUT_REPORT, self.active_input - 1).to_bytes()
        return None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Basic TESmart LAN KVM emulator")
    parser.add_argument("--host", default="127.0.0.1", help="bind address (default 127.0.0.1)")
    parser.add_argument("--port", type=int, default=5000, help="bind port (default 5000)")
    parser.add_argument("--input", type=int, default=3, dest="active_input", help="initial active input")
    args = parser.parse_args(argv)
    emu = KvmEmulator(host=args.host, port=args.port, active_input=args.active_input).start()
    print(f"kvm emulator listening on {emu.host}:{emu.listen_port}", flush=True)
    print("Ctrl-C to stop. Point tesmartctl at this host/port for a smoke check.", flush=True)
    try:
        while True:
            time.sleep(1.0)
    except KeyboardInterrupt:
        print("\nstopping", flush=True)
    finally:
        emu.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
