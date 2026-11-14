from app.ai.schemas import PostmortemDraft
from app.db.models import IncidentEvent, Postmortem
from app.postmortems import service


def _pm(**kw) -> Postmortem:
    base = dict(title="Checkout 500s", severity="high", action_items=[], tags=[], status="draft")
    return Postmortem(**{**base, **kw})


def test_a_draft_fills_only_empty_sections():
    pm = _pm(root_cause="Pool exhausted by a leaked connection in the retry path.", action_items=[{"text": "mine", "done": True}])
    service.merge_draft(pm, PostmortemDraft(
        summary="Checkout failed for 40 minutes.", root_cause="Model's guess", resolution="Rolled back v2.3.",
        action_items=["Add a pool alert"], tags=["Postgres", "#checkout", "postgres", "  "],
    ))
    assert pm.root_cause == "Pool exhausted by a leaked connection in the retry path."  # a person's text stays
    assert pm.summary == "Checkout failed for 40 minutes." and pm.resolution == "Rolled back v2.3."
    assert pm.action_items == [{"text": "mine", "done": True}]  # existing items stay
    assert pm.tags == ["postgres", "checkout"]  # lowercased, de-duplicated, blanks dropped


def test_markdown_puts_cause_and_fix_where_search_finds_them():
    md = service.to_markdown(_pm(
        root_cause="Leaked connection.", resolution="Closed it in the retry path.", tags=["postgres"],
        action_items=[{"text": "Alert on pool usage", "done": False}, {"text": "Load test", "done": True}],
    ))
    assert md.startswith("# Postmortem: Checkout 500s\nSeverity: high. Services: postgres.")
    assert "## Root cause\nLeaked connection." in md and "## Resolution (the fix)\nClosed it in the retry path." in md
    assert "- [ ] Alert on pool usage\n- [x] Load test" in md
    assert "## Impact" not in md  # empty sections are left out


def test_long_timelines_keep_the_start_and_the_end():
    events = [IncidentEvent(time_text=str(i), actor=None, event_type="other", description=f"e{i}") for i in range(100)]
    lines = service._event_lines(events).splitlines()
    assert len(lines) == service.MAX_PROMPT_EVENTS
    assert lines[0].endswith("e0") and lines[-1].endswith("e99")


def test_matches_are_strong_or_the_single_best_possible_one():
    a, b, c = _pm(title="a"), _pm(title="b"), _pm(title="c")
    # Two strong ones both show; a weaker runner-up doesn't.
    assert [(m["postmortem"].title, m["confidence"]) for m in service.rank([(a, 0.77), (b, 0.70), (c, 0.61)])] == \
        [("a", "strong"), ("b", "strong")]
    # Only possibly related: shown only as the best one.
    assert [(m["postmortem"].title, m["confidence"]) for m in service.rank([(a, 0.65), (b, 0.61)])] == [("a", "possible")]
    assert service.rank([(a, 0.47), (b, 0.40)]) == []
