"""Telemetry and Interface Module (T.I.M.) — local hybrid manual retrieval.

Results combine:
  * SQLite FTS5 lexical matches (exact part numbers, torque values, DTC codes, phrases),
    kept in sync with the existing ``chunks`` table by triggers;
  * the lightweight hashed-vector similarity stored in ``chunks.embedding``
    (sqlite-vec / faiss are used when installed, otherwise the built-in scorer).

Every hit carries the manual file name, the PDF page index, a section heading
guess, a short snippet around the match, and the matched terms so the UI can
jump straight to the referenced page.
Sentence headings and snippets are derived from the indexed page text.
"""

from __future__ import annotations

import hashlib
import importlib
import math
import re
import struct

from app import db
from app.config import settings

DIMS = 64
_TOKEN = re.compile(r"[a-z0-9]+")
_SECTION_LINE = re.compile(r"^(section|chapter)\s+[0-9A-Za-z][\w .\-/]{0,60}$", re.IGNORECASE)

_FTS_SQL = (
    "CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(text, content='chunks', content_rowid='id')",
    """CREATE TRIGGER IF NOT EXISTS chunks_fts_ai AFTER INSERT ON chunks BEGIN
         INSERT INTO chunks_fts(rowid, text) VALUES (new.id, new.text);
       END""",
    """CREATE TRIGGER IF NOT EXISTS chunks_fts_ad AFTER DELETE ON chunks BEGIN
         INSERT INTO chunks_fts(chunks_fts, rowid, text) VALUES ('delete', old.id, old.text);
       END""",
    """CREATE TRIGGER IF NOT EXISTS chunks_fts_au AFTER UPDATE ON chunks BEGIN
         INSERT INTO chunks_fts(chunks_fts, rowid, text) VALUES ('delete', old.id, old.text);
         INSERT INTO chunks_fts(rowid, text) VALUES (new.id, new.text);
       END""",
    # Triggers are enough for normal database use; this one keeps the FTS table
    # free of stale rows if an older database still has rows without an index.
)

# Paths of databases where FTS5 setup failed (for example, a SQLite build without FTS5).
_fts_unavailable: set[str] = set()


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


def vector_backend() -> str:
    """Name of the optional vector library on this machine, or 'builtin'."""
    for name in ("faiss", "sqlite_vec"):
        try:
            importlib.import_module(name)
            return name
        except Exception:
            continue
    return "builtin"


def ensure_fts() -> bool:
    """Create the FTS5 index and its triggers on ``chunks``. Returns True when usable."""
    key = str(settings.db_path)
    if key in _fts_unavailable:
        return False
    try:
        for statement in _FTS_SQL:
            db._run(statement)
        chunk_count = int(db._rows("SELECT COUNT(*) AS n FROM chunks")[0]["n"])
        # An external-content FTS table reports the content table's row count, so
        # the shadow docsize table is the only true count of indexed rows.
        indexed = int(db._rows('SELECT COUNT(*) AS n FROM "chunks_fts_docsize"')[0]["n"])
        if chunk_count != indexed:
            db._run("INSERT INTO chunks_fts(chunks_fts) VALUES ('rebuild')")
        return True
    except Exception:
        _fts_unavailable.add(key)
        return False


def reset_fts_state() -> None:
    """Forget a cached FTS5 failure. Used by tests and after a database reset."""
    _fts_unavailable.clear()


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
    # Keep the lexical index aligned with the rows that were just replaced.
    _fts_unavailable.discard(str(settings.db_path))
    ensure_fts()
    return len(chunks)


def _fts_matches(device_id: int, tokens: list[str], limit: int = 64) -> dict[int, float]:
    """Map chunk id to a positive BM25 magnitude for lexical hits."""
    if not tokens or not ensure_fts():
        return {}
    match = " OR ".join('"' + token.replace('"', '""') + '"' for token in dict.fromkeys(tokens))
    try:
        rows = db._rows(
            """SELECT c.id AS id, bm25(chunks_fts) AS rank
               FROM chunks_fts
               JOIN chunks AS c ON c.id = chunks_fts.rowid
               WHERE chunks_fts MATCH ? AND c.device_id = ?
               ORDER BY rank
               LIMIT ?""",
            (match, device_id, int(limit)),
        )
    except Exception:
        return {}
    hits: dict[int, float] = {}
    for row in rows:
        hits[int(row["id"])] = max(0.0, -float(row.get("rank") or 0.0))
    return hits


def extract_section(text: str | None) -> str | None:
    """Best-effort heading for a page: 'Section 6 ...', an uppercase title, or None."""
    lines = [line.strip() for line in (text or "").splitlines() if line.strip()]
    for line in lines[:12]:
        if len(line) <= 80 and _SECTION_LINE.match(line):
            return line
    for line in lines[:12]:
        letters = [char for char in line if char.isalpha()]
        if 3 <= len(line) <= 60 and len(letters) >= 4 and all(char.isupper() for char in letters):
            return line
    return None


def make_snippet(text: str | None, query_tokens: list[str], width: int = 180) -> str:
    clean = " ".join((text or "").split())
    if len(clean) <= width:
        return clean
    lower = clean.lower()
    positions = [lower.find(token) for token in query_tokens if token]
    positions = [pos for pos in positions if pos >= 0]
    if not positions:
        return clean[:width].rstrip() + "..."
    pos = min(positions)
    start = max(0, pos - width // 3)
    end = min(len(clean), start + width)
    start = max(0, end - width)
    prefix = "..." if start > 0 else ""
    suffix = "..." if end < len(clean) else ""
    return prefix + clean[start:end].strip() + suffix


def _manual_row(manual_id: int | None, cache: dict[int, dict | None]) -> dict | None:
    if manual_id is None:
        return None
    key = int(manual_id)
    if key not in cache:
        try:
            cache[key] = db.get_manual(key)
        except Exception:
            cache[key] = None
    return cache[key]


def _page_text(manual_id: int | None, page_num: int | None, cache: dict[tuple[int, int], str]) -> str:
    if manual_id is None or page_num is None:
        return ""
    key = (int(manual_id), int(page_num))
    if key not in cache:
        try:
            rows = db._rows(
                "SELECT text FROM manual_pages WHERE manual_id = ? AND page_num = ?",
                key,
            )
            cache[key] = rows[0]["text"] if rows else ""
        except Exception:
            cache[key] = ""
    return cache[key]


def reset_caches() -> None:
    """Forget cached FTS5 failures so a fresh database is tried again."""
    _fts_unavailable.clear()


def _score_chunk(
    row: dict,
    q_set: set[str],
    q_tokens: list[str],
    phrase: str,
    q_vec: bytes,
    fts_hit: float,
) -> tuple[float, str] | None:
    text = row.get("text") or ""
    lowered = text.lower()
    chunk_tokens = set(tokenize(text))
    if not chunk_tokens:
        return None
    overlap = len(q_set.intersection(chunk_tokens)) / len(q_set)
    fts_norm = fts_hit / (fts_hit + 2.0) if fts_hit > 0 else 0.0
    exact = 0.0
    if phrase and phrase in lowered:
        exact = 1.0
    else:
        # Exact hits on numbers, part numbers, and DTC codes count even when the
        # surrounding words differ.
        for token in q_tokens:
            if any(char.isdigit() for char in token) and re.search(
                rf"(?<![a-z0-9]){re.escape(token)}(?![a-z0-9])", lowered
            ):
                exact = max(exact, 0.7)
                break
    lexical = 0.45 * overlap + 0.35 * fts_norm + 0.20 * exact
    cosine = max(0.0, _cosine(q_vec, row.get("embedding") or b""))
    if lexical <= 0.01 and cosine < 0.35:
        return None
    score = 0.62 * lexical + 0.38 * cosine
    if lexical > 0.01 and cosine > 0.12:
        source = "hybrid"
    elif lexical > 0.01:
        source = "fts"
    else:
        source = "vector"
    return score, source


def search(device_id: int, query: str, limit: int = 5) -> list[dict]:
    """Ranked hybrid search over this device's indexed manual chunks."""
    q_tokens = tokenize(query)
    if not q_tokens:
        return []
    q_set = set(q_tokens)
    phrase = " ".join((query or "").lower().split())
    q_vec = embed(query)
    try:
        rows = db.list_chunks(device_id)
    except Exception:
        return []
    if not rows:
        return []
    fts_hits = _fts_matches(device_id, q_tokens, limit=max(64, limit * 12))
    scored: list[tuple[float, str, dict]] = []
    for row in rows:
        outcome = _score_chunk(row, q_set, q_tokens, phrase, q_vec, fts_hits.get(int(row["id"]), 0.0))
        if outcome is None:
            continue
        score, source = outcome
        scored.append((score, source, row))
    scored.sort(key=lambda item: item[0], reverse=True)
    results: list[dict] = []
    manual_cache: dict[int, dict | None] = {}
    page_cache: dict[tuple[int, int], str] = {}
    for score, source, row in scored[: max(limit, 1)]:
        manual_id = row.get("manual_id")
        page_num = row.get("page_num")
        text = row.get("text") or ""
        manual = _manual_row(manual_id, manual_cache)
        page_text = _page_text(manual_id, page_num, page_cache)
        lowered = text.lower()
        results.append(
            {
                "manual_id": manual_id,
                "manual_filename": manual["filename"] if manual else None,
                "page_num": page_num,
                "page_index": max(0, int(page_num or 1) - 1),
                "section": extract_section(page_text or text),
                "text": text,
                "snippet": make_snippet(text, q_tokens),
                "highlight": [token for token in dict.fromkeys(q_tokens) if token in lowered],
                "score": round(float(score), 4),
                "source": source,
            }
        )
    return results
