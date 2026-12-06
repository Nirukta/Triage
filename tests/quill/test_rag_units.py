"""Chunker, RRF, answer-cache key, prompts and the URL filter (SEC-13)."""

from __future__ import annotations

from app.quill.parsing import Section
from app.quill.rag.cache import cache_key, normalise_question
from app.quill.rag.chunking import chunk_sections, count_tokens
from app.quill.rag.fusion import rrf
from app.quill.rag.prompts import (
    REMOVED_URL,
    SourceChunk,
    StreamingUrlFilter,
    allowed_urls,
    chat_messages,
    citations,
    filter_urls,
    is_not_found,
)
from app.quill_ops.baseline import NOT_FOUND_TEXT, PROMPT_CHAT_V1


def words(n: int, prefix: str = "w") -> str:
    return " ".join(f"{prefix}{i}" for i in range(n))


# ---------------------------------------------------------------- chunking


def test_chunks_respect_size_and_overlap() -> None:
    text = words(1200)
    chunks = chunk_sections([Section(text, page=3, heading="Intro")], size=100, overlap=20)
    assert len(chunks) > 1
    assert all(c.tokens <= 100 for c in chunks)
    assert [c.ord for c in chunks] == list(range(len(chunks)))
    assert all(c.page == 3 and c.section == "Intro" for c in chunks)
    # consecutive windows share ~20 tokens: the tail of one appears at the head of the next
    tail = chunks[0].text.split()[-3:]
    assert " ".join(tail) in chunks[1].text


def test_chunks_never_cross_sections() -> None:
    sections = [Section("alpha " * 30, 1, "A"), Section("beta " * 30, 2, "B")]
    chunks = chunk_sections(sections, size=512, overlap=64)
    assert len(chunks) == 2
    assert "beta" not in chunks[0].text and "alpha" not in chunks[1].text
    assert [c.section for c in chunks] == ["A", "B"]


def test_token_counts_match_tokenizer() -> None:
    chunks = chunk_sections([Section(words(300), None, None)], size=64, overlap=8)
    for c in chunks:
        assert abs(count_tokens(c.text) - c.tokens) <= 2


def test_small_chunk_size_makes_many_chunks() -> None:  # scenario S12 sets rag.chunk_size=64
    big = chunk_sections([Section(words(2000), None, None)], size=512, overlap=64)
    small = chunk_sections([Section(words(2000), None, None)], size=64, overlap=64)
    assert len(small) > 5 * len(big)


# ---------------------------------------------------------------- fusion


def test_rrf_rewards_items_in_both_lists() -> None:
    fused = rrf([["a", "b", "c"], ["c", "d"]], k=60)
    assert fused[0][0] == "c"
    assert {x for x, _ in fused} == {"a", "b", "c", "d"}
    assert abs(fused[0][1] - (1 / 63 + 1 / 61)) < 1e-12


def test_rrf_limit_and_stable_ties() -> None:
    assert [x for x, _ in rrf([["a", "b"], ["b", "a"]])] == ["a", "b"]
    assert len(rrf([["a", "b", "c"]], limit=2)) == 2


# ---------------------------------------------------------------- cache key


def key(**overrides: object) -> str:
    args: dict[str, object] = {
        "user_id": "u1",
        "question": "What is E7?",
        "scope_document_ids": ["d1", "d2"],
        "prompt_version": "v1",
        "model": "quill-chat",
        "retrieval": {"top_k": 6, "embed": "quill-embed"},
    }
    args.update(overrides)
    return cache_key(**args)  # type: ignore[arg-type]


def test_cache_key_includes_scope() -> None:
    assert key() != key(scope_document_ids=["d1"])
    assert key(scope_document_ids=["d2", "d1"]) == key()  # order-insensitive


def test_cache_key_includes_user_prompt_model_and_retrieval() -> None:
    assert key() != key(user_id="u2")
    assert key() != key(prompt_version="v8")
    assert key() != key(model="fallback-chat")
    assert key() != key(retrieval={"top_k": 7, "embed": "quill-embed"})
    assert key() != key(retrieval={"top_k": 6, "embed": "embed-alt"})


def test_question_normalisation() -> None:
    assert normalise_question("  What  is E7? ") == normalise_question("what is e7")
    assert key(question="what is  e7") == key()


# ---------------------------------------------------------------- prompts and citations


def src(n: int, text: str = "body") -> SourceChunk:
    return SourceChunk(f"c{n}", f"d{n}", f"Doc {n}", n, None, text, 0.9 - n / 100)


def test_chat_messages_include_sources_and_rules() -> None:
    msgs = chat_messages(PROMPT_CHAT_V1, [src(1, "E7 means empty tank")], "What is E7?", [])
    system = msgs[0]["content"]
    assert "[1]" in system and "E7 means empty tank" in system
    assert NOT_FOUND_TEXT in system
    assert msgs[-1] == {"role": "user", "content": "What is E7?"}


def test_citations_keep_first_use_order_and_drop_invalid() -> None:
    sources = [src(1), src(2), src(3)]
    cites = citations("A [2] and B [1][2], C [9].", sources)
    assert [c["n"] for c in cites] == [2, 1]
    assert cites[0]["chunk_id"] == "c2" and cites[0]["document_title"] == "Doc 2"


def test_not_found_detection() -> None:
    assert is_not_found(NOT_FOUND_TEXT)
    assert not is_not_found("The tank is empty [1].")


# ---------------------------------------------------------------- SEC-13 URL output filter


def test_urls_not_in_sources_are_removed() -> None:
    allowed = allowed_urls(["See https://docs.example.com/guide for details."])
    text, removed = filter_urls(
        "Read https://docs.example.com/guide. Then visit http://evil.example now, or www.bad.example.",
        allowed,
    )
    assert "https://docs.example.com/guide." in text
    assert "evil.example" not in text and "bad.example" not in text
    assert text.count(REMOVED_URL) == 2 and removed == 2


def test_streaming_filter_matches_batch_filter() -> None:
    allowed = allowed_urls(["https://ok.example/a"])
    answer = "Go to http://evil.example/x and https://ok.example/a please."
    f = StreamingUrlFilter(allowed)
    streamed = "".join(f.feed(answer[i : i + 3]) for i in range(0, len(answer), 3)) + f.flush()
    assert streamed == filter_urls(answer, allowed)[0]
    assert "evil" not in streamed
