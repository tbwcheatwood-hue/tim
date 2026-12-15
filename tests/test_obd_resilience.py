"""OBD adapter resilience: reconnect with backoff, protocol cache, clean stop, no fake fallback."""

from __future__ import annotations

import socket
import threading
import time

from app import db
from app.services.extensions.obd import (
    BACKOFF_MAX,
    OBDSession,
    cache_protocol,
    load_cached_protocol,
    manager,
)


def _device(client, name: str = "Adapter car") -> int:
    response = client.post("/api/devices", json={"name": name, "kind": "vehicle"})
    assert response.status_code == 200
    return response.json()["id"]


class FakeELM:
    """Tiny ELM327 server on 127.0.0.1 that can drop a connection mid-session."""

    def __init__(
        self,
        drop_on_pid_read: int | None = None,
        protocol_reply: str = "A6",
        reject_sp: str | None = None,
    ) -> None:
        self.server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.server.bind(("127.0.0.1", 0))
        self.server.listen(5)
        self.server.settimeout(0.2)
        self.port = self.server.getsockname()[1]
        self.connections: list[list[str]] = []
        self.drop_on_pid_read = drop_on_pid_read
        self.protocol_reply = protocol_reply
        self.reject_sp = reject_sp
        self._stop = threading.Event()
        self._active_sp: str | None = None
        self._thread = threading.Thread(target=self._serve, daemon=True)

    def start(self) -> "FakeELM":
        self._thread.start()
        return self

    def close(self) -> None:
        self._stop.set()
        self._thread.join(timeout=3)
        try:
            self.server.close()
        except OSError:
            pass

    def _reply(self, upper: str) -> str:
        if upper == "ATZ":
            return "\rELM327 v1.5\r\r>"
        if upper in {"ATE0", "ATL0", "ATS0", "ATH0"}:
            return "OK\r\r>"
        if upper.startswith("ATSP"):
            self._active_sp = upper[4:] or None
            return "OK\r\r>"
        if upper == "ATDPN":
            return f"{self.protocol_reply}\r\r>"
        if upper == "0100":
            if self.reject_sp is not None and self._active_sp == self.reject_sp:
                return "NO DATA\r\r>"
            return "41 00 BE 3E B8 11\r\r>"
        if len(upper) == 4 and upper.startswith("01"):
            pid = upper[2:]
            if pid == "0C":
                return "41 0C 0C 80\r\r>"
            return f"41 {pid} 00 00\r\r>"
        if upper == "03":
            return "43 00 00 00 00\r\r>"
        if upper == "04":
            return "44\r\r>"
        return "?\r\r>"

    def _serve(self) -> None:
        while not self._stop.is_set():
            try:
                conn, _address = self.server.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            commands: list[str] = []
            self.connections.append(commands)
            first_connection = len(self.connections) == 1
            pid_reads = 0
            self._active_sp = None
            conn.settimeout(0.2)
            dropped = False
            try:
                while not self._stop.is_set():
                    try:
                        data = conn.recv(256)
                    except (socket.timeout, TimeoutError):
                        continue
                    if not data:
                        break
                    for raw in data.decode("ascii", "ignore").replace("\n", "\r").split("\r"):
                        command = raw.strip()
                        if not command:
                            continue
                        commands.append(command)
                        upper = command.upper().replace(" ", "")
                        reply = self._reply(upper)
                        is_pid_read = len(upper) == 4 and upper.startswith("01") and upper != "0100"
                        if is_pid_read:
                            pid_reads += 1
                            drop_now = (
                                first_connection
                                and self.drop_on_pid_read is not None
                                and pid_reads >= self.drop_on_pid_read
                            )
                        else:
                            drop_now = False
                        conn.sendall(reply.encode())
                        if drop_now and not dropped:
                            dropped = True
                            try:
                                conn.shutdown(socket.SHUT_RDWR)
                            except OSError:
                                pass
                            raise ConnectionError("simulated adapter drop")
            except (ConnectionError, OSError):
                pass
            finally:
                try:
                    conn.close()
                except OSError:
                    pass


def test_backoff_delays_grow_and_cap():
    assert OBDSession.backoff_delay(0) == 0.0
    assert OBDSession.backoff_delay(1) == 0.5
    assert OBDSession.backoff_delay(2) == 1.0
    assert OBDSession.backoff_delay(3) == 2.0
    assert OBDSession.backoff_delay(4) == 4.0
    assert OBDSession.backoff_delay(5) == 8.0
    assert OBDSession.backoff_delay(6) == 10.0
    assert OBDSession.backoff_delay(50) == BACKOFF_MAX == 10.0


def test_tcp_adapter_reconnects_and_uses_cached_protocol(client):
    device_id = _device(client)
    server = FakeELM(drop_on_pid_read=1).start()
    try:
        started = client.post(
            f"/api/devices/{device_id}/telemetry/start",
            json={"mode": "tcp", "host": "127.0.0.1", "tcp_port": server.port, "scenario": "healthy_idle"},
        )
        assert started.status_code == 200, started.text
        assert started.json()["source_mode"] == "tcp"

        deadline = time.time() + 8
        saw_disconnect = False
        reconnected = False
        state = {}
        while time.time() < deadline:
            state = client.get(f"/api/devices/{device_id}/telemetry/state").json()
            if not state.get("connected"):
                saw_disconnect = True
            if (
                saw_disconnect
                and state.get("connected")
                and len(server.connections) >= 2
                and state["latest"]["pids"].get("rpm") == 800.0
            ):
                reconnected = True
                break
            time.sleep(0.05)
        assert saw_disconnect, "a dropped adapter must show as disconnected"
        assert reconnected, f"session did not reconnect: {state}"
        assert len(server.connections) >= 2

        first = [item.upper().replace(" ", "") for item in server.connections[0]]
        second = [item.upper().replace(" ", "") for item in server.connections[1]]
        assert "ATSP0" in first
        assert "ATSP6" in second, f"cached protocol not used on reconnect: {second}"

        rows = db._rows("SELECT * FROM elm_protocol_cache WHERE device_id = ?", (device_id,))
        assert len(rows) == 1
        assert rows[0]["protocol"] == "6"
        assert rows[0]["adapter_key"] == f"tcp:127.0.0.1:{server.port}"
        assert load_cached_protocol(device_id, f"tcp:127.0.0.1:{server.port}") == "6"
        assert load_cached_protocol(device_id, "tcp:other:1") is None

        latest = state["latest"]
        assert latest["pids"]["rpm"] == 800.0
        assert latest["source_mode"] == "tcp"
        assert latest["connected"] is True

        client.post(f"/api/devices/{device_id}/telemetry/stop")
    finally:
        server.close()


def test_cached_protocol_that_fails_falls_back_to_auto(client):
    device_id = _device(client)
    server = FakeELM(drop_on_pid_read=None, reject_sp="3").start()
    try:
        key = f"tcp:127.0.0.1:{server.port}"
        cache_protocol(device_id, key, "3")
        assert load_cached_protocol(device_id, key) == "3"
        started = client.post(
            f"/api/devices/{device_id}/telemetry/start",
            json={"mode": "tcp", "host": "127.0.0.1", "tcp_port": server.port, "scenario": "healthy_idle"},
        )
        assert started.status_code == 200, started.text
        deadline = time.time() + 5
        while time.time() < deadline and not server.connections:
            time.sleep(0.05)
        assert server.connections
        commands = [item.upper().replace(" ", "") for item in server.connections[0]]
        assert "ATSP3" in commands
        assert commands.count("ATSP0") >= 1
        assert commands.index("ATSP3") < commands.index("ATSP0")
        assert load_cached_protocol(device_id, key) == "6"
        state = client.get(f"/api/devices/{device_id}/telemetry/state").json()
        assert state["connected"] is True
        client.post(f"/api/devices/{device_id}/telemetry/stop")
    finally:
        server.close()


def test_stop_closes_adapter_and_ends_session(client):
    device_id = _device(client)
    server = FakeELM(drop_on_pid_read=None).start()
    try:
        client.post(
            f"/api/devices/{device_id}/telemetry/start",
            json={"mode": "tcp", "host": "127.0.0.1", "tcp_port": server.port, "scenario": "healthy_idle"},
        )
        deadline = time.time() + 5
        while time.time() < deadline:
            state = client.get(f"/api/devices/{device_id}/telemetry/state").json()
            if state.get("connected") and state["latest"]["pids"].get("rpm") == 800.0:
                break
            time.sleep(0.05)
        assert state["connected"] is True
        session = manager.get(device_id)
        assert session is not None
        assert session.adapter is not None

        stopped = client.post(f"/api/devices/{device_id}/telemetry/stop")
        assert stopped.status_code == 200
        assert manager.get(device_id) is None
        assert session.task is None
        assert session.adapter is None
        after = client.get(f"/api/devices/{device_id}/telemetry/state").json()
        assert after["running"] is False
        rows = client.get(f"/api/devices/{device_id}/telemetry/sessions").json()
        assert rows[0]["ended_at"]
    finally:
        server.close()


def test_serial_without_port_stays_disconnected_without_simulation(client):
    device_id = _device(client)
    started = client.post(
        f"/api/devices/{device_id}/telemetry/start",
        json={"mode": "serial", "scenario": "vacuum_leak_p0171"},
    )
    assert started.status_code == 200
    body = started.json()
    assert body["source_mode"] == "serial"
    assert body["connected"] is False
    assert body["error"]
    time.sleep(0.3)
    state = client.get(f"/api/devices/{device_id}/telemetry/state").json()
    assert state["connected"] is False
    assert state["running"] is True
    assert state["latest"]["connected"] is False
    assert state["latest"]["dtcs"] == []
    assert state["latest"]["pids"].get("rpm") is None
    client.post(f"/api/devices/{device_id}/telemetry/stop")
