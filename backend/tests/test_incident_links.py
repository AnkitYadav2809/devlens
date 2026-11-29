from types import SimpleNamespace

from app.incidents import linking


def _fix(stage, **result):
    return SimpleNamespace(id="f1", project_id="p", status="done", payload={"title": "Install otel in CI"},
                           result={"stage": stage, "pr_number": 7, "pr_url": "https://github.com/a/b/pull/7",
                                   "opened_at": "2026-11-30T10:00:00+00:00", **result})


def test_each_fix_stage_reads_as_a_timeline_line():
    assert linking.stage_event(_fix("deployed"), "deployed") == "Fix pull request #7 deployed: the runs on the merge commit passed"
    assert "merged automatically" in linking.stage_event(_fix("merged", merged_by="devlens"), "merged")
    assert linking.stage_event(_fix("deploy_failed"), "deploy_failed") == "Deploy failed after merging fix pull request #7"
    assert linking.stage_event(_fix("checks"), "unknown") is None


def test_fix_history_starts_with_the_pull_request():
    history = linking.fix_history(_fix("merged", merged_at="2026-11-30T10:20:00+00:00"))
    assert history[0][0].startswith("Fix pull request #7 opened: Install otel in CI")
    assert history[1][0] == "Fix pull request #7 merged"


def test_ci_events_quote_the_end_of_the_failure_log():
    log = "CI failure in a/b ...\n\nLog around the error:\n$ pytest -q\nE   ModuleNotFoundError: No module named 'x'\nERROR: Process completed with exit code 2."
    assert linking._error_lines(log).endswith("ERROR: Process completed with exit code 2.")
    assert "ModuleNotFoundError" in linking._error_lines(log)
