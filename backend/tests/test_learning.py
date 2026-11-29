import numpy as np

from app.learning import autotests, gaps, recurring, regressions


def test_near_duplicate_questions_group_and_different_ones_dont():
    base = np.random.default_rng(0).normal(size=64)
    same = base + np.random.default_rng(1).normal(scale=0.25, size=64)   # reworded: cos ~0.97
    other = np.random.default_rng(2).normal(size=64)                      # unrelated: cos ~0
    groups = recurring.group([base, other, same])
    assert sorted(map(sorted, groups)) == [[0, 2], [1]]


def test_measured_threshold_separates_real_pairs():
    def pair(cos):  # two unit vectors with the given cosine
        return [np.array([1.0, 0.0]), np.array([cos, (1 - cos * cos) ** 0.5])]
    assert len(recurring.group(pair(0.85))) == 1   # same problem reworded (measured 0.85)
    assert len(recurring.group(pair(0.74))) == 2   # different problems, same service (measured 0.74)


def test_test_questions_expect_the_first_real_quoted_source():
    report = {"likely_causes": [{"evidence": [{"document_id": "tool:ci_status"}, {"document_id": "doc-1"}]}]}
    assert autotests.expected_document(report) == "doc-1"
    assert autotests.expected_document({"likely_causes": []}) is None


QUESTION = """CI fails since the telemetry change:
Traceback (most recent call last):
  File "/home/runner/work/api/api/backend/app/main.py", line 12, in <module>
ModuleNotFoundError: No module named 'opentelemetry.sdk'
##[error]Process completed with exit code 2."""


def test_signatures_keep_the_distinctive_error_and_drop_noise():
    sigs = regressions.signatures(QUESTION)
    assert "modulenotfounderror: no module named 'opentelemetry.sdk'" in sigs
    assert not any("exit code" in s for s in sigs)


def test_the_same_error_in_a_later_ci_log_is_recognized():
    sigs = regressions.signatures(QUESTION)
    later_log = ("CI failure in acme/api: workflow \"CI\" (.github/workflows/ci.yml)\n"
                 "Run 991 (attempt 1) at commit 4f3e2d1c0b9a8f7e6d5c4b3a2f1e0d9c8b7a6f5e, started 2026-12-02T09:14:55Z\n"
                 "Log around the error:\n$ pytest -q\nE   ModuleNotFoundError: No module named 'opentelemetry.sdk'\n")
    assert regressions.first_match(later_log, sigs) == "modulenotfounderror: no module named 'opentelemetry.sdk'"
    assert regressions.first_match("all tests passed", sigs) is None
    deploy = regressions.signatures("Deploy staging fails: Missing STAGING_HOST")
    assert regressions.first_match("$ test -n \"\" || exit 1\nMissing STAGING_HOST\nERROR: Process completed", deploy)


def test_volatile_parts_dont_stop_a_match():
    assert regressions.normalize("2026-12-02T09:14:55Z Timeout after 30000 ms on 10.0.0.1 abc1234def") == \
        regressions.normalize("2026-11-29T10:00:00Z Timeout after 45000 ms on 10.0.0.1 9f8e7d6c5b")


def test_gap_questions_name_files_and_frames():
    q = 'Why does `app/billing/pool.py` fail?\n  File "/srv/app/billing/ledger.py", line 4, in post\nKeyError'
    paths = gaps.mentioned_paths(q)
    assert "app/billing/pool.py" in paths and "/srv/app/billing/ledger.py" in paths
