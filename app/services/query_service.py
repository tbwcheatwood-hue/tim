"""Telemetry and Interface Module (T.I.M.) — local hybrid lexical and hashed-vector search."""

from __future__ import annotations

import hashlib
import math
import re
import struct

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
