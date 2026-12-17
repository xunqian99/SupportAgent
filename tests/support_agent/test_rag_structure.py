"""Cross-domain ingestion and real PostgreSQL retrieval without model requests."""

import pytest
from sqlalchemy import func

from techresearch.storage import SupportChunk
from techresearch.support.chunking import split_document
from techresearch.support.ingestion import IngestionService
from techresearch.support.parsers import parse_text
from techresearch.support.retrieval import RetrievalError, SupportRetrievalService
from techresearch.support.review import SupportReviewService

from .test_s1_section_source_validation import CharacterCounter
from .test_s2_keyword_fallback import (
    FAR_VECTOR,
    PROFILE,
    QUERY_VECTOR,
    LocalQueryProvider,
    persisted_index,
    seed,
)

HTML = b"""<h2>Rendering</h2>
<dl><dt><span>draw_frame</span>(<i>size</i>)</dt>
<dd><p>Creates one image.</p>
<dl><dt>Arguments</dt><dd>size in pixels</dd></dl>
<p>Returns an image handle.</p></dd>
<dt>close_frame()</dt><dd>Releases the handle.</dd></dl>"""


def ingest(sessions, owner, root, raw=HTML, **options):
    importer = IngestionService(sessions, root, counter=CharacterCounter(), **options)
    job = importer.create_job(owner, "self://render", "Render", raw, "text/html", idempotency_key=None)
    return importer.run(job.id).version_id


def test_configured_import_keeps_each_definition_with_its_nested_fields(session_factory, users, tmp_path, monkeypatch):
    monkeypatch.setenv("SUPPORT_CHUNK_POLICY", "parent_child_v1")
    version = ingest(session_factory, users[0], tmp_path)
    review = SupportReviewService(session_factory, tmp_path)
    doc = review.capture_snapshot(users[0], [version])["versions"][0]
    a, = (c for c in doc["chunks"] if "draw_frame" in c["text"])
    assert "close_frame" not in a["text"]
    assert "size in pixels" in a["text"] and "Returns an image handle" in a["text"]
    assert a["metadata"]["context_policy"] == "parent_child_v1"
    assert doc["body"][a["start"]:a["end"]] == a["text"]
    with session_factory.begin() as db:
        chunk = db.get(SupportChunk, a["id"])
        chunk.metadata_ = {**chunk.metadata_, "parent_span": [a["start"], len(doc["body"])]}
    with pytest.raises(ValueError, match="来源定位"):
        review.capture_snapshot(users[0], [version])


@pytest.mark.parametrize(("needle", "noise"), [
    ("draw_frame", "draw frame draw_frame_extra"),
    ("grid.draw_frame", "grid draw frame net.draw_frame"),
    ("--max-items", "max items --max-items-old"),
    ("flushCache", "flush cache flushCacheNow"),
])
async def test_whole_names_survive_noisy_pg_ranking(session_factory, users, needle, noise):
    owner, other = users
    query = f"怎么用{needle}查看缓存状态？"
    content = [(needle + " is available.", FAR_VECTOR)]
    seed(session_factory, other, content)
    seed(session_factory, owner, content, deleted=True)
    _, keys = seed(session_factory, owner, content)
    seed(session_factory, owner, [((noise + " 缓存 状态 ") * 10, QUERY_VECTOR)] * 32)
    service = SupportRetrievalService(session_factory, profile=PROFILE)
    hits = await service.search(owner, query, None, scheme="keyword", limit=20)
    assert hits[0]["chunk_id"] == keys[0]
    assert sum(needle + " is available." == h["text"] for h in hits) == 1
    provider = LocalQueryProvider()
    hits = await service.search_plan(
        owner, query, provider, scheme="hybrid_rerank", limit=5,
        plan={"queries": ["查看缓存状态"], "ranked_limit": 3},
    )
    assert any(needle + " is available." in d for d in provider.rerank_calls[0][1])
    assert len(provider.embed_calls) == len(provider.rerank_calls) == 1


def test_parent_boundaries_keep_language_and_never_join_repeated_headings():
    doc = parse_text(("# Steps\n\n" + "a" * 160 + "\n\n~~~js\nstart()\n~~~\n\n" +
                      "b" * 160 + "\n\n# Steps\n\nFinish.").encode(), "text/markdown")
    parts = split_document(doc, context_policy="parent_child_v1", counter=CharacterCounter())
    assert all(c.text == doc.body[c.start:c.end] and c.token_count <= 256 for c in parts)
    code, = (c for c in parts if c.kind == "code")
    assert code.language == "js" and "language:js" in code.embedding_text
    assert parts[0].parent_span == code.parent_span == parts[2].parent_span
    assert parts[-1].parent_span != code.parent_span


def test_duplicate_upload_keeps_the_legacy_version(session_factory, users, tmp_path):
    legacy = ingest(session_factory, users[0], tmp_path, context_policy="section_window_v1")
    assert ingest(session_factory, users[0], tmp_path, context_policy="parent_child_v1") == legacy
    doc = SupportReviewService(session_factory, tmp_path).capture_snapshot(users[0], [legacy])["versions"][0]
    assert doc["parser_profile"]["chunking"]["context_policy"] == "section_window_v1"


def test_explicit_lexical_upgrade_keeps_vectors_and_other_users(session_factory, users):
    owner, other = users
    content = [("adjust_size", QUERY_VECTOR)]
    version, ids = seed(session_factory, owner, content)
    foreign, _ = seed(session_factory, other, content)
    with session_factory.begin() as db:
        db.get(SupportChunk, ids[0]).terms = func.to_tsvector("simple", "adjust size")
    before = persisted_index(session_factory, [version])
    service = SupportRetrievalService(session_factory)
    with pytest.raises(RetrievalError):
        service.refresh_terms(owner, [version, foreign])
    assert persisted_index(session_factory, [version]) == before
    assert service.refresh_terms(owner, [version]) == 1
    after = persisted_index(session_factory, [version])
    assert before[0][:2] == after[0][:2] and before[0][2] != after[0][2]
    assert service.refresh_terms(owner, [version]) == 0


async def test_common_symbol_cannot_displace_complementary_evidence(session_factory, users):
    owner = users[0]
    _, ids = seed(session_factory, owner, [
        ("resolution resolution resolution", FAR_VECTOR),
        *((("PixelBuffer", QUERY_VECTOR),) * 25),
    ])
    hits = await SupportRetrievalService(session_factory).search(
        owner, "PixelBuffer resolution 具体参数", None, scheme="keyword", limit=20,
    )
    assert hits[0]["text"] == "PixelBuffer"
    assert ids[0] in {h["chunk_id"] for h in hits}


async def test_reindex_recognizes_complete_legacy_terms_without_embedding(session_factory, users):
    version, keys = seed(session_factory, users[0], [("cache_options", QUERY_VECTOR)])
    with session_factory.begin() as db:
        db.get(SupportChunk, keys[0]).terms = func.to_tsvector("simple", "cache _ options")
    provider = LocalQueryProvider()
    before = persisted_index(session_factory, [version])
    service = SupportRetrievalService(session_factory, profile=PROFILE)
    result = await service.index_version(users[0], version, provider)
    assert not provider.embed_calls and result["status"] == "reused"
    after = persisted_index(session_factory, [version])
    assert after[0][:2] == before[0][:2] and after[0][2] != before[0][2]
    assert service.refresh_terms(users[0], [version]) == 0


async def test_full_parent_expansion_stops_before_next_definition(session_factory, users, tmp_path):
    raw = ("<dl><dt>record_event</dt><dd><p>" + "a" * 150 + "</p><p>" + "b" * 150 +
           "</p><p>" + "c" * 150 + "</p></dd><dt>cancel_event</dt><dd>discard</dd></dl>").encode()
    version = ingest(session_factory, users[0], tmp_path, raw, context_policy="parent_child_v1")
    review = SupportReviewService(session_factory, tmp_path)
    doc = review.capture_snapshot(users[0], [version])["versions"][0]
    rows = doc["chunks"]
    assert len(rows) == 4
    provider = LocalQueryProvider()
    service = SupportRetrievalService(session_factory, profile=PROFILE)
    await service.index_version(users[0], version, provider)
    with session_factory() as db:
        context = service._section_context(db, users[0], PROFILE, [{"chunk_id": r["id"]} for r in rows])
    assert [h["chunk_id"] for h in context[rows[0]["id"]]] == [r["id"] for r in rows[1:3]]
    assert rows[-1]["id"] not in context


def test_parent_limits_and_non_text_boundaries():
    doc = parse_text(("# Details\n\n" + "a" * 2400 +
                      "\n\n| Name | Unit |\n| --- | --- |\n| price | cents |\n\nClosing").encode(), "text/markdown")
    chunks = split_document(doc, counter=CharacterCounter(), context_policy="parent_child_v1")
    table, = (c for c in chunks if c.kind == "table")
    assert table.parent_span is None and table.table_header_method
    assert chunks[-1].parent_span[0] > table.end
    for c in chunks:
        if c.parent_span:
            start, end = c.parent_span
            assert start <= c.start < c.end <= end and end - start <= 768
            assert sum(other.parent_span == c.parent_span for other in chunks) <= 3
    paged = doc.model_copy(update={"page_count": 1})
    old, new = [split_document(paged, counter=CharacterCounter(), context_policy=p)
                for p in ("section_window_v1", "parent_child_v1")]
    assert [(c.start, c.end, c.text) for c in old] == [(c.start, c.end, c.text) for c in new]
    assert not any(c.parent_span for c in new)
