"""Hybrid FTS5 + hashed-vector manual retrieval, page/section metadata, and index sync."""

from __future__ import annotations

from fpdf import FPDF

from app import db
from app.services import query_service
from app.services.manual_service import find_pages


def _pdf(pages: list[str]) -> bytes:
    pdf = FPDF()
    for text in pages:
        pdf.add_page()
        pdf.set_font("Helvetica", size=11)
        pdf.multi_cell(0, 6, text)
    return bytes(pdf.output())


def _device(client) -> int:
    response = client.post("/api/devices", json={"name": "Retrieval", "kind": "vehicle"})
    assert response.status_code == 200
    return response.json()["id"]


def _upload(client, device_id: int, data: bytes, name: str = "crv.pdf") -> dict:
    response = client.post(
        f"/api/devices/{device_id}/manuals",
        files={"file": (name, data, "application/pdf")},
    )
    assert response.status_code == 200, response.text
    return response.json()


CRV_PAGES = [
    "SECTION 6 CYLINDER HEAD\nCylinder head bolt torque: 63 Nm in two steps. Part number 36531-P2A-A01.",
    "SECTION 8 COOLING SYSTEM\nThermostat opening temperature: 76 C. Coolant capacity 4.5 L.",
    "General notes about cleaning the work area and storing tools safely on the bench.",
]


def test_hybrid_search_returns_page_section_and_snippet(client):
    device_id = _device(client)
    manual = _upload(client, device_id, _pdf(CRV_PAGES))

    response = client.post(f"/api/devices/{device_id}/query", json={"question": "36531-P2A-A01"})
    assert response.status_code == 200
    results = response.json()["results"]
    assert results
    top = results[0]
    assert top["manual_id"] == manual["id"]
    assert top["manual_filename"] == "crv.pdf"
    assert top["page_num"] == 1
    assert top["page_index"] == 0
    assert "CYLINDER HEAD" in (top["section"] or "").upper()
    assert "36531-P2A-A01" in top["snippet"]
    assert "36531" in top["highlight"]
    assert top["source"] in {"hybrid", "fts", "vector"}
    assert top["score"] > 0

    cooling = client.post(
        f"/api/devices/{device_id}/query",
        json={"question": "thermostat opening temperature 76 C"},
    ).json()["results"]
    assert cooling[0]["page_num"] == 2
    assert cooling[0]["page_index"] == 1
    assert "COOLING" in (cooling[0]["section"] or "").upper()
    assert "76" in cooling[0]["snippet"]

    # Old keys stay present for existing callers.
    for item in results:
        assert {"manual_id", "page_num", "text", "score"} <= set(item)


def test_exact_phrase_and_part_numbers_rank_above_generic_pages(client):
    device_id = _device(client)
    _upload(client, device_id, _pdf(CRV_PAGES))
    torque = query_service.search(device_id, "cylinder head bolt torque", limit=5)
    assert torque[0]["page_num"] == 1
    if len(torque) > 1:
        assert torque[0]["score"] > torque[-1]["score"]
        assert all(item["page_num"] != 1 for item in torque[1:])
    part = query_service.search(device_id, "36531-P2A-A01", limit=5)
    assert part[0]["page_num"] == 1
    assert part[0]["highlight"]


def test_lexical_index_follows_delete_replace_and_reingest(client):
    device_id = _device(client)
    manual = _upload(client, device_id, _pdf(["Only page mentions zzylophone gasket."]))
    assert query_service.search(device_id, "zzylophone")[0]["manual_id"] == manual["id"]

    removed = client.delete(f"/api/manuals/{manual['id']}")
    assert removed.status_code == 200
    assert query_service.search(device_id, "zzylophone") == []
    assert client.post(f"/api/devices/{device_id}/query", json={"question": "zzylophone"}).json()["results"] == []

    second = _upload(client, device_id, _pdf(["Another manual with zzylophone inside."]), "second.pdf")
    hits = query_service.search(device_id, "zzylophone")
    assert hits and hits[0]["manual_id"] == second["id"]

    # Re-indexing the same manual replaces its searchable text.
    query_service.index_pages(device_id, second["id"], [(1, "Completely different quokka content.")])
    assert query_service.search(device_id, "zzylophone") == []
    replaced = query_service.search(device_id, "quokka")
    assert replaced and replaced[0]["page_num"] == 1


def test_search_falls_back_when_fts_is_unavailable(client, monkeypatch):
    device_id = _device(client)
    _upload(client, device_id, _pdf(["Intake manifold nut torque: 22 Nm. Check the MAF sensor."]))

    def broken(*args, **kwargs):
        return {}

    monkeypatch.setattr(query_service, "_fts_matches", broken)
    results = query_service.search(device_id, "intake manifold torque")
    assert results
    assert results[0]["page_num"] == 1
    assert "22 Nm" in results[0]["snippet"]

    monkeypatch.setattr(query_service, "ensure_fts", lambda: False)
    results = query_service.search(device_id, "MAF sensor")
    assert results and results[0]["page_num"] == 1


def test_hybrid_fusion_keeps_vector_only_and_lexical_only_sources():
    q = "alpha beta gamma"
    q_tokens = query_service.tokenize(q)
    q_set = set(q_tokens)
    q_vec = query_service.embed(q)

    vector_only = query_service._score_chunk(
        {"text": "delta epsilon", "embedding": query_service.embed(q)},
        q_set,
        q_tokens,
        q,
        q_vec,
        0.0,
    )
    assert vector_only is not None
    score, source = vector_only
    assert score > 0
    assert source == "vector"

    lexical_only = query_service._score_chunk(
        {"text": "alpha beta gamma notes", "embedding": b""},
        q_set,
        q_tokens,
        q,
        q_vec,
        0.0,
    )
    assert lexical_only is not None
    _, source = lexical_only
    assert source == "fts"

    none_match = query_service._score_chunk(
        {"text": "delta epsilon", "embedding": b""},
        q_set,
        q_tokens,
        q,
        q_vec,
        0.0,
    )
    assert none_match is None

    plain = query_service._score_chunk(
        {"text": "alpha notes", "embedding": b""},
        q_set,
        q_tokens,
        q,
        q_vec,
        0.0,
    )
    fts_boost = query_service._score_chunk(
        {"text": "alpha notes", "embedding": b""},
        q_set,
        q_tokens,
        q,
        q_vec,
        4.0,
    )
    assert plain is not None and fts_boost is not None
    assert fts_boost[0] > plain[0]
    assert fts_boost[1] in {"fts", "hybrid"}
    assert plain[0] < lexical_only[0]


def test_find_pages_is_scoped_to_one_manual(client):
    device_id = _device(client)
    first = _upload(client, device_id, _pdf(["Wheel lug nut torque: 108 Nm."]), "first.pdf")
    second = _upload(client, device_id, _pdf(["Wheel lug nut torque: 108 Nm on the second car."]), "second.pdf")
    hits = find_pages(device_id, second["id"], "wheel lug nut torque", limit=3)
    assert hits
    assert all(item["manual_id"] == second["id"] for item in hits)
    assert find_pages(device_id, first["id"], "wheel lug nut torque")[0]["manual_id"] == first["id"]


def test_section_snippet_and_backend_helpers():
    assert query_service.extract_section("Section 9 Brakes\nPad thickness: 10 mm") == "Section 9 Brakes"
    assert query_service.extract_section("TORQUE SPECIFICATIONS\nCylinder head 63 Nm") == "TORQUE SPECIFICATIONS"
    assert query_service.extract_section("plain sentence without a heading") is None
    snippet = query_service.make_snippet("a " * 100 + "torque value here " + "b " * 100, ["torque"])
    assert "torque value here" in snippet
    assert query_service.vector_backend() in {"builtin", "faiss", "sqlite_vec"}
    assert query_service.tokenize("P0171 / 63-Nm") == ["p0171", "63", "nm"]
