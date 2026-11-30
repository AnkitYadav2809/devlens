from types import SimpleNamespace

from datetime import date

from app.team import agent, service as team, tasks

NAMES = {"u1": "Asha Verma", "u2": "Ravi", "u3": "Sooraj Ghosh"}
HANDLES = agent._handles(NAMES)


def test_team_messages_keep_names_and_contacts_but_lose_secrets():
    text = "Ravi, the token is ghp_" + "a" * 36 + " — mail asha@acme.io or call +91 98765 43210"
    out = team.redact(text)
    assert out.startswith("Ravi, the token is <GITHUB_TOKEN>")
    assert "asha@acme.io" in out and "+91 98765 43210" in out


def test_the_models_copy_still_loses_contacts():
    from app.privacy.service import sanitize

    hidden = agent.hide_names("mail asha@acme.io, Ravi", NAMES, HANDLES)
    out = sanitize(hidden, detect_names=False).text
    assert "asha@acme.io" not in out and "Ravi" not in out


def test_names_become_handles_for_the_model_and_come_back_for_people():
    hidden = agent.hide_names("@Asha Verma can you pair with ravi? Sooraj Ghosh said it's the pool", NAMES, HANDLES)
    assert all(name.split()[0].lower() not in hidden.lower() for name in NAMES.values())
    assert hidden.count("M") >= 3
    shown = agent.show_names(f"{HANDLES['u2']} should restart the worker", NAMES, HANDLES)
    assert shown == "Ravi should restart the worker"


def test_only_valid_actions_get_through():
    incident = SimpleNamespace(id="inc-1", title="Checkout 500s")
    labels = {"I1": incident}
    ok, _ = agent.parse_action({"type": "assign_task", "assignee": HANDLES["u3"], "title": "Raise the pool size", "due": "2026-12-05"},
                               HANDLES, labels)
    assert ok == {"type": "assign_task", "params": {"assignee_id": "u3", "title": "Raise the pool size", "due": "2026-12-05"}}
    ok, _ = agent.parse_action({"type": "update_incident", "incident": "i1", "status": "resolved", "note": "fixed by #7"}, HANDLES, labels)
    assert ok["params"]["incident_id"] == "inc-1" and ok["params"]["status"] == "resolved"
    for bad, why in [
        ({"type": "assign_task", "assignee": "M99", "title": "x y z"}, "who"),            # unknown person
        ({"type": "update_incident", "incident": "I7", "status": "resolved"}, "which"),  # unknown incident
        ({"type": "update_incident", "incident": "I1"}, "nothing"),                       # no change
        ({"type": "delete_repo"}, "can do"),                                              # not allowed
        ({"type": "open_incident", "title": ""}, "title"),
    ]:
        action, reason = agent.parse_action(bad, HANDLES, labels)
        assert action is None and why in reason
    assert agent.parse_action(None, HANDLES, labels) == (None, None)
    weird, _ = agent.parse_action({"type": "open_incident", "title": "DB down", "severity": "apocalyptic"}, HANDLES, labels)
    assert weird["params"]["severity"] is None


def test_action_cards_read_in_peoples_words():
    card = {"type": "assign_task", "params": {"assignee_id": "u2", "title": "Rotate the key", "due": "2026-12-01"}}
    assert agent.describe(card, NAMES, {}) == 'Assign Ravi: "Rotate the key", due 2026-12-01'


def _task(**kw):
    base = dict(status="open", assignee_id="bob", created_by="alice", extension_due=None, due_date=date(2030, 1, 1))
    return SimpleNamespace(**{**base, **kw})


def test_the_assignee_cant_close_their_own_task_only_send_it_for_review():
    can = tasks.allowed(_task(), "bob", "member")
    assert {"start", "submit", "request_extension", "comment"} <= set(can)
    assert not {"complete", "approve", "cancel", "edit", "reopen"} & set(can)
    in_review = tasks.allowed(_task(status="in_review"), "bob", "member")
    assert in_review == ["comment"]


def test_whoever_set_it_or_an_admin_signs_it_off():
    for who, role in (("alice", "member"), ("carol", "admin")):
        can = tasks.allowed(_task(status="in_review"), who, role)
        assert {"approve", "request_changes", "edit", "cancel"} <= set(can)
        assert "submit" not in can
    assert tasks.allowed(_task(status="in_review"), "dave", "member") == []  # not on it: can't even see it
    assert tasks.allowed(_task(), "viewer1", "viewer") == []


def test_more_time_is_asked_once_and_decided_by_the_setter():
    asked = _task(status="in_progress", extension_due=date(2030, 2, 1))
    assert "request_extension" not in tasks.allowed(asked, "bob", "member")
    assert {"approve_extension", "decline_extension"} <= set(tasks.allowed(asked, "alice", "member"))


def test_your_own_task_you_can_simply_complete():
    mine = _task(assignee_id="alice")
    can = tasks.allowed(mine, "alice", "member")
    assert "complete" in can and "submit" not in can


def test_closed_tasks_can_only_be_reopened_by_the_setter():
    assert tasks.allowed(_task(status="done"), "bob", "member") == ["comment"]
    assert "reopen" in tasks.allowed(_task(status="done"), "alice", "member")


def test_members_cant_assign_to_admins_or_viewers():
    assert tasks.can_assign("member", "admin") is not None
    assert tasks.can_assign("member", "viewer") is not None
    assert tasks.can_assign("member", "member") is None
    assert tasks.can_assign("admin", "admin") is None
    assert tasks.can_assign("admin", None) is not None


def test_files_are_typed_by_their_bytes_not_their_name():
    assert team.classify("x.png", b"\x89PNG\r\n\x1a\n....") == ("image/png", False)
    assert team.classify("shot.png", b"<svg onload=alert(1)>") == ("application/octet-stream", False)
    assert team.classify("app.log", b"ERROR token=abc") == ("text/plain; charset=utf-8", True)
    assert team.classify("notes.txt", b"\x00\x01binary") == ("application/octet-stream", False)
    assert team.classify("r.pdf", b"%PDF-1.7 ...")[0] == "application/pdf"


def test_filenames_lose_paths_and_control_characters():
    assert team.clean_filename("../../etc/passwd") == "passwd"
    assert team.clean_filename("C:\\x\\report\n.pdf") == "report.pdf"
    assert team.clean_filename("") == "file"


def test_the_shared_redis_client_is_only_closed_at_shutdown():
    """get_redis() is one client for the whole process; closing it anywhere else cuts every live
    stream (the bell, team chat) open in that process."""
    import pathlib
    import re

    pattern = re.compile(r"\bredis\.aclose\(\)|get_redis\(\)\.aclose\(\)|\bclient\.aclose\(\)")
    offenders = [str(p) for p in pathlib.Path("app").rglob("*.py")
                 if p.name != "main.py" and "get_redis" in (text := p.read_text()) and pattern.search(text)]
    assert offenders == []


def test_mail_to_reserved_test_domains_is_never_sent():
    from app.core.email import undeliverable

    for to in ("a@example.com", "b@mail.example.org", "c@ci.test", "d@host.localhost", "e@x.invalid", "f@EXAMPLE.NET"):
        assert undeliverable(to), to
    for to in ("ankit@gmail.com", "ops@example-corp.com", "me@company.io"):
        assert not undeliverable(to), to


def test_the_agent_can_turn_a_conversation_into_several_tasks():
    raw = {"type": "create_tasks", "tasks": [
        {"assignee": HANDLES["u1"], "title": "Restore the pool size", "due": "2030-01-02"},
        {"assignee": "M99", "title": "Nobody we know"},
        {"assignee": HANDLES["u2"], "title": "Add an alert on p95"},
    ]}
    action, why = agent.parse_action(raw, HANDLES, {})
    assert why is None and action["type"] == "create_tasks"
    assert [t["assignee_id"] for t in action["params"]["tasks"]] == ["u1", "u2"]
    assert agent.describe(action, NAMES, {}).startswith("Create 2 tasks: Asha Verma: Restore the pool size (due 2030-01-02)")
    assert agent.parse_action({"type": "create_tasks", "tasks": "junk"}, HANDLES, {})[0] is None


def test_direct_messages_are_only_for_their_two_people():
    dm = SimpleNamespace(kind="dm", dm_key="a:b")
    channel = SimpleNamespace(kind="channel", dm_key=None)
    assert team.can_see(dm, "a") and team.can_see(dm, "b") and not team.can_see(dm, "c")
    assert team.can_see(channel, "c")
    assert team.can_see(dm, None)  # DevLens itself, answering when mentioned there
    assert team.dm_members(dm) == ["a", "b"] and team.dm_members(channel) is None


def test_the_daily_email_says_only_what_matters():
    from app.notifications.daily import compose

    today = date(2030, 1, 10)
    assert compose("Asha", [], [], [], today) is None
    text = compose("Asha", [("Fix login", "Checkout", date(2030, 1, 8))], [("Write notes", "Billing")],
                   [("Checkout", 1)], today)
    assert "Good morning, Asha" in text and "overdue by 2 days" in text
    assert "Write notes (Billing)" in text and "Checkout: 1" in text


def test_a_task_is_seen_only_by_the_people_on_it_and_admins():
    t = _task()
    assert tasks.can_view(t, "bob", "member") and tasks.can_view(t, "alice", "member")
    assert tasks.can_view(t, "carol", "admin")
    assert not tasks.can_view(t, "dave", "member") and not tasks.can_view(t, "dave", "viewer")
    assert tasks.visible("carol", "admin") is None and tasks.visible("dave", "member") is not None
    who = {"bob": {"role": "member"}, "alice": {"role": "member"}, "carol": {"role": "admin"}, "dave": {"role": "member"}}
    assert set(tasks.audience(t, who)) == {"bob", "alice", "carol"}
