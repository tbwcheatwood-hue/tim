"""Telemetry and Interface Module (T.I.M.) — async OBD-II poller, ELM327, and ring buffer."""

from __future__ import annotations

import asyncio
import re
import socket
import time
from collections import deque
from datetime import datetime, timezone

from app.config import settings
from app.services.extensions import telemetry_recording
from app.services.extensions.obd_simulator import PID_KEYS, SCENARIOS, DrivewaySimulator, ReplaySource
from app.services.garage_bus import bus

_HEX = re.compile(r"[0-9A-Fa-f]{2}")
PID_ORDER = ("0C", "05", "0F", "06", "07", "14", "15", "10", "0E", "11", "04", "42", "0D")

# Reconnect delays grow from 0.5s to 10s (0.5, 1, 2, 4, 8, 10, ...).
BACKOFF_BASE = 0.5
BACKOFF_MAX = 10.0

_PROTOCOL_CACHE_SCHEMA = (
    "CREATE TABLE IF NOT EXISTS elm_protocol_cache ("
    "device_id INTEGER NOT NULL REFERENCES devices(id) ON DELETE CASCADE, "
    "adapter_key TEXT NOT NULL, "
    "protocol TEXT NOT NULL, "
    "updated_at TEXT NOT NULL, "
    "PRIMARY KEY (device_id, adapter_key))"
)


def load_cached_protocol(device_id: int, adapter_key: str) -> str | None:
    """Protocol detected on an earlier connection for this vehicle and adapter."""
    from app import db

    try:
        with db._lock:
            conn = db._connect()
            try:
                conn.execute(_PROTOCOL_CACHE_SCHEMA)
                row = conn.execute(
                    "SELECT protocol FROM elm_protocol_cache WHERE device_id = ? AND adapter_key = ?",
                    (int(device_id), str(adapter_key)),
                ).fetchone()
                return str(row["protocol"]) if row and row["protocol"] else None
            finally:
                conn.close()
    except Exception:
        return None


def cache_protocol(device_id: int, adapter_key: str, protocol: str | None) -> None:
    """Remember the detected ELM327 protocol so a reconnect skips auto-detection."""
    from app import db

    if not protocol:
        return
    try:
        with db._lock:
            conn = db._connect()
            try:
                conn.execute(_PROTOCOL_CACHE_SCHEMA)
                conn.execute(
                    "INSERT INTO elm_protocol_cache (device_id, adapter_key, protocol, updated_at) "
                    "VALUES (?, ?, ?, ?) ON CONFLICT(device_id, adapter_key) DO UPDATE SET "
                    "protocol = excluded.protocol, updated_at = excluded.updated_at",
                    (int(device_id), str(adapter_key), str(protocol), datetime.now(timezone.utc).isoformat(timespec="seconds")),
                )
                conn.commit()
            finally:
                conn.close()
    except Exception:
        pass


def empty_pids() -> dict:
    return {key: None for key in PID_KEYS}


def decode_pid_value(pid: str, data: bytes) -> tuple[str, float] | None:
    if not data:
        return None
    a = data[0]
    b = data[1] if len(data) > 1 else 0
    pid = pid.upper()
    table = {
        "04": ("load_pct", a * 100 / 255),
        "05": ("coolant_temp_c", a - 40),
        "06": ("stft_b1", (a - 128) * 100 / 128),
        "07": ("ltft_b1", (a - 128) * 100 / 128),
        "0C": ("rpm", ((a * 256) + b) / 4),
        "0D": ("vehicle_speed_kph", float(a)),
        "0E": ("timing_advance_deg", a / 2 - 64),
        "0F": ("intake_temp_c", a - 40),
        "10": ("maf_gs", ((a * 256) + b) / 100),
        "11": ("throttle_pct", a * 100 / 255),
        "14": ("o2_b1s1_v", a / 200),
        "15": ("o2_b1s2_v", a / 200),
        "42": ("battery_v", ((a * 256) + b) / 1000),
    }
    found = table.get(pid)
    if not found:
        return None
    return found[0], round(float(found[1]), 3)


def decode_dtc_bytes(data: bytes) -> list[str]:
    systems = "PCBU"
    codes: list[str] = []
    for index in range(0, len(data) - 1, 2):
        a = data[index]
        b = data[index + 1]
        if a == 0 and b == 0:
            continue
        code = (
            f"{systems[(a >> 6) & 0x3]}"
            f"{(a >> 4) & 0x3:X}{a & 0xF:X}{(b >> 4) & 0xF:X}{b & 0xF:X}"
        )
        if code not in codes:
            codes.append(code)
    return codes


def parse_mode01(raw: str) -> tuple[str, float] | None:
    upper = raw.upper()
    if "NO DATA" in upper or "UNABLE" in upper or "ERROR" in upper:
        return None
    tokens = _HEX.findall(raw)
    for index, token in enumerate(tokens):
        if token.upper() == "41" and index + 2 < len(tokens):
            pid = tokens[index + 1].upper()
            data = bytes(int(item, 16) for item in tokens[index + 2 : index + 4])
            return decode_pid_value(pid, data)
    return None


def parse_dtcs(raw: str) -> list[str]:
    tokens = _HEX.findall(raw)
    data: list[int] = []
    for index, token in enumerate(tokens):
        if token.upper() == "43":
            data = [int(item, 16) for item in tokens[index + 1 :]]
            break
    return decode_dtc_bytes(bytes(data))


class RingBuffer:
    def __init__(self, hz: float = 8.0, seconds: int = 300) -> None:
        self.hz = hz
        self.seconds = seconds
        self.maxlen = max(1, int(hz * seconds))
        self._items: deque = deque(maxlen=self.maxlen)

    def append(self, sample: dict) -> None:
        self._items.append(sample)

    def snapshot(self) -> list[dict]:
        return list(self._items)

    def __len__(self) -> int:
        return len(self._items)


class ELM327Client:
    """Raw ELM327 session over USB serial, RFCOMM, or Wi-Fi TCP."""

    def __init__(self, preferred_protocol: str | None = None) -> None:
        self.ser = None
        self.sock: socket.socket | None = None
        self.cache = empty_pids()
        self.dtcs: list[str] = []
        self.preferred_protocol = preferred_protocol
        self.protocol: str | None = None

    def connect_serial(self, port: str, baud: int = 38400, preferred_protocol: str | None = None) -> None:
        try:
            import serial
        except ImportError as exc:
            raise RuntimeError("pyserial is not installed") from exc
        self.ser = serial.Serial(port, baudrate=baud, timeout=0.8)
        try:
            self._initialize(preferred_protocol if preferred_protocol is not None else self.preferred_protocol)
        except Exception:
            self.close()
            raise

    def connect_tcp(
        self,
        host: str,
        port: int = 35000,
        preferred_protocol: str | None = None,
        timeout: float = 2.5,
    ) -> None:
        self.sock = socket.create_connection((host, port), timeout=timeout)
        self.sock.settimeout(0.8)
        try:
            self._initialize(preferred_protocol if preferred_protocol is not None else self.preferred_protocol)
        except Exception:
            self.close()
            raise

    def close(self) -> None:
        if self.ser is not None:
            try:
                self.ser.close()
            except Exception:
                pass
            self.ser = None
        if self.sock is not None:
            try:
                self.sock.close()
            except Exception:
                pass
            self.sock = None

    def _write(self, command: str) -> None:
        payload = (command.strip() + "\r").encode("ascii", "ignore")
        if self.ser is not None:
            self.ser.reset_input_buffer()
            self.ser.write(payload)
            return
        if self.sock is not None:
            self.sock.sendall(payload)
            return
        raise ConnectionError("ELM327 adapter is not connected")

    def _read_until_prompt(self) -> str:
        chunks: list[str] = []
        deadline = time.time() + 1.4
        while time.time() < deadline:
            if self.ser is not None:
                waiting = self.ser.in_waiting or 1
                blob = self.ser.read(waiting)
                if not blob:
                    continue
            elif self.sock is not None:
                try:
                    blob = self.sock.recv(256)
                except (socket.timeout, TimeoutError):
                    blob = b""
                if blob == b"":
                    # recv returns b"" on a closed peer: drop the dead connection now.
                    raise ConnectionError("ELM327 connection closed")
            else:
                break
            chunks.append(blob.decode("ascii", "ignore"))
            if ">" in chunks[-1]:
                break
        return "".join(chunks)

    @staticmethod
    def parse_protocol(raw: str) -> str | None:
        """Read the protocol number from an ELM327 ``ATDPN`` reply (for example ``A6`` to ``6``)."""
        lines = [line.replace(">", "").strip() for line in raw.replace("\r", "\n").split("\n")]
        for line in reversed([item for item in lines if item]):
            upper = line.upper()
            if upper in {"OK", "SEARCHING", "SEARCHING..."} or "ELM327" in upper or upper.startswith("AT"):
                continue
            compact = re.sub(r"[^0-9A-C]", "", upper)
            if not compact or compact == "0":
                continue
            if len(compact) > 1 and compact[0] == "A":
                compact = compact[1:]
            protocol = compact[-1]
            return None if protocol == "0" else protocol
        return None

    def _probe_supported_pids(self) -> bool:
        self._write("0100")
        reply = self._read_until_prompt().upper()
        if "NO DATA" in reply or "UNABLE" in reply or "ERROR" in reply:
            return False
        tokens = _HEX.findall(reply)
        return any(token == "41" for token in tokens[:3])

    def _initialize(self, preferred_protocol: str | None = None) -> str | None:
        for command in ("ATZ", "ATE0", "ATL0", "ATS0", "ATH0"):
            self._write(command)
            self._read_until_prompt()
        protocol: str | None = None
        if preferred_protocol:
            # Ask for the protocol this adapter answered on last time, then confirm it still works.
            self._write(f"ATSP{preferred_protocol}")
            self._read_until_prompt()
            if self._probe_supported_pids():
                self._write("ATDPN")
                protocol = self.parse_protocol(self._read_until_prompt()) or preferred_protocol
            else:
                self._write("ATSP0")
                self._read_until_prompt()
        if protocol is None:
            self._write("ATSP0")
            self._read_until_prompt()
            self._probe_supported_pids()
            self._write("ATDPN")
            protocol = self.parse_protocol(self._read_until_prompt())
        self.protocol = protocol
        return protocol

    def read_pid(self, pid: str) -> None:
        self._write("01" + pid)
        parsed = parse_mode01(self._read_until_prompt())
        if parsed:
            key, value = parsed
            self.cache[key] = value

    def read_dtcs(self) -> None:
        self._write("03")
        self.dtcs = parse_dtcs(self._read_until_prompt())

    def read_next(self, cursor: int) -> dict:
        pid = PID_ORDER[cursor % len(PID_ORDER)]
        self.read_pid(pid)
        if cursor % 8 == 0:
            self.read_dtcs()
        return {"pids": dict(self.cache), "dtcs": list(self.dtcs), "pending_dtcs": []}


class PythonOBDAdapter:
    """python-obd session. Used when the package is installed and a serial port opens."""

    COMMANDS = (
        ("RPM", "rpm"),
        ("COOLANT_TEMP", "coolant_temp_c"),
        ("INTAKE_TEMP", "intake_temp_c"),
        ("SHORT_FUEL_TRIM_1", "stft_b1"),
        ("LONG_FUEL_TRIM_1", "ltft_b1"),
        ("O2_B1S1", "o2_b1s1_v"),
        ("O2_B1S2", "o2_b1s2_v"),
        ("MAF", "maf_gs"),
        ("TIMING_ADVANCE", "timing_advance_deg"),
        ("THROTTLE_POS", "throttle_pct"),
        ("ENGINE_LOAD", "load_pct"),
        ("CONTROL_MODULE_VOLTAGE", "battery_v"),
        ("SPEED", "vehicle_speed_kph"),
    )

    def __init__(self) -> None:
        self.conn = None
        self.cache = empty_pids()
        self.dtcs: list[str] = []
        self._cursor = 0

    def connect(self, port: str, baud: int) -> None:
        import obd

        self.conn = obd.OBD(port, baudrate=baud, fast=False, timeout=1.5)
        if not self.conn.is_connected():
            self.close()
            raise ConnectionError(f"python-obd could not open {port}")

    def close(self) -> None:
        if self.conn is not None:
            try:
                self.conn.close()
            except Exception:
                pass
            self.conn = None

    def _magnitude(self, value):
        if hasattr(value, "magnitude"):
            return float(value.magnitude)
        if isinstance(value, (int, float)):
            return float(value)
        return None

    def read_next(self, cursor: int) -> dict:
        import obd

        name, key = self.COMMANDS[cursor % len(self.COMMANDS)]
        command = getattr(obd.commands, name, None)
        if command is not None and self.conn is not None:
            response = self.conn.query(command)
            if not response.is_null():
                number = self._magnitude(response.value)
                if number is not None:
                    self.cache[key] = round(number, 3)
        if cursor % 8 == 0 and self.conn is not None:
            dtc_response = self.conn.query(obd.commands.GET_DTC)
            codes: list[str] = []
            if not dtc_response.is_null() and dtc_response.value:
                for code, _desc in dtc_response.value:
                    codes.append(str(code))
            self.dtcs = codes
        return {"pids": dict(self.cache), "dtcs": list(self.dtcs), "pending_dtcs": []}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


class OBDSession:
    def __init__(
        self,
        device_id: int,
        mode: str,
        scenario: str,
        port: str | None,
        host: str | None,
        tcp_port: int,
        baud: int,
        hz: float,
        replay_recording_id: int | None = None,
        replay_speed: float = 1.0,
        replay_start_s: float = 0.0,
    ) -> None:
        self.device_id = int(device_id)
        self.mode = mode
        self.port = port
        self.host = host
        self.tcp_port = tcp_port
        self.baud = baud
        self.hz = hz
        self.interval = 1.0 / hz
        self.ring = RingBuffer(hz=hz, seconds=settings.ring_seconds)
        self.replay_recording_id = int(replay_recording_id) if mode == "replay" and replay_recording_id is not None else None
        self.replay_speed = float(replay_speed)
        self.replay_start_s = float(replay_start_s)
        if mode == "replay":
            if self.replay_recording_id is None:
                raise ValueError("A recording id is required for replay")
            self.sim = ReplaySource(
                self.replay_recording_id,
                speed=self.replay_speed,
                start_s=self.replay_start_s,
                hz=hz,
            )
        else:
            self.sim = DrivewaySimulator(scenario if scenario in SCENARIOS else "healthy_idle", hz=hz)
        self.adapter = None
        self.adapter_kind = None
        self.running = False
        self.connected = mode in {"simulator", "replay"}
        self.last_error: str | None = None
        self.session_id: int | None = None
        self.task: asyncio.Task | None = None
        self.latest = {
            "captured_at": _now(),
            "pids": empty_pids(),
            "dtcs": [],
            "pending_dtcs": [],
            "scenario": self.sim.scenario if mode == "simulator" else None,
            "source_mode": mode,
            "connected": self.connected,
        }
        self._last_dtcs: tuple | None = None
        self._cursor = 0
        self._retries = 0
        self._ticks = 0
        self._freeze_frames: dict[str, dict] = {}

    @staticmethod
    def backoff_delay(retries: int) -> float:
        if retries < 1:
            return 0.0
        return min(BACKOFF_MAX, BACKOFF_BASE * (2 ** min(retries - 1, 10)))

    def adapter_key(self) -> str:
        """Stable key for the protocol cache: one entry per vehicle and adapter."""
        if self.mode == "tcp":
            return f"tcp:{self.host or ''}:{self.tcp_port}"
        if self.mode in {"serial", "rfcomm", "auto"}:
            return f"{self.mode}:{self.port or ''}@{self.baud}"
        return self.mode

    def _remember_protocol(self, client: ELM327Client) -> None:
        protocol = getattr(client, "protocol", None)
        if protocol:
            cache_protocol(self.device_id, self.adapter_key(), protocol)

    async def open_adapter(self) -> None:
        if self.mode in {"simulator", "replay"}:
            self.connected = True
            self.adapter = None
            return
        if self.mode == "tcp":
            if not self.host:
                raise RuntimeError("A Wi-Fi adapter host is required")
            client = ELM327Client(preferred_protocol=load_cached_protocol(self.device_id, self.adapter_key()))
            await asyncio.to_thread(client.connect_tcp, self.host, self.tcp_port)
            self._remember_protocol(client)
            self.adapter = client
            self.adapter_kind = "elm-tcp"
            self.connected = True
            return
        if self.mode not in {"serial", "rfcomm", "auto"}:
            raise RuntimeError(f"Unknown OBD mode: {self.mode}")
        if not self.port:
            # Test mode must be chosen on purpose. An adapter session never
            # falls back to simulated data.
            raise RuntimeError("A serial or RFCOMM port is required. Choose Test mode (simulator) to use simulated data.")
        try:
            import obd  # noqa: F401

            adapter = PythonOBDAdapter()
            await asyncio.to_thread(adapter.connect, self.port, self.baud)
            self.adapter = adapter
            self.adapter_kind = "python-obd"
            self.connected = True
            return
        except ImportError:
            pass
        except Exception as exc:
            self.last_error = str(exc)
        client = ELM327Client(preferred_protocol=load_cached_protocol(self.device_id, self.adapter_key()))
        await asyncio.to_thread(client.connect_serial, self.port, self.baud)
        self._remember_protocol(client)
        self.adapter = client
        self.adapter_kind = "elm-serial"
        self.connected = True

    async def read_sample(self) -> dict:
        if self.mode in {"simulator", "replay"}:
            self.connected = True
            return self.sim.tick()
        if self.adapter is None:
            raise ConnectionError(self.last_error or "OBD adapter is not connected")
        cursor = self._cursor
        self._cursor += 1
        sample = await asyncio.to_thread(self.adapter.read_next, cursor)
        self.connected = True
        self.last_error = None
        self._retries = 0
        return sample

    async def reconnect(self) -> None:
        self.connected = False
        self._retries += 1
        if self.adapter is not None:
            # Release the dead socket or serial port before waiting to retry.
            await asyncio.to_thread(self.adapter.close)
            self.adapter = None
        delay = self.backoff_delay(self._retries)
        if delay > 0:
            await asyncio.sleep(delay)
        try:
            await self.open_adapter()
        except Exception as exc:
            self.last_error = str(exc)
            self.connected = False

    async def push_sample(self) -> bool:
        try:
            raw = await self.read_sample()
        except Exception as exc:
            self.connected = False
            self.last_error = str(exc)
            payload = {
                "type": "telemetry_tick",
                "device_id": self.device_id,
                "session_id": self.session_id,
                "captured_at": _now(),
                "pids": self.latest["pids"],
                "dtcs": [],
                "pending_dtcs": [],
                "scenario": None,
                "source_mode": self.mode,
                "connected": False,
                "error": self.last_error,
            }
            self.latest = payload
            await bus.publish(self.device_id, payload)
            return False
        sample = {
            "captured_at": _now(),
            "pids": raw["pids"],
            "dtcs": list(raw.get("dtcs") or []),
            "pending_dtcs": list(raw.get("pending_dtcs") or []),
            "scenario": self.sim.scenario if self.mode == "simulator" else None,
            "source_mode": self.mode,
            "connected": True,
        }
        current = tuple(sample["dtcs"])
        changed = current != self._last_dtcs
        if changed:
            self._last_dtcs = current
            if sample["dtcs"]:
                # Freeze frame: the readings at the moment the code first appeared.
                for code in sample["dtcs"]:
                    self._freeze_frames.setdefault(code, {"pids": dict(sample["pids"]), "t": sample["captured_at"]})
            else:
                self._freeze_frames.clear()
        if self._freeze_frames:
            sample["freeze_frames"] = {code: dict(frame) for code, frame in self._freeze_frames.items()}
        self.latest = sample
        self.ring.append(sample)
        self._ticks += 1
        telemetry_recording.record_sample(self.device_id, sample["pids"], sample["dtcs"])
        await bus.publish(
            self.device_id,
            {"type": "telemetry_tick", "device_id": self.device_id, "session_id": self.session_id, **sample},
        )
        if changed and sample["dtcs"]:
            await bus.publish(
                self.device_id,
                {
                    "type": "dtc_alert",
                    "device_id": self.device_id,
                    "dtcs": sample["dtcs"],
                    "pids": sample["pids"],
                    "freeze_frames": {code: dict(frame) for code, frame in self._freeze_frames.items()},
                },
            )
        return True

    async def loop(self) -> None:
        while self.running:
            started = time.perf_counter()
            ok = await self.push_sample()
            if not ok and self.mode not in {"simulator", "replay"}:
                await self.reconnect()
                continue
            elapsed = time.perf_counter() - started
            await asyncio.sleep(max(0.0, self.interval - elapsed))

    async def start(self) -> None:
        from app import db

        summary = {
            "scenario": self.sim.scenario if self.mode == "simulator" else None,
            "port": self.port,
            "host": self.host,
        }
        if self.mode == "replay":
            summary.update(
                {
                    "recording_id": self.replay_recording_id,
                    "speed": self.sim.speed,
                    "start_s": self.replay_start_s,
                }
            )
        self.session_id = db.create_session(self.device_id, self.mode, summary)
        self.running = True
        try:
            await self.open_adapter()
        except Exception as exc:
            self.last_error = str(exc)
            self.connected = False
        await self.push_sample()
        self.task = asyncio.create_task(self.loop())

    async def stop(self) -> None:
        from app import db

        self.running = False
        task = self.task
        self.task = None
        if task is not None:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        if self.adapter is not None:
            await asyncio.to_thread(self.adapter.close)
            self.adapter = None
        try:
            telemetry_recording.stop_recording(self.device_id)
        except Exception:
            pass
        if self.session_id:
            db.end_session(
                self.session_id,
                {
                    "ticks": self._ticks,
                    "scenario": self.sim.scenario if self.mode == "simulator" else None,
                    "last_dtcs": list(self.latest.get("dtcs") or []),
                    "error": self.last_error,
                },
            )

    def state(self) -> dict:
        payload = {
            "running": self.running,
            "connected": self.connected,
            "mode": self.mode,
            "scenario": self.sim.scenario if self.mode == "simulator" else None,
            "source_mode": self.mode,
            "session_id": self.session_id,
            "adapter": self.adapter_kind,
            "error": self.last_error,
            "ring_samples": len(self.ring),
            "latest": self.latest,
            "scenarios": SCENARIOS,
        }
        recording = telemetry_recording.active_recording(self.device_id)
        if recording is not None:
            payload["recording"] = recording
        if self.mode == "replay":
            payload["replay"] = {
                "recording_id": self.replay_recording_id,
                "speed": self.sim.speed,
                "t": round(self.sim.t, 3),
                "duration_s": round(self.sim.span, 3),
            }
        return payload


class OBDManager:
    def __init__(self) -> None:
        self.sessions: dict[int, OBDSession] = {}

    def get(self, device_id: int) -> OBDSession | None:
        return self.sessions.get(int(device_id))

    async def start(self, device_id: int, mode: str = "simulator", scenario: str = "healthy_idle", port: str | None = None, host: str | None = None, tcp_port: int = 35000, baud: int = 38400) -> OBDSession:
        await self.stop(device_id)
        if mode == "replay":
            raise ValueError("Use start_replay to play a recording")
        if scenario not in SCENARIOS:
            raise ValueError(f"Unknown scenario: {scenario}")
        session = OBDSession(device_id, mode, scenario, port, host, tcp_port, baud, settings.poll_hz)
        self.sessions[int(device_id)] = session
        await session.start()
        return session

    async def start_replay(self, device_id: int, recording_id: int, speed: float = 1.0, start_s: float = 0.0) -> OBDSession:
        """Play a recorded session through a normal OBDSession."""
        recording = telemetry_recording.get_recording(int(recording_id))
        if not recording or int(recording["device_id"]) != int(device_id):
            raise LookupError("Recording not found for this device")
        await self.stop(device_id)
        session = OBDSession(
            device_id,
            "replay",
            "healthy_idle",
            None,
            None,
            35000,
            38400,
            settings.poll_hz,
            replay_recording_id=int(recording_id),
            replay_speed=float(speed),
            replay_start_s=float(start_s),
        )
        self.sessions[int(device_id)] = session
        await session.start()
        return session

    async def stop(self, device_id: int) -> None:
        session = self.sessions.pop(int(device_id), None)
        if session is not None:
            await session.stop()

    async def set_scenario(self, device_id: int, scenario: str) -> OBDSession:
        session = self.get(device_id)
        if session is None or session.mode != "simulator":
            raise RuntimeError("Start the driveway simulator before injecting a fault")
        session.sim.set_scenario(scenario)
        session._last_dtcs = None
        await session.push_sample()
        return session

    async def clear_faults(self, device_id: int) -> OBDSession:
        session = self.get(device_id)
        if session is None:
            raise RuntimeError("No telemetry session is running")
        if session.mode == "simulator":
            session.sim.clear_faults()
        elif session.mode == "replay":
            if hasattr(session.sim, "clear_faults"):
                session.sim.clear_faults()
        elif session.adapter is not None:
            await asyncio.to_thread(_clear_codes, session.adapter)
        session._last_dtcs = None
        await session.push_sample()
        return session

    def reset(self) -> None:
        for session in list(self.sessions.values()):
            session.running = False
            if session.task is not None and not session.task.done():
                session.task.cancel()
        self.sessions.clear()
        try:
            telemetry_recording.stop_all_recordings()
        except Exception:
            pass


def _clear_codes(adapter) -> None:
    if isinstance(adapter, ELM327Client):
        adapter._write("04")
        adapter._read_until_prompt()
        adapter.dtcs = []
        return
    if isinstance(adapter, PythonOBDAdapter) and adapter.conn is not None:
        import obd

        adapter.conn.query(obd.commands.CLEAR_DTC)
        adapter.dtcs = []


manager = OBDManager()
