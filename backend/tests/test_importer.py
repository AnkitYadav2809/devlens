import json

import pytest

from app.knowledge import importer
from app.privacy.service import sanitize


@pytest.fixture(autouse=True)
def secrets_only(monkeypatch):
    # Keep unit tests independent of the spaCy model.
    monkeypatch.setattr(importer, "sanitize", lambda t, **kw: sanitize(t, detect_pii=False, **kw))


def test_parses_message_list():
    raw = json.dumps([
        {"user": "alice", "text": "deploy failed"},
        {"author": {"name": "bob"}, "content": "check the pool"},
        {"user": "carol", "text": ""},
    ])
    assert importer.parse_chat_export(raw) == ("alice: deploy failed\nbob: check the pool", ["alice", "bob"])


def test_parses_telegram_style_export():
    raw = json.dumps({"messages": [
        {"from": "dan", "date": "2026-01-01", "text": ["see ", {"type": "code", "text": "x()"}]},
    ]})
    assert importer.parse_chat_export(raw) == ("2026-01-01 dan: see x()", ["dan"])


@pytest.mark.parametrize("raw", ["not json", "{}", "[]", '[{"user": "a"}]'])
def test_rejects_unusable_exports(raw):
    with pytest.raises(importer.ImportRejected):
        importer.parse_chat_export(raw)


def test_rejects_unsupported_extension_and_binary():
    with pytest.raises(importer.ImportRejected):
        importer.build_preview("dump.exe", b"x", None)
    with pytest.raises(importer.ImportRejected):
        importer.build_preview("log.txt", b"\xff\xfe\x00bad", None)


def test_rejects_oversized_upload(monkeypatch):
    monkeypatch.setattr(importer.settings, "IMPORT_MAX_BYTES", 10)
    with pytest.raises(importer.ImportRejected):
        importer.build_preview("big.txt", b"x" * 11, None)


def test_preview_is_sanitized_and_counts_findings():
    data = json.dumps([{"user": "ops", "text": "key AKIAABCDEFGHIJKLMNOP leaked"}]).encode()
    preview = importer.build_preview("chat.json", data, None)
    assert "AKIAABCDEFGHIJKLMNOP" not in preview.sanitized_content
    assert preview.findings == {"AWS_ACCESS_KEY": 1, "PERSON": 1}
    assert preview.sanitized_content.startswith("<PERSON_1>: key")
    assert preview.source_type == "chat"


def test_chunks_cover_long_text():
    text = "\n\n".join(f"paragraph {i} " + "word " * 100 for i in range(20))
    chunks = importer.chunk_text(text)
    assert len(chunks) > 1
    assert all(len(c) <= 1200 for c in chunks)


async def test_embedding_refuses_unsanitized_chunks():
    with pytest.raises(ValueError):
        await importer.embed_chunks(["leak ghp_" + "a" * 36])


WHATSAPP = (
    "[3:38 pm, 5/10/2026] Bhavya Pruthi Sir: can't remove a member\n"
    "[3:39 pm, 5/10/2026] Sooraj Ghosh : suspend kr skta h, sooraj ne bola\n"
    "[3:41 pm, 5/10/2026] Vijay EZ: @all migration added @Sooraj Ghosh\n"
    "5/10/26, 4:18 pm - Utkarsh: ok\n"
    "[4:19 pm, 5/10/2026] Security code changed. Tap to learn more: x\n"
)


def test_whatsapp_senders_include_both_formats_and_skip_system_lines():
    assert importer.whatsapp_senders(WHATSAPP) == [
        "Bhavya Pruthi Sir", "Sooraj Ghosh", "Vijay EZ", "Utkarsh",
    ]


def test_mentions_are_capitalized_names_only():
    assert importer.mentioned_names("@all ping @Utkarsh EZ and @Vikash Kumar free ho") == ["Utkarsh EZ", "Vikash Kumar"]


def test_whatsapp_participants_are_redacted_everywhere_with_stable_labels():
    preview = importer.build_preview("WhatsApp Chat.txt", WHATSAPP.encode(), None)
    text = preview.sanitized_content
    for name in ("Bhavya", "Pruthi", "Sooraj", "sooraj", "Ghosh", "Vijay", "Utkarsh"):
        assert name not in text
    assert "<PERSON_2> : suspend kr skta h, <PERSON_2> ne bola" in text
    assert "@<PERSON_2>" in text
    assert "@all" in text
    assert preview.source_type == "chat"
    assert set(preview.findings) == {"PERSON"}


def test_plain_text_mentions_are_not_names():
    preview = importer.build_preview("Main.md", b"Use @Override on toString", None)
    assert preview.sanitized_content == "Use @Override on toString"


def test_log_lines_are_not_mistaken_for_chat_senders():
    log = ("2026-11-13 14:07:42 ERROR checkout: PaymentClient.charge failed\n"
           "2026-11-13 14:09:10 INFO deploy: api v2.14.0 rolled out\n")
    from app.knowledge import importer
    assert importer.whatsapp_senders(log) == []
    for filename, kind in (("api.log", None), ("notes.txt", "log"), ("app.txt", "code")):
        preview = importer.build_preview(filename, log.encode(), kind)
        assert preview.name_hashes == [] and "checkout" in preview.sanitized_content
