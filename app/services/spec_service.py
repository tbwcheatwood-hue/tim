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
        name = (spec.get("name") or "").strip()
        value = spec.get("value")
        if not name or value is None or value == "":
            continue
        db.upsert_spec(
            device_id,
            name,
            value,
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


# ------------------------------------------------------------- spec sheet ----
#
# The manual is the only source of truth. These extractors keep the exact page a
# value came from and a 3D binding, so the UI can jump straight to the evidence
# instead of trusting a bare number.

_TORQUE = re.compile(
    r"(?<![A-Za-z0-9])(?P<value>\d+(?:\.\d+)?)\s*"
    r"(?P<unit>ft-?lbs?|lb-?ft|Nm|N\s*[\u00b7.]?\s*m|in-?lbs?)",
    re.IGNORECASE,
)
_CAPACITY = re.compile(
    r"(?<![A-Za-z0-9])(?P<value>\d+(?:\.\d+)?)\s*"
    r"(?P<unit>quarts?|qt|gallons?|gal|litres?|liters?|L)\b",
    re.IGNORECASE,
)

_TORQUE_UNITS = {
    "ft-lb": "ft-lb", "ft-lbs": "ft-lb", "ftlb": "ft-lb", "ftlbs": "ft-lb",
    "lb-ft": "lb-ft", "lbft": "lb-ft",
    "nm": "Nm", "n.m": "Nm", "n\u00b7m": "Nm",
    "in-lb": "in-lb", "in-lbs": "in-lb", "inlb": "in-lb", "inlbs": "in-lb",
}
_CAPACITY_UNITS = {
    "qt": "qt", "quart": "qt", "quarts": "qt",
    "l": "L", "liter": "L", "liters": "L", "litre": "L", "litres": "L",
    "gal": "gal", "gallon": "gal", "gallons": "gal",
}

_PART_KEYWORDS: tuple[tuple[str, str], ...] = (
    ("cylinder head bolt", "cylinder_head"),
    ("head bolt", "cylinder_head"),
    ("cylinder head", "cylinder_head"),
    ("camshaft", "cylinder_head"),
    ("valve cover", "valve_cover"),
    ("intake manifold", "intake_manifold"),
    ("exhaust manifold", "exhaust_manifold"),
    ("spark plug", "spark_plug_1"),
    ("drain plug", "oil_pan"),
    ("oil pan", "oil_pan"),
    ("oil filter", "oil_pan"),
    ("engine oil", "oil_pan"),
    ("lug nut", "wheel_hub"),
    ("wheel lug", "wheel_hub"),
    ("brake fluid", "caliper"),
    ("brake pad", "caliper"),
    ("caliper", "caliper"),
    ("rotor", "rotor"),
    ("thermostat", "thermostat"),
    ("water pump", "water_pump"),
    ("coolant", "coolant_temp_sensor"),
    ("oxygen sensor", "o2_b1s1"),
    ("maf", "maf_sensor"),
    ("throttle body", "throttle_body"),
    ("alternator", "alternator"),
)


def classify_spec(name: str) -> str:
    """Groups one spec key into the spec-sheet tabs."""
    key = (name or "").lower()
    if not key:
        return "other"
    if "fuse" in key or "amperage" in key or re.search(r"\bamps?\b", key):
        return "fuse"
    if "interval" in key or "schedule" in key or re.search(r"\b(every|miles|km|months?)\b", key):
        return "schedule"
    if "torque" in key or re.search(r"\b(bolt|nut|tighten|fastener)\b", key):
        return "torque"
    if "capacity" in key or "volume" in key or "fill" in key:
        return "capacity"
    if re.search(r"\b(oil|coolant|fluid|atf|refrigerant|grease)\b", key):
        return "fluid"
    return "other"


def part_for_spec(text: str) -> str | None:
    """Best 3D binding for a spec key, or None when nothing matches."""
    key = (text or "").lower()
    for needle, mesh in _PART_KEYWORDS:
        if needle in key:
            return mesh
    return None


def _normalise_unit(raw: str, torque: bool) -> str:
    cleaned = (raw or "").lower().replace(" ", "").replace(".", ".")
    table = _TORQUE_UNITS if torque else _CAPACITY_UNITS
    if cleaned in table:
        return table[cleaned]
    squashed = cleaned.replace("-", "")
    for candidate, unit in table.items():
        if candidate.replace("-", "") == squashed:
            return unit
    return raw.strip()


def _clean_key(raw: str) -> str:
    text = re.sub(r"^[\s\d.)\-\u2022\u00b7]+", "", raw or "")
    text = text.strip(" :=\t-")
    text = re.sub(r"\s+", " ", text)
    text = re.sub(r"\b(is|are|of|equals)\s*$", "", text, flags=re.IGNORECASE).strip(" :=")
    return text.lower()[:70].strip(" :-")


def _iter_pages(pages) -> list[tuple[int, str, str]]:
    out: list[tuple[int, str, str]] = []
    for page in pages or []:
        if isinstance(page, dict):
            out.append((
                int(page.get("page_num") or page.get("number") or 0),
                str(page.get("text") or page.get("body_text") or ""),
                str(page.get("section_heading") or ""),
            ))
        elif isinstance(page, (list, tuple)) and len(page) >= 3:
            out.append((int(page[0]), str(page[1] or ""), str(page[2] or "")))
        else:
            out.append((int(page[0]), str(page[1] or ""), ""))
    return out


def extract_specs_from_pages(vehicle_id: int, manual_id: int, pages) -> list[dict]:
    """Reads torque and fluid-capacity values page by page into the spec sheet."""
    stored: list[dict] = []
    # A manual often prints the same torque twice, "8.5 Nm (6.3 ft-lb)". The
    # first value is the manual's own figure; the bracketed conversion must not
    # overwrite it, or the stored unit flips to the secondary one.
    seen: set[tuple[str, str]] = set()
    for page_num, text, heading in _iter_pages(pages):
        if not text:
            continue
        for line in text.splitlines():
            if not line.strip():
                continue
            for name, regex, torque in (("torque", _TORQUE, True), ("capacity", _CAPACITY, False)):
                for match in regex.finditer(line):
                    raw_value = match.group("value")
                    if not raw_value:
                        continue
                    key = _clean_key(line[: match.start()])
                    if len(key) < 3:
                        key = _clean_key(heading)
                    if len(key) < 3:
                        continue
                    unit = _normalise_unit(match.group("unit"), torque)
                    category = "torque" if name == "torque" else classify_spec(key)
                    if name == "capacity" and category not in {"capacity", "fluid"}:
                        category = "capacity"
                    if (category, key) in seen:
                        continue
                    seen.add((category, key))
                    row = db.upsert_vehicle_spec(
                        vehicle_id,
                        category,
                        key,
                        str(raw_value),
                        unit,
                        page_num,
                        part_for_spec(key),
                    )
                    if row not in stored:
                        stored.append(row)
    return stored


def lookup_spec(vehicle_id: int, query: str, limit: int = 5) -> list[dict]:
    """Spec-sheet rows for a question, falling back to the manual extraction rows."""
    text = (query or "").strip()
    rows = db.list_vehicle_specs(vehicle_id, query=text) if text else db.list_vehicle_specs(vehicle_id)
    if not rows and text:
        tokens = set(re.findall(r"[a-z0-9]+", text.lower()))
        scored: list[tuple[int, dict]] = []
        for row in db.list_vehicle_specs(vehicle_id):
            words = set(re.findall(r"[a-z0-9]+", (row.get("spec_key") or "").lower()))
            overlap = len(tokens & words)
            if overlap:
                scored.append((overlap, row))
        scored.sort(key=lambda item: item[0], reverse=True)
        rows = [row for _, row in scored]
    results = [
        {
            "spec_key": row.get("spec_key"),
            "spec_value": row.get("spec_value"),
            "unit": row.get("unit") or "",
            "manual_page": row.get("manual_page"),
            "part_3d_id": row.get("part_3d_id"),
            "category": row.get("category"),
            "source": "spec_sheet",
        }
        for row in rows[:limit]
    ]
    if results:
        return results
    tokens = set(re.findall(r"[a-z0-9]+", text.lower())) if text else set()
    fallback: list[tuple[int, dict]] = []
    for spec in db.list_specs(vehicle_id):
        words = set(re.findall(r"[a-z0-9]+", (spec.get("name") or "").lower()))
        overlap = len(tokens & words) if tokens else 1
        if overlap:
            fallback.append((overlap + (5 if spec.get("verified") else 0), spec))
    fallback.sort(key=lambda item: item[0], reverse=True)
    return [
        {
            "spec_key": spec.get("name"),
            "spec_value": spec.get("value"),
            "unit": spec.get("unit") or "",
            "manual_page": spec.get("source_page"),
            "part_3d_id": spec.get("mesh_name"),
            "category": classify_spec(spec.get("name") or ""),
            "source": "manual_extract",
        }
        for _, spec in fallback[:limit]
    ]
