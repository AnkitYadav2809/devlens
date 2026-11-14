import re

import pytest

from app.connectors import code, jira, secrets, slack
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


def test_errors_carry_the_services_own_reason():
    import httpx
    from app.connectors.base import describe_status
    google = httpx.Response(403, json={"error": {"code": 403, "message": "Google Drive API has not been used in project 1 before or it is disabled."}})
    assert "Drive API has not been used" in describe_status(google, "Google Drive")
    jira = httpx.Response(404, json={"errorMessages": ["Issue does not exist"]})
    assert "Issue does not exist" in describe_status(jira, "Jira")
    assert describe_status(httpx.Response(500, text="<html>"), "X") == "X returned an error (500)."


def _fake_github(monkeypatch, routes: dict):
    """GitHub answering each path with (status, json); anything else is a 404."""
    import httpx
    from app.connectors import github
    from app.connectors.base import Http

    def handle(request: httpx.Request) -> httpx.Response:
        status, body = routes.get(request.url.path, (404, {"message": "Not Found"}))
        return httpx.Response(status, json=body)

    async def client(secret):
        http = Http("GitHub", base_url="https://api.github.com")
        http.client = httpx.AsyncClient(base_url="https://api.github.com", transport=httpx.MockTransport(handle))
        return http
    monkeypatch.setattr(github, "client", client)
    return github


REPO_INFO = {"full_name": "acme/api", "private": True, "default_branch": "main",
             # What GitHub App installation tokens get: no say on "pull".
             "permissions": {"admin": False, "push": False, "pull": False}}


async def test_github_app_tokens_pass_when_they_can_read_what_a_sync_reads(monkeypatch):
    github = _fake_github(monkeypatch, {
        "/repos/acme/api": (200, REPO_INFO),
        "/repos/acme/api/issues": (200, []),
        "/repos/acme/api/commits": (200, []),
    })
    assert "Connected to acme/api" in await github.test({"repo": "acme/api"}, {"installation_id": 1})


async def test_github_names_the_missing_permission(monkeypatch):
    github = _fake_github(monkeypatch, {
        "/repos/acme/api": (200, REPO_INFO),
        "/repos/acme/api/issues": (403, {"message": "Resource not accessible by integration"}),
        "/repos/acme/api/commits": (200, []),
    })
    with pytest.raises(ConnectorError, match="can't read its issues.*Issues: Read-only.*accept the new permissions"):
        await github.test({"repo": "acme/api"}, {"installation_id": 1})
    with pytest.raises(ConnectorError, match="give it read-only Issues"):
        await github.test({"repo": "acme/api"}, {"token": "github_pat_x"})


async def test_github_hidden_repository_says_how_to_grant_it(monkeypatch):
    github = _fake_github(monkeypatch, {})
    with pytest.raises(ConnectorError, match="isn't visible.*more repositories"):
        await github.test({"repo": "acme/api"}, {"installation_id": 1})


async def test_github_empty_repository_without_issues_still_connects_and_syncs(monkeypatch):
    github = _fake_github(monkeypatch, {
        "/repos/acme/api": (200, REPO_INFO),
        "/repos/acme/api/issues": (410, {"message": "Issues are disabled for this repo"}),
        "/repos/acme/api/commits": (409, {"message": "Git Repository is empty."}),
    })
    assert "Connected" in await github.test({"repo": "acme/api"}, {"installation_id": 1})
    result = await github.sync({"repo": "acme/api"}, {"installation_id": 1}, {})
    assert result.items == []


def test_folder_picker_stays_inside_code_roots(monkeypatch, tmp_path):
    root = tmp_path / "code"
    (root / "api" / ".git").mkdir(parents=True)
    (root / "web" / "node_modules").mkdir(parents=True)
    (root / ".hidden").mkdir()
    (root / "notes.txt").write_text("x")
    outside = tmp_path / "secret"
    outside.mkdir()
    (root / "escape").symlink_to(outside)
    monkeypatch.setattr(code.settings, "CODE_ROOTS", str(root))

    top = code.list_folders(None)
    assert top["path"] == str(root) and top["parent"] is None
    assert [(f["name"], f["git"]) for f in top["folders"]] == [("api", True), ("web", False)]
    web = code.list_folders(str(root / "web"))
    assert web["folders"] == [] and web["parent"] == str(root)
    for bad in (str(tmp_path), str(outside), str(root / "escape"), str(root / ".." / "secret")):
        with pytest.raises(ConnectorError, match="outside"):
            code.list_folders(bad)
    with pytest.raises(ConnectorError, match="Choose a folder"):
        code.check_folder("  ")


def test_folder_picker_lists_roots_when_there_are_several(monkeypatch, tmp_path):
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    monkeypatch.setattr(code.settings, "CODE_ROOTS", f"{tmp_path / 'a'},{tmp_path / 'b'}")
    top = code.list_folders("")
    assert top["path"] is None and [f["path"] for f in top["folders"]] == [str(tmp_path / "a"), str(tmp_path / "b")]
    assert code.list_folders(str(tmp_path / "a"))["has_root_list"] is True


def test_disconnected_means_no_saved_credentials_for_a_source_that_needs_them():
    import inspect
    from app.api.v1 import connectors as api
    from app.db.models import Connector

    # A plain function: an async one returns a (truthy) coroutine and blocks every Test and Sync.
    assert not inspect.iscoroutinefunction(api._disconnected)
    assert api._disconnected(Connector(kind="code", secret=None)) is False
    assert api._disconnected(Connector(kind="slack", secret=None)) is True
    assert api._disconnected(Connector(kind="slack", secret=secrets.encrypt({"token": "x"}))) is False


def _fake_slack(monkeypatch, channels: list[dict], join_error: str | None = None):
    import httpx
    calls = []

    def handle(request: httpx.Request) -> httpx.Response:
        method = request.url.path.rsplit("/", 1)[-1]
        calls.append((request.method, method))
        if method == "auth.test":
            return httpx.Response(200, json={"ok": True, "team": "Acme"})
        if method == "conversations.list":
            return httpx.Response(200, json={"ok": True, "channels": channels})
        if method == "conversations.join":
            return httpx.Response(200, json={"ok": False, "error": join_error} if join_error else {"ok": True})
        return httpx.Response(200, json={"ok": False, "error": "unknown_method"})

    real_init = slack.Slack.__init__

    def init(self, token):
        real_init(self, token)
        self.http.client = httpx.AsyncClient(base_url=slack.API, transport=httpx.MockTransport(handle))
    monkeypatch.setattr(slack.Slack, "__init__", init)
    return calls


async def test_slack_joins_the_public_channels_it_was_given(monkeypatch):
    calls = _fake_slack(monkeypatch, [
        {"id": "C1", "name": "social", "is_private": False, "is_member": False},
        {"id": "C2", "name": "ops", "is_private": False, "is_member": True},
    ])
    assert await slack.test({"channels": ["#social", "#ops"]}, {"token": "xoxb"}) == "Connected to Acme: 2 channel(s) ready."
    assert ("POST", "conversations.join") in calls and calls.count(("POST", "conversations.join")) == 1


async def test_slack_private_channels_still_need_an_invite(monkeypatch):
    _fake_slack(monkeypatch, [{"id": "G1", "name": "secret", "is_private": True, "is_member": False}])
    with pytest.raises(ConnectorError, match=r"invite the app to #secret first") as exc:
        await slack.test({"channels": ["#secret"]}, {"token": "xoxb"})
    assert "reconnect" not in str(exc.value)


async def test_slack_without_the_join_scope_says_to_reconnect(monkeypatch):
    _fake_slack(monkeypatch, [{"id": "C1", "name": "social", "is_private": False, "is_member": False}],
                join_error="missing_scope")
    with pytest.raises(ConnectorError, match=r"#social.*reconnect Slack"):
        await slack.test({"channels": ["#social"]}, {"token": "xoxb"})


def test_github_app_key_errors_say_what_to_fix(monkeypatch, tmp_path):
    from app.connectors import github
    monkeypatch.setattr(github.settings, "GITHUB_APP_PRIVATE_KEY_PATH", "")
    with pytest.raises(ConnectorError, match="isn't set in this process.*restart"):
        github.app_jwt()
    monkeypatch.setattr(github.settings, "GITHUB_APP_PRIVATE_KEY_PATH", str(tmp_path / "missing.pem"))
    with pytest.raises(ConnectorError, match="FileNotFoundError.*missing.pem"):
        github.app_jwt()
