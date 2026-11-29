from types import SimpleNamespace

from app.postmortems import from_sources as src


def test_title_is_the_first_sentence():
    assert src._first_sentence("The pool runs out under load. It was raised to 20.") == "The pool runs out under load."
    assert len(src._first_sentence("x" * 500)) == 200


def test_tags_come_from_cited_code_paths():
    assert src._tags(["app/billing/pool.py", "src/billing/ledger.py", "Slack #ops 2026-11-01"]) == ["billing", "pool", "ledger"]


def test_resolution_says_how_far_the_fix_got():
    fix = SimpleNamespace(status="done", payload={"title": "Raise pool size", "summary": "Pool size 5 -> 20."},
                          result={"pr_number": 7, "pr_url": "https://github.com/acme/api/pull/7", "stage": "deployed"})
    text = src._fix_resolution(fix)
    assert "pull request #7: Raise pool size" in text and "deploy runs on the merge commit passed" in text
    assert src._fix_resolution(SimpleNamespace(status="pending", payload={}, result=None)) == ""
    fix.result["stage"] = "deploy_failed"
    assert "deploy after it failed" in src._fix_resolution(fix)
