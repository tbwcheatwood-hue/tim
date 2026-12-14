"""Telemetry and Interface Module (T.I.M.) — manual page search, pins and vectors.

Two retrieval layers live here:

* ``search`` — the original hybrid lexical/hashed-vector pass over chunks.
* ``search_manual`` — BM25 over the FTS5 page index, with a deep link that opens
  the bundled PDF viewer on the exact page and highlights the query.

The page index is the trustworthy one for citations, so it answers first and
the chunk pass is only a fallback for a manual that was never page-indexed.
"""

from __future__ import annotations

import hashlib
import math
import re
import struct
from urllib.parse import quote_plus

from app import db

DIMS = 64
_TOKEN = re.compile(r"[a-z0-9]+")


def tokenize(text: str) -> list[str]:
    return _TOKEN.findall((text or "").lower())


def embed(text: str) -> bytes:
    vec = [0.0] * DIMS
    tokens = tokenize(text)
    if not tokens:
        return struct.pack(f"<{DIMS}f", *vec)
    for token in tokens:
        digest = hashlib.sha256(token.encode()).digest()
        idx = int.from_bytes(digest[:4], "little") % DIMS
        sign = 1.0 if digest[4] % 2 == 0 else -1.0
        vec[idx] += sign
    norm = math.sqrt(sum(v * v for v in vec)) or 1.0
    return struct.pack(f"<{DIMS}f", *[v / norm for v in vec])


def _cosine(a: bytes, b: bytes) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    left = struct.unpack(f"<{DIMS}f", a)
    right = struct.unpack(f"<{DIMS}f", b)
    return float(sum(x * y for x, y in zip(left, right)))


def index_pages(device_id: int, manual_id: int, pages: list[tuple[int, str]]) -> int:
    chunks: list[tuple[int, str, bytes]] = []
    for page_num, text in pages:
        clean = (text or "").strip()
        if not clean:
            continue
        window = 900
        if len(clean) <= window:
            chunks.append((page_num, clean, embed(clean)))
            continue
        step = 700
        for start in range(0, len(clean), step):
            piece = clean[start : start + window].strip()
            if piece:
                chunks.append((page_num, piece, embed(piece)))
    db.replace_chunks(device_id, manual_id, chunks)
    return len(chunks)


def search(device_id: int, query: str, limit: int = 5) -> list[dict]:
    q_tokens = tokenize(query)
    if not q_tokens:
        return []
    q_set = set(q_tokens)
    q_vec = embed(query)
    scored: list[dict] = []
    for row in db.list_chunks(device_id):
        tokens = tokenize(row["text"])
        if not tokens:
            continue
        overlap = len(q_set.intersection(tokens)) / len(q_set)
        cosine = _cosine(q_vec, row.get("embedding") or b"")
        score = 0.45 * overlap + 0.55 * max(0.0, cosine)
        if score <= 0:
            continue
        scored.append(
            {
                "manual_id": row["manual_id"],
                "page_num": row["page_num"],
                "text": row["text"],
                "score": round(score, 4),
            }
        )
    scored.sort(key=lambda item: item["score"], reverse=True)
    return scored[:limit]


# ------------------------------------------------------------ manual pages ----

def deep_link(vehicle_id: int, manual_id: int | None, page_num: int | None, query: str = "") -> str:
    """Viewer URL that opens the right manual on the right page."""
    params = []
    if manual_id is not None:
        params.append(f"manual={manual_id}")
    params.append(f"page={page_num or 1}")
    if query:
        params.append(f"q={quote_plus(query)}")
    return f"/viewer/{vehicle_id}?" + "&".join(params)


def _manual_name(manual_id: int | None) -> str:
    if manual_id is None:
        return ""
    manual = db.get_manual(manual_id)
    return (manual or {}).get("filename") or ""


def _hit(vehicle_id: int, manual_id: int | None, page_num: int | None, *, section_heading: str,
         snippet: str, score: float, query: str) -> dict:
    return {
        "manual_id": manual_id,
        "manual_filename": _manual_name(manual_id),
        "page_num": page_num,
        "section_heading": section_heading or "",
        "snippet": snippet or "",
        "score": round(float(score or 0.0), 4),
        "deep_link": deep_link(vehicle_id, manual_id, page_num, query),
    }


def _dedupe(hits: list[dict]) -> list[dict]:
    best: dict[tuple, dict] = {}
    for hit in hits:
        key = (hit.get("manual_id"), hit.get("page_num"))
        current = best.get(key)
        if current is None or hit["score"] > current["score"]:
            best[key] = hit
    return sorted(best.values(), key=lambda item: item["score"], reverse=True)


def _chunk_hits(vehicle_id: int, query: str, limit: int) -> list[dict]:
    hits = []
    for row in search(vehicle_id, query, limit=limit):
        snippet = " ".join((row.get("text") or "").split())[:240]
        hits.append(
            _hit(
                vehicle_id,
                row.get("manual_id"),
                row.get("page_num"),
                section_heading="",
                snippet=snippet,
                score=row.get("score") or 0.0,
                query=query,
            )
        )
    return hits


def search_manual(vehicle_id: int, query: str, limit: int = 10) -> list[dict]:
    """BM25 page hits with deep links; falls back when FTS5 has no answer."""
    text = (query or "").strip()
    if not text:
        return []
    limit = max(1, int(limit))
    hits = [
        _hit(
            vehicle_id,
            row.get("manual_id"),
            row.get("page_num"),
            section_heading=row.get("section_heading") or "",
            snippet=row.get("snippet") or "",
            score=row.get("score") or 0.0,
            query=text,
        )
        for row in db.search_pages_fts(vehicle_id, text, limit=limit * 2)
    ]
    if not hits:
        hits = [
            _hit(
                vehicle_id,
                row.get("manual_id"),
                row.get("page_num"),
                section_heading=row.get("section_heading") or "",
                snippet=row.get("snippet") or "",
                score=row.get("score") or 0.0,
                query=text,
            )
            for row in db.search_pages_like(vehicle_id, text, limit=limit * 2)
        ]
    if not hits:
        hits = _chunk_hits(vehicle_id, text, limit * 2)
    return _dedupe(hits)[:limit]


# -------------------------------------------------------------------- pins ----

def pin_page(vehicle_id: int, manual_id: int, page_num: int, label: str = "") -> dict:
    pin = db.add_manual_pin(vehicle_id, manual_id, page_num, label)
    pin["manual_filename"] = _manual_name(manual_id)
    pin["deep_link"] = deep_link(vehicle_id, manual_id, page_num)
    return pin


def list_pins(vehicle_id: int) -> list[dict]:
    pins = db.list_manual_pins(vehicle_id)
    for pin in pins:
        pin["deep_link"] = deep_link(vehicle_id, pin.get("manual_id"), pin.get("page_num"))
    return pins


def unpin_page(pin_id: int) -> dict:
    db.delete_manual_pin(pin_id)
    return {"ok": True}


def pinned_search(vehicle_id: int, query: str, limit: int = 10) -> list[dict]:
    """Pinned pages first (always, they are deliberate), then BM25 hits."""
    text = (query or "").strip()
    results: list[dict] = []
    pinned_keys: set[tuple] = set()
    for pin in list_pins(vehicle_id):
        key = (pin.get("manual_id"), pin.get("page_num"))
        pinned_keys.add(key)
        results.append({
            "manual_id": pin.get("manual_id"),
            "manual_filename": pin.get("manual_filename") or _manual_name(pin.get("manual_id")),
            "page_num": pin.get("page_num"),
            "section_heading": "",
            "snippet": pin.get("label") or "",
            "score": 0.0,
            "deep_link": pin["deep_link"],
            "pinned": True,
            "pin_id": pin.get("id"),
        })
    for hit in search_manual(vehicle_id, text, limit=limit) if text else []:
        if (hit.get("manual_id"), hit.get("page_num")) in pinned_keys:
            continue
        hit["pinned"] = False
        results.append(hit)
        if len(results) >= limit + len(pinned_keys):
            break
    return results
