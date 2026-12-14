"""Telemetry and Interface Module (T.I.M.) — async OBD-II poller, ELM327, and ring buffer."""

from __future__ import annotations

import asyncio
import re
import socket
import time
from collections import deque
from datetime import datetime, timezone

from app.config import settings
from app.services import runtime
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
        # tick() divides by the poll rate: a zero or negative TIM_OBD_HZ from the
        # environment must not reach the interval or the simulator.
        self.hz = float(hz) if float(hz or 0) > 0 else 8.0
        self.interval = 1.0 / self.hz
        self.ring = RingBuffer(hz=self.hz, seconds=settings.ring_seconds)
        self.sim = DrivewaySimulator(scenario if scenario in SCENARIOS else "healthy_idle", hz=self.hz)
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
        self._link_ticks = 0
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
        if self.mode == "simulator":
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
        if self._link_dropped():
            self._link_ticks += 1
            return await self._publish_link_drop(sample["captured_at"])
        self.connected = True
        self.last_error = None
        self.latest = sample
        self.ring.append(sample)
        self._ticks += 1
        self._link_ticks += 1
        try:
            observe(self.device_id, sample)
        except Exception as exc:  # noqa: BLE001 -- a recorder failure must not stop polling
            self.last_error = f"recorder: {exc}"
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
                try:
                    scene = scene_for_dtcs(sample["dtcs"], sample["pids"])
                except Exception as exc:  # noqa: BLE001 -- an unknown code must not stop polling
                    self.last_error = str(exc)
                else:
                    await bus.publish(self.device_id, scene)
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

    def _link_dropped(self) -> bool:
        """adapter_drop windows: six ticks out of every forty lose the link."""
        return (
            self.mode == "simulator"
            and self.sim.scenario == "adapter_drop"
            and 8 <= (self._link_ticks % 40) < 14
        )

    async def _publish_link_drop(self, captured_at: str) -> bool:
        """The engine keeps running while the ELM327 link is gone. Send nothing
        but an honest disconnected tick: no new data, no ring entry, no DTC churn."""
        self.connected = False
        self.last_error = "ELM327 link dropped"
        payload = {
            "type": "telemetry_tick",
            "device_id": self.device_id,
            "session_id": self.session_id,
            "captured_at": captured_at,
            "pids": self.latest.get("pids") or {},
            "dtcs": list(self.latest.get("dtcs") or []),
            "pending_dtcs": [],
            "scenario": "adapter_drop",
            "source_mode": self.mode,
            "connected": False,
            "error": self.last_error,
        }
        self.latest = payload
        await bus.publish(self.device_id, payload)
        return False

    async def loop(self) -> None:
        while self.running:
            started = time.perf_counter()
            try:
                ok = await self.push_sample()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 -- one bad tick must not end the loop
                self.last_error = str(exc)
                ok = False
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
        self.connected = False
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
            "recording": recording_status(self.device_id),
            "replay": replay_status(self.device_id),
            "scenarios": SCENARIOS,
        }


# ------------------------------------------------------- session recorder ----
#
# Recording is separate from the live poll loop: the poller owns the session it
# created, the recorder only appends rows to it. Every sample that reaches the
# ring buffer also reaches the recorder, which batches (ts, pid, value) rows so
# the write rate never throttles the 8 Hz poll.

def _publish_nowait(device_id: int, payload: dict) -> None:
    """Publishes from sync or async code without owning a loop."""
    coro = _safe_publish(device_id, payload)
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        loop = None
    if loop is not None:
        try:
            loop.create_task(coro)
            return
        except RuntimeError:
            # The loop closed between the check and the call (shutdown).
            coro.close()
            return
    runtime.schedule(coro)


async def _safe_publish(device_id: int, payload: dict) -> None:
    try:
        await bus.publish(int(device_id), payload)
    except Exception:
        # A closed room or a shutting-down loop must never fail a recording.
        pass


class TelemetryRecorder:
    """Writes live samples into telemetry_samples and code transitions into dtc_events."""

    def __init__(self) -> None:
        self.active = False
        self.device_id: int | None = None
        self.session_id: int | None = None
        self.notes = ""
        self.samples_written = 0
        self.started_at: float | None = None
        self.error: str | None = None
        self._owns_session = False
        self._buffer: list[tuple[float, str, float | None]] = []
        self._last_dtcs: set[str] = set()
        self._last_flush = 0.0

    # -- lifecycle -------------------------------------------------------

    def start(self, vehicle_id: int, notes: str = "") -> dict:
        from app import db

        if self.active:
            self.stop()
        session = manager.get(vehicle_id)
        session_id = getattr(session, "session_id", None)
        owns = session_id is None
        if owns:
            session_id = db.create_session(int(vehicle_id), "recording", {"notes": notes}, notes)
        else:
            db.set_session_notes(int(session_id), notes)
        self.active = True
        self.device_id = int(vehicle_id)
        self.session_id = int(session_id)
        self.notes = notes or ""
        self.samples_written = db.count_telemetry_samples(self.session_id) if not owns else 0
        self.started_at = time.time()
        self.error = None
        self._owns_session = owns
        self._buffer = []
        self._last_dtcs = set()
        self._last_flush = self.started_at
        self._publish(recording=True)
        return self.status()

    def stop(self) -> dict:
        if self.active:
            self.flush()
        device_id = self.device_id
        payload = {
            "recording": False,
            "device_id": device_id,
            "session_id": self.session_id,
            "samples": self.samples_written,
            "notes": self.notes,
            "source": "recording",
        }
        if device_id is not None:
            self._publish(recording=False, device=device_id)
        self.active = False
        self.device_id = None
        self.session_id = None
        self.started_at = None
        self._owns_session = False
        self._buffer = []
        self._last_dtcs = set()
        return payload

    def status(self, device_id: int | None = None) -> dict:
        if device_id is not None and self.device_id is not None and int(device_id) != self.device_id:
            return {
                "recording": False,
                "device_id": int(device_id),
                "session_id": None,
                "samples": 0,
                "buffered": 0,
                "notes": "",
                "started_at": None,
                "source": "recording",
            }
        return {
            "recording": bool(self.active),
            "device_id": self.device_id if self.device_id is not None else device_id,
            "session_id": self.session_id,
            "samples": self.samples_written,
            "buffered": len(self._buffer),
            "notes": self.notes,
            "started_at": (
                datetime.fromtimestamp(self.started_at, timezone.utc).isoformat(timespec="seconds")
                if self.started_at is not None
                else None
            ),
            "source": "recording",
        }

    # -- sampling --------------------------------------------------------

    def observe(self, device_id: int, sample: dict) -> None:
        if not self.active or self.device_id is None or int(device_id) != self.device_id:
            return
        ts = time.time()
        pids = sample.get("pids") or {}
        for pid, value in pids.items():
            if value is None:
                continue
            try:
                self._buffer.append((ts, str(pid), float(value)))
            except (TypeError, ValueError):
                continue
        try:
            self._track_dtcs(sample, ts, pids)
        except Exception as exc:  # noqa: BLE001 -- a DB error must not stop the poller
            self.error = str(exc)
        if (
            len(self._buffer) >= settings.record_sample_batch
            or (ts - self._last_flush) >= settings.record_flush_seconds
        ):
            self.flush()

    def _track_dtcs(self, sample: dict, ts: float, pids: dict) -> None:
        from app import db

        if self.session_id is None or self.device_id is None:
            return
        current = {str(code).upper() for code in (sample.get("dtcs") or [])}
        added = current - self._last_dtcs
        cleared = self._last_dtcs - current
        if not added and not cleared:
            return
        freeze = {key: value for key, value in pids.items() if value is not None}
        freeze["captured_at"] = sample.get("captured_at")
        for code in sorted(added):
            db.add_dtc_event(self.session_id, self.device_id, code, "active", freeze, ts)
        for code in sorted(cleared):
            db.add_dtc_event(self.session_id, self.device_id, code, "cleared", freeze, ts)
        self._last_dtcs = current

    def flush(self) -> int:
        from app import db

        if not self._buffer or self.session_id is None:
            self._last_flush = time.time()
            return 0
        batch = self._buffer
        self._buffer = []
        try:
            written = db.add_telemetry_samples(self.session_id, batch)
        except Exception as exc:  # noqa: BLE001 -- keep polling, report honestly
            self.error = str(exc)
            self._last_flush = time.time()
            return 0
        self.samples_written += written
        self._last_flush = time.time()
        if self.active:
            self._publish(recording=True)
        return written

    def _publish(self, recording: bool, device: int | None = None) -> None:
        device_id = device if device is not None else self.device_id
        if device_id is None:
            return
        _publish_nowait(device_id, {
            "type": "recording_state",
            "device_id": int(device_id),
            "session_id": self.session_id,
            "recording": recording,
            "samples": self.samples_written,
        })


recorder = TelemetryRecorder()


def start_recording(vehicle_id: int, notes: str = "") -> dict:
    """Starts recording live telemetry for one vehicle."""
    return recorder.start(vehicle_id, notes)


def stop_recording() -> dict:
    """Flushes and stops the active recording. Safe to call when idle."""
    return recorder.stop()


def recording_status(device_id: int | None = None) -> dict:
    """Current recorder state. Read-only, no I/O."""
    return recorder.status(device_id)


def observe(device_id: int, sample: dict) -> None:
    """Feeds one live sample to the recorder (no-op when not recording)."""
    recorder.observe(device_id, sample)


# ---------------------------------------------------------------- replay ----


class ReplayController:
    def __init__(self) -> None:
        self.device_id: int | None = None
        self.session_id: int | None = None
        self.speed = 1.0
        self.position = 0.0
        self.start_position = 0.0
        self.paused = False
        self.finished = False
        self.active = False
        self.error: str | None = None
        self.ticks = 0
        self.task: asyncio.Task | None = None
        self.stop_requested = False


_replays: dict[int, ReplayController] = {}


async def _wait_if_paused(controller: ReplayController) -> None:
    while controller.paused and not controller.stop_requested:
        await asyncio.sleep(0.05)


async def _sleep_responsive(controller: ReplayController, delay: float) -> None:
    remaining = delay
    while remaining > 0 and not controller.stop_requested:
        step = min(0.05, remaining)
        await asyncio.sleep(step)
        remaining -= step
        if controller.paused:
            await _wait_if_paused(controller)


async def _replay_loop(controller: ReplayController) -> None:
    from app import db

    device_id = int(controller.device_id or 0)
    session_id = int(controller.session_id or 0)
    try:
        rows = db.list_telemetry_samples(session_id)
        events = db.dtc_events_for_session(session_id)
        groups: list[tuple[float, dict]] = []
        for row in rows:
            ts = float(row["ts"])
            if groups and abs(groups[-1][0] - ts) < 1e-6:
                groups[-1][1][row["pid"]] = row["value"]
            else:
                groups.append((ts, {row["pid"]: row["value"]}))
        if not groups:
            return
        start_ts = groups[0][0]
        previous = controller.start_position
        event_cursor = 0
        for ts, pids in groups:
            if controller.stop_requested:
                break
            position = max(0.0, ts - start_ts)
            if position < controller.start_position - 1e-6:
                continue
            delay = (position - previous) / max(0.1, controller.speed)
            previous = position
            if delay > 0:
                await _sleep_responsive(controller, delay)
            if controller.stop_requested:
                break
            await _wait_if_paused(controller)
            if controller.stop_requested:
                break
            controller.position = position
            controller.ticks += 1
            await bus.publish(device_id, {
                "type": "telemetry_tick",
                "device_id": device_id,
                "session_id": session_id,
                "replay": True,
                "position": round(position, 3),
                "captured_at": datetime.fromtimestamp(ts, timezone.utc).isoformat(timespec="milliseconds"),
                "pids": pids,
                "dtcs": [],
                "pending_dtcs": [],
                "connected": True,
                "source_mode": "replay",
            })
            while event_cursor < len(events) and float(events[event_cursor]["ts"]) <= ts:
                event = events[event_cursor]
                event_cursor += 1
                frame = event.get("freeze_frame") or {}
                await bus.publish(device_id, {
                    "type": "dtc_alert",
                    "device_id": device_id,
                    "session_id": session_id,
                    "replay": True,
                    "dtcs": [event["code"]],
                    "code": event["code"],
                    "status": event.get("status"),
                    "freeze_frame": frame,
                    "pids": frame,
                })
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 -- surfaced through replay_status
        controller.error = str(exc)
    finally:
        controller.finished = True
        controller.active = False
        # The replay owned the live picture: hand the room back so a late joiner
        # does not inherit "source_mode: replay" with nothing playing.
        try:
            bus.set_state(device_id, "source_mode", None)
            await bus.publish_state(device_id)
        except Exception:  # noqa: BLE001 -- shutdown must not fail here
            pass


def replay_status(device_id: int | None = None) -> dict:
    """Read-only replay state for one device."""
    if device_id is None:
        return {"active": False, "device_id": None}
    controller = _replays.get(int(device_id))
    if controller is None:
        return {
            "active": False,
            "device_id": int(device_id),
            "session_id": None,
            "position": 0.0,
            "speed": None,
            "paused": False,
            "finished": True,
            "ticks": 0,
            "error": None,
        }
    return {
        "active": controller.active,
        "device_id": controller.device_id,
        "session_id": controller.session_id,
        "position": round(controller.position, 3),
        "speed": controller.speed,
        "paused": controller.paused,
        "finished": controller.finished,
        "ticks": controller.ticks,
        "error": controller.error,
    }


async def replay_session(device_id: int, session_id: int, speed_multiplier: float = 1.0) -> dict:
    """Streams one recorded session back over the garage bus, in real order."""
    from app import db

    session = db.get_session(session_id)
    if session is None or int(session["device_id"]) != int(device_id):
        raise ValueError("Recording session not found for this vehicle")
    if not db.count_telemetry_samples(session_id):
        raise ValueError("That session has no recorded samples")
    await replay_control(device_id, "stop")
    # Live polling and replay both publish telemetry_tick: two streams on one
    # bus would interleave into nonsense. The replay owns the room until it stops.
    await manager.stop(device_id)
    controller = ReplayController()
    controller.device_id = int(device_id)
    controller.session_id = int(session_id)
    controller.speed = max(0.1, min(20.0, float(speed_multiplier or 1.0)))
    controller.active = True
    _replays[int(device_id)] = controller
    controller.task = asyncio.create_task(_replay_loop(controller))
    return replay_status(device_id)


async def replay_control(device_id: int, action: str, position: float | None = None) -> dict:
    """pause / resume / stop / seek on the active replay of one device."""
    controller = _replays.get(int(device_id))
    if controller is None:
        return {
            "active": False,
            "device_id": int(device_id),
            "action": action,
            "detail": "No replay is running",
        }
    action = (action or "").strip().lower()
    if action in {"pause", "resume"} and controller.finished:
        return {
            "active": False,
            "device_id": int(device_id),
            "action": action,
            "detail": "That replay has finished",
        }
    if action == "pause":
        controller.paused = True
    elif action == "resume":
        controller.paused = False
    elif action == "stop":
        controller.stop_requested = True
        controller.paused = False
        await _cancel_task(controller)
        _replays.pop(int(device_id), None)
        return {
            "active": False,
            "device_id": int(device_id),
            "session_id": controller.session_id,
            "position": round(controller.position, 3),
            "action": "stop",
            "detail": "Replay stopped",
        }
    elif action == "seek":
        target = max(0.0, float(position or 0.0))
        speed = controller.speed
        session_id = controller.session_id
        controller.stop_requested = True
        controller.paused = False
        await _cancel_task(controller)
        _replays.pop(int(device_id), None)
        resumed = ReplayController()
        resumed.device_id = int(device_id)
        resumed.session_id = session_id
        resumed.speed = speed
        resumed.start_position = target
        resumed.position = target
        resumed.active = True
        _replays[int(device_id)] = resumed
        resumed.task = asyncio.create_task(_replay_loop(resumed))
        return replay_status(device_id)
    else:
        return {
            "active": controller.active,
            "device_id": int(device_id),
            "action": action,
            "detail": "Unknown replay action",
        }
    return replay_status(device_id)


async def _cancel_task(controller: ReplayController) -> None:
    task = controller.task
    controller.task = None
    controller.active = False
    controller.finished = True
    if task is not None and not task.done():
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        except Exception as exc:  # noqa: BLE001 -- reported through replay_status
            controller.error = str(exc)


async def wait_for_replay(device_id: int, timeout: float = 10.0) -> dict:
    """Waits for the active replay to finish, without owning its event loop."""
    deadline = time.monotonic() + max(0.0, timeout)
    while time.monotonic() < deadline:
        status = replay_status(device_id)
        if status.get("finished") or not status.get("active"):
            return status
        await asyncio.sleep(0.02)
    return replay_status(device_id)


class OBDManager:
    def __init__(self) -> None:
        self.sessions: dict[int, OBDSession] = {}

    def get(self, device_id: int) -> OBDSession | None:
        return self.sessions.get(int(device_id))

    async def start(self, device_id: int, mode: str = "simulator", scenario: str = "healthy_idle", port: str | None = None, host: str | None = None, tcp_port: int = 35000, baud: int = 38400) -> OBDSession:
        await self.stop(device_id)
        # A live poll and a replay cannot share the room.
        await replay_control(device_id, "stop")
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
        if replay_status(device_id).get("active"):
            raise RuntimeError("Stop the replay before injecting a fault")
        session = self.get(device_id)
        if session is None or session.mode != "simulator":
            raise RuntimeError("Start the driveway simulator before injecting a fault")
        session.sim.set_scenario(scenario)
        session._last_dtcs = None
        await session.push_sample()
        return session

    async def clear_faults(self, device_id: int) -> OBDSession:
        if replay_status(device_id).get("active"):
            raise RuntimeError("Stop the replay before clearing faults")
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
        for controller in list(_replays.values()):
            controller.stop_requested = True
            if controller.task is not None and not controller.task.done():
                controller.task.cancel()
        _replays.clear()
        recorder.stop()
        # The host microphone thread is a daemon reader: stop it so shutdown
        # leaves no open input stream behind.
        from app.services.extensions.voice import stop_host_listener

        stop_host_listener()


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
