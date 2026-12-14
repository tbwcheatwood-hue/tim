"""Telemetry and Interface Module (T.I.M.) — spec extraction and verification."""

from __future__ import annotations

import re

from app import db

_SPEC = re.compile(
    r"(?P<name>[A-Za-z][A-Za-z0-9 /+\-]{3,80}?)\s*:\s*(?P<value>\d+(?:\.\d+)?)\s*(?P<unit>Nm|N·m|mm|V|L|C|kPa|psi)\b"
)
_LOOSE = re.compile(
    r"(?P<name>cylinder head bolt torque|intake manifold nut torque|exhaust manifold nut torque|"
    r"spark plug torque|drain plug torque|wheel lug nut torque|caliper bracket bolt torque|"
    r"engine oil capacity|thermostat opening temperature|valve clearance intake|valve clearance exhaust)"
    r"\s*(?:is|:)?\s*(?P<value>\d+(?:\.\d+)?)\s*(?P<unit>Nm|mm|L|C)\b",
    re.IGNORECASE,
)


def _unit(raw: str) -> str:
    cleaned = raw.replace("·", "").replace(" ", "")
    if cleaned.lower() in {"nm", "n.m"}:
        return "Nm"
    return cleaned


def extract_spec_candidates(text: str, page: int | None = None) -> list[dict]:
    found: list[dict] = []
    seen: set[str] = set()
    for match in list(_SPEC.finditer(text or "")) + list(_LOOSE.finditer(text or "")):
        name = re.sub(r"\s+", " ", match.group("name")).strip(" -:")
        key = name.lower()
        if key in seen:
            continue
        seen.add(key)
        found.append(
            {
                "name": name[:1].upper() + name[1:] if name.islower() else name,
                "value": match.group("value"),
                "unit": _unit(match.group("unit")),
                "source_page": page,
            }
        )
    return found


def store_candidates(device_id: int, manual_id: int | None, candidates: list[dict], verified: int = 0) -> int:
    count = 0
    for spec in candidates:
        db.upsert_spec(
            device_id,
            spec["name"],
            spec["value"],
            spec.get("unit"),
            spec.get("source_page"),
            manual_id,
            spec.get("part_number"),
            verified,
            spec.get("mesh_name"),
        )
        count += 1
    return count


def specs_for_mesh(device_id: int, mesh_name: str, spec_query: str | None = None) -> list[dict]:
    query_words = set(re.findall(r"[a-z0-9]+", (spec_query or mesh_name).lower()))
    mesh_words = set(re.findall(r"[a-z0-9]+", mesh_name.lower()))
    ranked: list[tuple[int, dict]] = []
    for spec in db.list_specs(device_id):
        name_words = set(re.findall(r"[a-z0-9]+", spec["name"].lower()))
        score = len(query_words.intersection(name_words)) * 3 + len(mesh_words.intersection(name_words))
        if spec.get("mesh_name") and spec["mesh_name"] == mesh_name:
            score += 8
        if score > 0:
            ranked.append((score, spec))
    ranked.sort(key=lambda item: (item[0], item[1]["verified"]), reverse=True)
    return [spec for _, spec in ranked[:6]]
