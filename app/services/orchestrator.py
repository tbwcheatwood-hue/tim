"""Telemetry and Interface Module (T.I.M.) — cross-layer snapshot orchestration."""

from __future__ import annotations

import asyncio

from app.services.diagnostic_service import diagnose
from app.services.extensions.obd import manager
from app.services.garage_bus import bus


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
