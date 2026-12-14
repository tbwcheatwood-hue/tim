"""Telemetry and Interface Module (T.I.M.) — async OBD-II poller, ELM327, and ring buffer."""

from __future__ import annotations

import asyncio
import re
import socket
import time
from collections import deque
from datetime import datetime, timezone

from app.config import settings
from app.services.diagnostic_service import scene_for_dtcs
from app.services.extensions.obd_simulator import PID_KEYS, SCENARIOS, DrivewaySimulator
from app.services.garage_bus import bus

_HEX = re.compile(r"[0-9A-Fa-f]{2}")
PID_ORDER = ("0C", "05", "0F", "06", "07", "14", "15", "10", "0E", "11", "04", "42", "0D")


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

    def __init__(self) -> None:
        self.ser = None
        self.sock: socket.socket | None = None
        self.cache = empty_pids()
        self.dtcs: list[str] = []

    def connect_serial(self, port: str, baud: int = 38400) -> None:
        try:
            import serial
        except ImportError as exc:
            raise RuntimeError("pyserial is not installed") from exc
        self.ser = serial.Serial(port, baudrate=baud, timeout=0.8)
        self._initialize()

    def connect_tcp(self, host: str, port: int = 35000) -> None:
        self.sock = socket.create_connection((host, port), timeout=2.5)
        self.sock.settimeout(0.8)
        self._initialize()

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
            elif self.sock is not None:
                try:
                    blob = self.sock.recv(256)
                except socket.timeout:
                    blob = b""
            else:
                break
            if not blob:
                continue
            chunks.append(blob.decode("ascii", "ignore"))
            if ">" in chunks[-1]:
                break
        return "".join(chunks)

    def _initialize(self) -> None:
        for command in ("ATZ", "ATE0", "ATL0", "ATS0", "ATH0", "ATSP0"):
            self._write(command)
            self._read_until_prompt()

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
        self.sim = DrivewaySimulator(scenario if scenario in SCENARIOS else "healthy_idle", hz=hz)
        self.adapter = None
        self.adapter_kind = None
        self.running = False
        self.connected = mode == "simulator"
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

    async def open_adapter(self) -> None:
        if self.mode == "simulator":
            self.connected = True
            self.adapter = None
            return
        if self.mode == "tcp":
            if not self.host:
                raise RuntimeError("A Wi-Fi adapter host is required")
            client = ELM327Client()
            await asyncio.to_thread(client.connect_tcp, self.host, self.tcp_port)
            self.adapter = client
            self.adapter_kind = "elm-tcp"
            self.connected = True
            return
        if self.mode not in {"serial", "rfcomm", "auto"}:
            raise RuntimeError(f"Unknown OBD mode: {self.mode}")
        if not self.port:
            if self.mode == "auto":
                self.mode = "simulator"
                self.connected = True
                return
            raise RuntimeError("A serial or RFCOMM port is required")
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
        client = ELM327Client()
        await asyncio.to_thread(client.connect_serial, self.port, self.baud)
        self.adapter = client
        self.adapter_kind = "elm-serial"
        self.connected = True

    async def read_sample(self) -> dict:
        if self.mode == "simulator" or self.adapter is None and self.mode == "simulator":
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
        delay = min(10.0, float(2 ** min(self._retries, 3)))
        await asyncio.sleep(delay)
        if self.adapter is not None:
            await asyncio.to_thread(self.adapter.close)
            self.adapter = None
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
        self.latest = sample
        self.ring.append(sample)
        self._ticks += 1
        await bus.publish(
            self.device_id,
            {"type": "telemetry_tick", "device_id": self.device_id, "session_id": self.session_id, **sample},
        )
        current = tuple(sample["dtcs"])
        if current != self._last_dtcs:
            self._last_dtcs = current
            if sample["dtcs"]:
                await bus.publish(
                    self.device_id,
                    {
                        "type": "dtc_alert",
                        "device_id": self.device_id,
                        "dtcs": sample["dtcs"],
                        "pids": sample["pids"],
                    },
                )
                await bus.publish(self.device_id, scene_for_dtcs(sample["dtcs"], sample["pids"]))
            else:
                await bus.publish(
                    self.device_id,
                    {
                        "type": "scene_command",
                        "explode": None,
                        "highlight": [],
                        "focus": None,
                        "isolate": None,
                        "torque_sequence": False,
                        "view": None,
                        "dtcs": [],
                    },
                )
        return True

    async def loop(self) -> None:
        while self.running:
            started = time.perf_counter()
            ok = await self.push_sample()
            if not ok and self.mode != "simulator":
                await self.reconnect()
                continue
            elapsed = time.perf_counter() - started
            await asyncio.sleep(max(0.0, self.interval - elapsed))

    async def start(self) -> None:
        from app import db

        self.session_id = db.create_session(
            self.device_id,
            self.mode,
            {"scenario": self.sim.scenario if self.mode == "simulator" else None, "port": self.port, "host": self.host},
        )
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
        return {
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


class OBDManager:
    def __init__(self) -> None:
        self.sessions: dict[int, OBDSession] = {}

    def get(self, device_id: int) -> OBDSession | None:
        return self.sessions.get(int(device_id))

    async def start(self, device_id: int, mode: str = "simulator", scenario: str = "healthy_idle", port: str | None = None, host: str | None = None, tcp_port: int = 35000, baud: int = 38400) -> OBDSession:
        await self.stop(device_id)
        if scenario not in SCENARIOS:
            raise ValueError(f"Unknown scenario: {scenario}")
        session = OBDSession(device_id, mode, scenario, port, host, tcp_port, baud, settings.poll_hz)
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
