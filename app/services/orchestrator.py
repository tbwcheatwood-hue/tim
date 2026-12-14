"""Telemetry and Interface Module (T.I.M.) — cross-layer snapshot orchestration and tool calling."""

from __future__ import annotations

import asyncio
import json
from typing import Any

from app import db
from app.services import llm_client
from app.services.ai_manager import SHOP_FLOOR_PROMPT
from app.services.diagnostic_service import diagnose
from app.services.extensions.obd import manager
from app.services.garage_bus import bus

MAX_TOOL_TURNS = 4
MAX_TOOL_CALLS = 8


def public_diagnosis(result: dict) -> dict:
    return {
        "snapshot_id": result["snapshot_id"],
        "source": result["source"],
        "summary": result["summary"],
        "root_causes": result["root_causes"],
        "suspect_meshes": result["suspect_meshes"],
        "verification_tests": result["verification_tests"],
        "prompt": result["prompt"],
        "llm_narrative_md": result["llm_narrative_md"],
        "markdown": result["markdown"],
        "dtcs": result["dtcs"],
        "latest_pids": result["latest_pids"],
        "ring_sample_count": result["ring_sample_count"],
        "scene_command": result["scene_command"],
    }


async def take_snapshot(device_id: int, trigger_reason: str = "manual") -> dict:
    session = manager.get(device_id)
    samples = session.ring.snapshot() if session else []
    dtcs = list((session.latest.get("dtcs") or []) if session else [])
    session_id = session.session_id if session else None
    result = await asyncio.to_thread(diagnose, device_id, samples, dtcs, trigger_reason, session_id)
    payload = public_diagnosis(result)
    await bus.publish(device_id, {"type": "ai_diagnosis", "device_id": device_id, "diagnosis": payload})
    await bus.publish(device_id, result["scene_command"])
    return payload


# ------------------------------------------------------------- tool calling ----

TOOL_SCHEMAS: list[dict] = [
    {
        "type": "function",
        "function": {
            "name": "get_live_pids",
            "description": "Read current OBD-II PID values from the running vehicle.",
            "parameters": {
                "type": "object",
                "properties": {
                    "pids": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "PID keys such as rpm, stft_b1, ltft_b1, maf_gs, coolant_temp_c, o2_b1s1_v.",
                    }
                },
                "required": ["pids"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_active_dtcs",
            "description": "List the trouble codes active on the vehicle right now.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "lookup_spec",
            "description": "Look up a verified torque, fluid, capacity, or part spec from the service manual.",
            "parameters": {
                "type": "object",
                "properties": {
                    "vehicle_id": {"type": "string", "description": "Vehicle/device id."},
                    "query": {"type": "string", "description": "Plain-language spec name."},
                },
                "required": ["vehicle_id", "query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "open_manual_page",
            "description": "Open a service-manual page in the docked viewer and highlight a term.",
            "parameters": {
                "type": "object",
                "properties": {
                    "manual_id": {"type": "string"},
                    "page_num": {"type": "integer"},
                    "highlight_term": {"type": "string"},
                },
                "required": ["manual_id", "page_num"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "focus_3d_part",
            "description": "Move the 3D lab camera to a part and mark it by fault severity.",
            "parameters": {
                "type": "object",
                "properties": {
                    "part_id": {"type": "string", "description": "Mesh name such as maf_sensor or injector_3."},
                    "explode": {"type": "boolean"},
                    "fault_level": {"type": "string", "enum": ["critical", "warning", "info"]},
                },
                "required": ["part_id"],
            },
        },
    },
]


def _live_session(device_id: int):
    return manager.get(device_id)


def _specs_fallback(device_id: int, query: str, limit: int) -> list[dict]:
    words = {word for word in query.lower().replace("_", " ").split() if word}
    rows: list[dict] = []
    for row in db.list_vehicle_specs(device_id):
        key = f"{row['spec_key']} {row['category']}".lower()
        if not words or any(word in key for word in words):
            rows.append(row)
    for row in db.list_specs(device_id):
        if any(word in row["name"].lower() for word in words) or not words:
            rows.append(row)
    return rows[:limit]


async def run_tool(device_id: int, name: str, arguments: dict | None = None) -> dict:
    """Runs one model tool call against real state. Never invents a result."""
    args = arguments or {}
    if name == "get_live_pids":
        session = _live_session(device_id)
        live = (session.latest.get("pids") if session else None) or {}
        wanted = [pid for pid in (args.get("pids") or []) if isinstance(pid, str)] or list(live)
        return {
            "ok": True,
            "result": {
                "running": bool(session and session.running),
                "pids": {pid: live.get(pid) for pid in wanted},
            },
        }

    if name == "get_active_dtcs":
        session = _live_session(device_id)
        live = list((session.latest.get("dtcs") if session else None) or [])
        events = db.latest_dtc_events(device_id)
        codes = live or [event["code"] for event in events]
        return {
            "ok": True,
            "result": {
                "active": codes,
                "events": [
                    {
                        "code": event["code"],
                        "status": event["status"],
                        "ts": event["ts"],
                        "freeze_frame": event.get("freeze_frame") or {},
                    }
                    for event in events
                    if event["code"] in codes
                ],
            },
        }

    if name == "lookup_spec":
        raw_vehicle = args.get("vehicle_id")
        try:
            vehicle_id = int(raw_vehicle) if raw_vehicle not in (None, "") else int(device_id)
        except (TypeError, ValueError):
            vehicle_id = int(device_id)
        query = (args.get("query") or "").strip()
        if not query:
            return {"ok": False, "error": "lookup_spec needs a query"}
        try:
            from app.services import spec_service

            rows = spec_service.lookup_spec(vehicle_id, query, limit=5)
        except (ImportError, AttributeError):
            rows = _specs_fallback(vehicle_id, query, 5)
        except Exception as exc:  # noqa: BLE001 -- a tool reports, it never 500s
            return {"ok": False, "error": f"Spec lookup failed: {exc.__class__.__name__}"}
        return {"ok": True, "result": {"query": query, "specs": rows}}

    if name == "open_manual_page":
        page = args.get("page_num")
        try:
            page_num = int(page)
        except (TypeError, ValueError):
            return {"ok": False, "error": "open_manual_page needs an integer page_num"}
        message = {
            "type": "manual_sync",
            "action": "open",
            "device_id": device_id,
            "page": page_num,
            "manual_id": str(args.get("manual_id") or ""),
            "highlight": args.get("highlight_term") or "",
        }
        await bus.publish(device_id, message)
        return {"ok": True, "result": {"page": page_num, "manual_id": message["manual_id"]}}

    if name == "focus_3d_part":
        part_id = (args.get("part_id") or "").strip()
        if not part_id:
            return {"ok": False, "error": "focus_3d_part needs a part_id"}
        fault_level = args.get("fault_level")
        if fault_level not in {"critical", "warning", "info"}:
            fault_level = "warning"
        explode = bool(args.get("explode"))
        await bus.publish(
            device_id,
            {
                "type": "lab3d.command",
                "action": "focus",
                "device_id": device_id,
                "part_id": part_id,
                "explode": explode,
                "fault_level": fault_level,
            },
        )
        return {"ok": True, "result": {"part_id": part_id, "explode": explode, "fault_level": fault_level}}

    return {"ok": False, "error": f"Unknown tool: {name}"}


async def answer_with_tools(device_id: int, question: str, context: str = "") -> dict:
    """Bounded tool loop: the model may call tools for at most MAX_TOOL_TURNS turns.

    Text is streamed to every connected client as it arrives, so the HUD and a
    phone under the hood read the same answer at the same moment.
    """
    used: list[str] = []
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": SHOP_FLOOR_PROMPT},
        {
            "role": "user",
            "content": f"Context:\n{context}\n\nQuestion: {question}" if context else question,
        },
    ]
    for turn in range(1, MAX_TOOL_TURNS + 1):
        text_parts: list[str] = []
        calls: list[dict] = []
        failed = False
        async for chunk in llm_client.stream_chat(messages, tools=TOOL_SCHEMAS):
            if chunk.get("delta"):
                text_parts.append(chunk["delta"])
                await bus.publish(
                    device_id,
                    {
                        "type": "assistant_delta",
                        "device_id": device_id,
                        "text": chunk["delta"],
                    },
                )
            if chunk.get("tool_calls"):
                calls.extend(chunk["tool_calls"])
            if chunk.get("error"):
                failed = True
                break
        text = "".join(text_parts).strip()
        if calls:
            # A runaway model can ask for every tool at once; cap one turn's calls.
            calls = calls[:MAX_TOOL_CALLS]
            assistant_message: dict[str, Any] = {
                "role": "assistant",
                "content": text or None,
                "tool_calls": [
                    {
                        "id": call["id"],
                        "type": "function",
                        "function": {"name": call["name"], "arguments": call["arguments"]},
                    }
                    for call in calls
                ],
            }
            messages.append(assistant_message)
            for call in calls:
                try:
                    arguments = json.loads(call.get("arguments") or "{}")
                except (json.JSONDecodeError, TypeError):
                    arguments = {}
                outcome = await run_tool(device_id, call["name"], arguments if isinstance(arguments, dict) else {})
                used.append(call["name"])
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": call["id"],
                        "content": json.dumps(outcome),
                    }
                )
            if text:
                await bus.publish(
                    device_id,
                    {
                        "type": "assistant_message",
                        "device_id": device_id,
                        "text": text,
                        "tool_calls": used,
                    },
                )
                return {"text": text, "tool_calls": used, "turns": turn, "degraded": False}
            continue
        if text:
            await bus.publish(
                device_id,
                {
                    "type": "assistant_message",
                    "device_id": device_id,
                    "text": text,
                    "tool_calls": used,
                },
            )
            return {"text": text, "tool_calls": used, "turns": turn, "degraded": False}
        if failed or not calls:
            break
    return {"text": None, "tool_calls": used, "turns": MAX_TOOL_TURNS, "degraded": True}
