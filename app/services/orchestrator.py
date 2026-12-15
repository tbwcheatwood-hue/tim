"""Telemetry and Interface Module (T.I.M.) — cross-layer snapshot and copilot orchestration.

Every copilot prompt receives the live diagnostic context: active and pending
DTCs, freeze frames, the current specs, the latest saved snapshot, and the top
hybrid manual excerpts. When no local LLM answers, a deterministic rule-based
answer is built from the same context so the copilot still works offline.
"""

from __future__ import annotations

import asyncio
import re

from app import db
from app.services.ai_manager import SHOP_FLOOR_PROMPT
from app.services.diagnostic_service import diagnose
from app.services.extensions.obd import manager
from app.services.garage_bus import bus
from app.services.llm_client import stream_chat
from app.services.query_service import search, tokenize
from app.services.vehicle import profile_text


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
        "source_mode": result.get("source_mode"),
        "freeze_frames": result.get("freeze_frames") or {},
    }


async def take_snapshot(device_id: int, trigger_reason: str = "manual") -> dict:
    session = manager.get(device_id)
    samples = session.ring.snapshot() if session else []
    dtcs = list((session.latest.get("dtcs") or []) if session else [])
    session_id = session.session_id if session else None
    source_mode = session.mode if session else None
    result = await asyncio.to_thread(
        diagnose, device_id, samples, dtcs, trigger_reason, session_id, source_mode
    )
    payload = public_diagnosis(result)
    await bus.publish(device_id, {"type": "ai_diagnosis", "device_id": device_id, "diagnosis": payload})
    return payload


def _freeze_frames(latest: dict) -> dict:
    """Freeze frames captured by the telemetry layer, keyed by DTC code."""
    frames = latest.get("freeze_frames")
    if isinstance(frames, dict) and frames:
        return frames
    frame = latest.get("freeze_frame")
    if isinstance(frame, dict) and frame:
        return frame
    return {}


def _codes(values) -> list[str]:
    return [str(code).upper() for code in (values or []) if str(code).strip()]


def collect_live_context(device_id: int) -> dict:
    """Snapshot of everything the copilot should know about this device right now."""
    try:
        device = db.get_device(device_id) or {"id": device_id, "name": "device"}
    except Exception:
        device = {"id": device_id, "name": "device"}
    try:
        vehicle = db.get_vehicle(device_id)
    except Exception:
        vehicle = None
    session = manager.get(device_id)
    latest = (getattr(session, "latest", None) or {}) if session is not None else {}
    dtcs = _codes(latest.get("dtcs"))
    pending = _codes(latest.get("pending_dtcs") or latest.get("pending"))
    pids = {key: value for key, value in (latest.get("pids") or {}).items() if value is not None}
    freeze_frames = _freeze_frames(latest)

    latest_snapshot = None
    try:
        snapshots = db.list_snapshots(device_id)
    except Exception:
        snapshots = []
    if snapshots:
        row = snapshots[0]
        ring = row.get("pids_ring") or []
        last_pids = {}
        if ring and isinstance(ring[-1], dict):
            last_pids = ring[-1].get("pids") or {}
        latest_snapshot = {
            "id": row.get("id"),
            "captured_at": row.get("captured_at"),
            "dtcs": _codes(row.get("dtcs")),
            "latest_pids": last_pids,
            "source_mode": row.get("source_mode"),
        }
    try:
        specs = db.list_specs(device_id)
    except Exception:
        specs = []
    return {
        "device": device,
        "vehicle": vehicle,
        "source_mode": getattr(session, "mode", None) if session is not None else None,
        "connected": bool(getattr(session, "connected", False)) if session is not None else False,
        "dtcs": dtcs,
        "pending_dtcs": pending,
        "pids": pids,
        "freeze_frames": freeze_frames,
        "latest_snapshot": latest_snapshot,
        "specs": specs,
    }


def collect_excerpts(device_id: int, question: str, limit: int = 4) -> list[dict]:
    query = (question or "").strip() or "service manual"
    try:
        return search(device_id, query, limit=limit)
    except Exception:
        return []


def _spec_text(specs: list[dict], limit: int = 16) -> str:
    ordered = sorted(specs, key=lambda spec: (not spec.get("verified"), spec.get("name") or ""))[:limit]
    lines = []
    for spec in ordered:
        unit = f" {spec.get('unit')}" if spec.get("unit") else ""
        tags = ["verified" if spec.get("verified") else "unverified"]
        if spec.get("source_page"):
            tags.append(f"page {spec['source_page']}")
        if spec.get("part_number"):
            tags.append(f"part {spec['part_number']}")
        lines.append(f"- {spec.get('name')}: {spec.get('value')}{unit} ({', '.join(tags)})")
    return "\n".join(lines) or "none"


def _excerpt_text(excerpts: list[dict]) -> str:
    lines = []
    for item in excerpts[:4]:
        name = item.get("manual_filename") or f"manual {item.get('manual_id')}"
        section = f", {item['section']}" if item.get("section") else ""
        snippet = item.get("snippet") or " ".join((item.get("text") or "").split())[:300]
        lines.append(f"- {name} page {item.get('page_num')}{section}: {snippet}")
    return "\n".join(lines) or "No manual excerpts matched."


def build_context_prompt(
    device_id: int,
    question: str,
    context: dict | None = None,
    excerpts: list[dict] | None = None,
) -> str:
    """Plain-text live context block for the LLM prompt."""
    context = context if context is not None else collect_live_context(device_id)
    excerpts = excerpts if excerpts is not None else collect_excerpts(device_id, question)
    device = context.get("device") or {"id": device_id, "name": "device"}
    vehicle = context.get("vehicle")
    parts: list[str] = [f"Equipment: {profile_text(vehicle, device)}"]
    source = context.get("source_mode")
    if source:
        state = "connected" if context.get("connected") else "not connected"
        parts.append(f"Telemetry: running in {source} mode ({state})")
    else:
        parts.append("Telemetry: not running")
    parts.append("Active DTCs: " + (", ".join(context.get("dtcs") or []) or "none"))
    if context.get("pending_dtcs"):
        parts.append("Pending DTCs: " + ", ".join(context["pending_dtcs"]))
    frames = context.get("freeze_frames") or {}
    if frames:
        lines = []
        for code, frame in list(frames.items())[:4]:
            if isinstance(frame, dict):
                frame_pids = frame.get("pids") if isinstance(frame.get("pids"), dict) else frame
                joined = ", ".join(f"{key}={value}" for key, value in frame_pids.items() if value is not None)
                lines.append(f"{code}: {joined[:240]}")
            else:
                lines.append(f"{code}: {frame}")
        parts.append("Freeze frames:\n" + "\n".join(lines))
    pids = context.get("pids") or {}
    parts.append("Live PIDs: " + (", ".join(f"{key}={value}" for key, value in pids.items() if value is not None) or "none"))
    snapshot = context.get("latest_snapshot")
    if snapshot:
        parts.append(
            f"Last saved snapshot: id {snapshot.get('id')} at {snapshot.get('captured_at')}, "
            f"codes {', '.join(snapshot.get('dtcs') or []) or 'none'}, source {snapshot.get('source_mode') or 'unknown'}"
        )
    parts.append("Vehicle specs:\n" + _spec_text(context.get("specs") or []))
    parts.append("Manual excerpts:\n" + _excerpt_text(excerpts))
    return "\n".join(parts)


def build_messages(
    device_id: int,
    question: str,
    context: dict | None = None,
    excerpts: list[dict] | None = None,
) -> list[dict]:
    prompt = build_context_prompt(device_id, question, context, excerpts)
    return [
        {"role": "system", "content": SHOP_FLOOR_PROMPT.strip()},
        {
            "role": "user",
            "content": (
                f"Live context:\n{prompt}\n\n"
                f"Question: {question.strip()}\n"
                "Answer briefly with exact numbers, units, and the next physical step."
            ),
        },
    ]


def _normal_tokens(text: str) -> set[str]:
    tokens = set()
    for token in tokenize(text):
        if len(token) > 3 and token.endswith("s"):
            token = token[:-1]
        tokens.add(token)
    return tokens


def _pick_spec(specs: list[dict], question: str) -> dict | None:
    q_tokens = _normal_tokens(question)
    if not q_tokens:
        return None
    best: dict | None = None
    best_score = 0.0
    for spec in specs:
        name_tokens = _normal_tokens(spec.get("name") or "")
        if not name_tokens:
            continue
        overlap = len(q_tokens.intersection(name_tokens)) / len(q_tokens)
        score = overlap + (0.15 if spec.get("verified") else 0.0)
        if score > best_score:
            best_score, best = score, spec
    if best_score < 0.3:
        return None
    return best


def build_local_answer(device_id: int, question: str, context: dict, excerpts: list[dict]) -> str:
    """Deterministic answer from live codes, specs, and manual excerpts when no LLM answers."""
    parts: list[str] = []
    codes = list(context.get("dtcs") or [])
    if codes:
        parts.append(f"Active codes: {', '.join(codes)}.")
    spec = _pick_spec(context.get("specs") or [], question)
    if spec:
        unit = f" {spec['unit']}" if spec.get("unit") else ""
        status = "verified" if spec.get("verified") else "unverified"
        line = f"{spec['name']} is {spec['value']}{unit} ({status})."
        if spec.get("source_page"):
            line += f" Manual page {spec['source_page']}."
        if spec.get("part_number"):
            line += f" Part {spec['part_number']}."
        parts.append(line)
    if excerpts:
        top = excerpts[0]
        name = top.get("manual_filename") or "the manual"
        section = f", {top['section']}" if top.get("section") else ""
        if not spec:
            snippet = top.get("snippet") or " ".join((top.get("text") or "").split())[:220]
            parts.append(f"{name} page {top.get('page_num')}{section}: {snippet}")
        elif float(top.get("score") or 0) > 0.45:
            parts.append(f"See {name} page {top.get('page_num')}{section}.")
    if not parts:
        parts.append("No verified spec, active code, or manual passage matches that question yet.")
    return " ".join(parts)


def _sources(excerpts: list[dict]) -> list[dict]:
    return [
        {
            "manual_id": item.get("manual_id"),
            "manual_filename": item.get("manual_filename"),
            "page_num": item.get("page_num"),
            "page_index": item.get("page_index"),
            "section": item.get("section"),
            "snippet": item.get("snippet"),
            "highlight": item.get("highlight") or [],
            "score": item.get("score"),
        }
        for item in excerpts
    ]


async def stream_copilot(device_id: int, question: str):
    """Async generator of copilot events.

    Yields ``{"type": "token", "text": ...}`` events, then one
    ``{"type": "done", "answer": ..., "sources": [...], "used_llm": bool}``.
    Falls back to a local answer when the LLM is unreachable.
    """
    context = collect_live_context(device_id)
    excerpts = collect_excerpts(device_id, question)
    messages = build_messages(device_id, question, context, excerpts)
    collected: list[str] = []
    try:
        async for event in stream_chat(messages):
            kind = event.get("type")
            if kind == "token":
                text = event.get("text") or ""
                if text:
                    collected.append(text)
                    yield {"type": "token", "text": text}
            elif kind == "done":
                # The stream is over; a failed stream leaves collected empty.
                pass
    except Exception:
        collected = []
    answer = "".join(collected).strip()
    used_llm = bool(answer)
    if not answer:
        answer = build_local_answer(device_id, question, context, excerpts)
        for piece in re.findall(r"\S+\s*", answer):
            yield {"type": "token", "text": piece}
    yield {"type": "done", "answer": answer, "sources": _sources(excerpts), "used_llm": used_llm}


async def answer_copilot(device_id: int, question: str) -> dict:
    """Collect ``stream_copilot`` into one answer dictionary."""
    answer = ""
    sources: list[dict] = []
    used_llm = False
    async for event in stream_copilot(device_id, question):
        if event["type"] == "done":
            answer = event["answer"]
            sources = event["sources"]
            used_llm = bool(event.get("used_llm"))
    return {"answer": answer, "sources": sources, "used_llm": used_llm}
