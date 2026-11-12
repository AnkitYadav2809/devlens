import pytest

from app.chat import service


@pytest.fixture(autouse=True)
def secrets_only(monkeypatch):
    # Keep unit tests independent of the spaCy model.
    real = service.sanitize
    monkeypatch.setattr(service, "sanitize", lambda t: real(t, detect_pii=False))


async def _stream(pieces):
    sanitizer = service.StreamSanitizer()
    out = [await sanitizer.feed(p) for p in pieces]
    return out + [await sanitizer.flush()]


async def test_stream_releases_whole_sentences_only():
    out = await _stream(["The pool ", "is exhausted. It", " has 10 slots"])
    assert out == ["", "The pool is exhausted.", "", " It has 10 slots"]


async def test_secret_split_across_tokens_is_redacted_before_release():
    out = await _stream(["Use key AKIAABCD", "EFGHIJKLMNOP now.", " Done"])
    joined = "".join(out)
    assert "AKIA" not in joined
    assert "<AWS_ACCESS_KEY>" in joined


async def test_long_text_without_sentence_end_is_flushed_at_a_space():
    out = await _stream(["word " * 100])
    assert out[0] and out[0].endswith(" ")


def test_citations_map_to_sources_and_ignore_out_of_range():
    sources = [
        {"document_id": "d1", "chunk_id": "c1", "content": "pool exhausted"},
        {"document_id": "d2", "chunk_id": "c2", "content": "deploy at 14:00"},
    ]
    cited = service.extract_citations("Pool [2] and [1][1], not [7].", sources, {"d1": "chat", "d2": "log"})
    assert [(c["n"], c["title"]) for c in cited] == [(1, "chat"), (2, "log")]


def test_follow_up_retrieval_includes_previous_question():
    history = [("user", "Why is checkout failing?"), ("assistant", "Pool exhaustion [1].")]
    assert service.retrieval_query("why?", history) == "Why is checkout failing?\nwhy?"


def test_prompt_keeps_recent_history_and_numbers_sources():
    history = [("user", f"q{i}") if i % 2 == 0 else ("assistant", f"a{i}") for i in range(10)]
    messages = service.build_messages(
        project_name="P", document_titles=["chat.json"],
        sources=[{"document_id": "d", "chunk_id": "c", "content": "evidence text"}],
        history=history, question="now?",
    )
    assert "[1] evidence text" in messages[0].content
    assert len(messages) == 1 + service.HISTORY_MESSAGES + 1
    assert messages[-1].content.startswith("now?")
    assert "FOLLOW_UPS" in messages[-1].content


def test_prompt_names_each_sources_origin():
    messages = service.build_messages(
        project_name="P", document_titles=[], history=[], question="q",
        sources=[{"document_id": "d", "chunk_id": "c", "content": "def pool():", "title": "app/db.py", "source_type": "code"}],
    )
    assert "[1] (code: app/db.py) def pool():" in messages[0].content


@pytest.mark.parametrize("raw, expected", [
    (" What caused it? | Who fixed it? | When was it deployed?",
     ["What caused it?", "Who fixed it?", "When was it deployed?"]),
    ("\n1. What caused it?\n2. Who fixed it?\n- How do we test it?",
     ["What caused it?", "Who fixed it?", "How do we test it?"]),
    ("", service.DEFAULT_SUGGESTIONS),
    ("ok | ?", service.DEFAULT_SUGGESTIONS),
    ("question 1 | question 2 | Question 3", service.DEFAULT_SUGGESTIONS),
])
def test_parse_suggestions(raw, expected):
    assert service.parse_suggestions(raw) == expected


@pytest.mark.parametrize("marker", ["FOLLOW_UPS:", "**Follow-ups:**", "Follow ups:"])
async def test_answer_stream_holds_back_follow_up_line(monkeypatch, marker):
    async def fake_astream(_messages):
        for token in ["The pool is ", "exhausted [1].\n", f"{marker} Why? | ", "Who fixed it now?"]:
            yield type("C", (), {"content": token})()
    monkeypatch.setattr(service, "llm", type("L", (), {"astream": staticmethod(fake_astream)})())  # default model

    stream = service.AnswerStream([])
    text = "".join([piece async for piece in stream])
    assert text.strip() == "The pool is exhausted [1]."
    assert stream.suggestions == ["Who fixed it now?"]
