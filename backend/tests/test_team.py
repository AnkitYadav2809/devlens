from types import SimpleNamespace

from app.team import agent, service as team

NAMES = {"u1": "Asha Verma", "u2": "Ravi", "u3": "Sooraj Ghosh"}
HANDLES = agent._handles(NAMES)


def test_team_messages_keep_names_but_lose_secrets_and_contacts():
    text = "Ravi, the token is ghp_" + "a" * 36 + " — mail asha@acme.io or call +91 98765 43210"
    out = team.redact(text)
    assert out.startswith("Ravi, the token is <GITHUB_TOKEN>")
    assert "<EMAIL_ADDRESS>" in out and "<PHONE_NUMBER>" in out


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
