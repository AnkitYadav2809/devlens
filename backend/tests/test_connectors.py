import re

import pytest

from app.connectors import code, jira, secrets, sentry, slack
from app.connectors.base import ConnectorError, Item
from app.connectors.sync import content_hash, prepare


@pytest.mark.parametrize("path, ok", [
    ("app/db/pool.py", True),
    ("Dockerfile", True),
    ("frontend/src/App.tsx", True),
    ("node_modules/react/index.js", False),
    ("dist/app.min.js", False),
    (".env", False),
    (".env.production", False),
    ("certs/server.pem", False),
    ("package-lock.json", False),
    ("assets/logo.png", False),
])
def test_code_file_filter(path, ok):
    assert code.wanted(path) is ok


def test_large_and_binary_files_are_skipped(monkeypatch):
    monkeypatch.setattr(code.settings, "CODE_MAX_FILE_BYTES", 100)
    assert not code.wanted("big.py", 101)
    assert code.decode_source(b"\x00\x01binary") is None
    assert code.decode_source(b"x = '" + b"a" * 2000 + b"'") is None  # minified or generated
    assert code.decode_source(b"def f():\n    return 1\n") == "def f():\n    return 1\n"


def test_code_chunks_carry_path_and_line_numbers():
    text = "\n".join(
        f"def f{n}():\n" + "\n".join(f"    x = {i}  # padding padding padding padding" for i in range(12)) + "\n"
        for n in range(6)
    )
    chunks = code.chunk_code("app/x.py", text)
    assert len(chunks) > 1
    assert chunks[0].startswith("File: app/x.py (lines 1-")
    # The line ranges cover the file exactly once, in order.
    ranges = [tuple(map(int, re.search(r"lines (\d+)-(\d+)", c).group(1, 2))) for c in chunks]
    assert ranges[0][0] == 1 and ranges[-1][1] == len(text.splitlines())
    assert all(b[0] == a[1] + 1 for a, b in zip(ranges, ranges[1:]))
    # Cuts land before a top-level definition where possible.
    assert all(c.splitlines()[1].startswith("def ") for c in chunks)


def test_code_is_redacted_without_ner_and_keeps_paths():
    item = Item(external_id="code:cfg.py", title="cfg.py", source_type="code",
                text='AWS_KEY = "AKIAIOSFODNN7EXAMPLE"\nOWNER = "Priya Sharma"\n')
    title, clean, chunks = prepare(item, set())
    assert title == "cfg.py"
    assert "AKIAIOSFODNN7EXAMPLE" not in clean
    assert chunks[0].startswith("File: cfg.py (lines 1-2)")


def test_issue_items_redact_their_people_everywhere():
    item = Item(external_id="jira:OPS-1", title="OPS-1 rahulk broke checkout", source_type="issue",
                text="Assigned to rahulk.\n\n" + "More detail. " * 200, names=["rahulk"])
    title, clean, chunks = prepare(item, set())
    assert "rahulk" not in title and "rahulk" not in clean
    assert len(chunks) > 1 and chunks[1].startswith(f"{title} (continued)")


def test_content_hash_changes_with_title_or_text():
    a = Item(external_id="x", title="t", source_type="doc", text="body")
    assert content_hash(a) == content_hash(Item(external_id="y", title="t", source_type="doc", text="body"))
    assert content_hash(a) != content_hash(Item(external_id="x", title="t2", source_type="doc", text="body"))


def test_secrets_round_trip_and_fail_cleanly_on_key_change(monkeypatch):
    token = secrets.encrypt({"token": "xoxb-1"})
    assert "xoxb" not in token
    assert secrets.decrypt(token) == {"token": "xoxb-1"}
    monkeypatch.setattr(secrets.settings, "CONNECTOR_SECRET_KEY", "a different key")
    with pytest.raises(ValueError, match="Enter it again"):
        secrets.decrypt(token)


def test_slack_markup_becomes_plain_text():
    users = {"U1": "asha"}
    assert slack.clean("<@U1> see <#C1|ops> and <https://x.io|the dashboard> &amp; &lt;3", users) == \
        "@asha see #ops and the dashboard & <3"


async def test_jira_rich_text_and_jql():
    doc = {"type": "doc", "content": [
        {"type": "paragraph", "content": [{"type": "text", "text": "Pool full"}, {"type": "hardBreak"},
                                          {"type": "mention", "attrs": {"text": "@Asha"}}]},
        {"type": "bulletList", "content": [{"type": "listItem", "content": [
            {"type": "paragraph", "content": [{"type": "text", "text": "raise limit"}]}]}]},
    ]}
    assert jira.adf_text(doc) == "Pool full\n@Asha\n- raise limit\n"
    assert jira._jql({"jql": "project = OPS ORDER BY created DESC"}, "2026-11-01T10:20:30.000+0000") == \
        '(project = OPS) AND updated >= "2026-11-01 10:20" ORDER BY updated ASC'
    with pytest.raises(ConnectorError):
        await jira._client({"site": "not a url"}, {})


def test_sentry_stack_trace_reads_like_a_traceback():
    event = {"entries": [{"type": "exception", "data": {"values": [{
        "type": "TimeoutError", "value": "pool exhausted",
        "stacktrace": {"frames": [
            {"filename": "site-packages/sqlalchemy/pool.py", "lineNo": 10, "function": "get", "inApp": False},
            {"filename": "app/db.py", "lineNo": 42, "function": "connect", "inApp": True,
             "context": [[41, "  # x"], [42, "  return pool.get(timeout=1)"]]},
        ]},
    }]}}]}
    assert sentry.stack_text(event) == (
        "TimeoutError: pool exhausted\n"
        "  at site-packages/sqlalchemy/pool.py:10 in get (library)\n"
        "  at app/db.py:42 in connect\n"
        "      > return pool.get(timeout=1)"
    )


def test_code_folders_need_an_allowed_root(monkeypatch, tmp_path):
    monkeypatch.setattr(code.settings, "CODE_ROOTS", "")
    with pytest.raises(ConnectorError, match="turned off"):
        code.check_folder(str(tmp_path))
    monkeypatch.setattr(code.settings, "CODE_ROOTS", str(tmp_path / "allowed"))
    (tmp_path / "allowed" / "repo").mkdir(parents=True)
    assert code.check_folder(str(tmp_path / "allowed" / "repo")) == (tmp_path / "allowed" / "repo").resolve()
    with pytest.raises(ConnectorError, match="outside"):
        code.check_folder(str(tmp_path))
    with pytest.raises(ConnectorError, match="outside"):
        code.check_folder(str(tmp_path / "allowed" / ".." / "elsewhere"))


async def test_folder_sync_lists_code_and_skips_the_rest(monkeypatch, tmp_path):
    monkeypatch.setattr(code.settings, "CODE_ROOTS", str(tmp_path))
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "main.py").write_text("print('hi')\n")
    (tmp_path / "node_modules").mkdir()
    (tmp_path / "node_modules" / "x.js").write_text("x\n")
    (tmp_path / ".env").write_text("SECRET=1\n")
    result = await code.sync_folder({"path": str(tmp_path)}, {}, {})
    assert [i.external_id for i in result.items] == ["code:app/main.py"]
    assert result.complete == ("code:",)
