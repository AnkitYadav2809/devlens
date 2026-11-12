from datetime import date, datetime
from zoneinfo import ZoneInfo

from app.ai.schemas import DigestExtraction, DigestItem, TimelineEvent
from app.digests.service import due_period, last_full_week, render, verify_highlights
from app.incidents.service import verify_events

CHUNK = "[3:39 pm, 5/10/2026] <PERSON_2> : Suspend kr skta h remove nahi\\n[3:41 pm] <PERSON_3>: deployed hotfix v2.3"


def test_timeline_keeps_only_verbatim_events_and_known_actors():
    events = [
        TimelineEvent(time="3:41 pm", actor="<PERSON_3>", type="deploy", description="Hotfix deployed",
                      excerpt="deployed  HOTFIX v2.3"),
        TimelineEvent(time="4:00 pm", actor="<PERSON_9>", type="fix", description="Invented", excerpt="rolled back db"),
        TimelineEvent(actor="<PERSON_7>", type="weird", description="Suspend only", excerpt="Suspend kr skta h"),
    ]
    kept = verify_events(events, CHUNK.replace("\\n", "\n"))
    assert [e["description"] for e in kept] == ["Hotfix deployed", "Suspend only"]
    assert kept[0]["actor"] == "<PERSON_3>" and kept[0]["event_type"] == "deploy"
    # An actor not in the chunk isn't trusted: the quoted line's speaker is used instead.
    assert kept[1]["actor"] is None and kept[1]["event_type"] == "other"


def test_actor_falls_back_to_the_quoted_speaker():
    chunk = "<PERSON_1>: Checkout API returns 500 since the deploy\n[3:39 pm, 5/10/2026] <PERSON_2> : rolled back"
    kept = verify_events([
        TimelineEvent(actor="PERSON_1", description="a", excerpt="<PERSON_1>: Checkout API returns 500"),
        TimelineEvent(actor="someone", description="b", excerpt="[3:39 pm, 5/10/2026] <PERSON_2> : rolled back"),
    ], chunk)
    assert [e["actor"] for e in kept] == ["<PERSON_1>", "<PERSON_2>"]


def test_timeline_parses_only_valid_iso_times():
    ok = verify_events([TimelineEvent(iso_time="2026-10-05T15:41:00", description="d", excerpt="deployed hotfix")], CHUNK)
    bad = verify_events([TimelineEvent(iso_time="5th Oct", description="d", excerpt="deployed hotfix")], CHUNK)
    assert ok[0]["occurred_at"].isoformat() == "2026-10-05T15:41:00+00:00"
    assert bad[0]["occurred_at"] is None


def test_digest_highlights_need_a_real_source_and_quote():
    sources = [{"document_id": "d1", "title": "chat.json", "content": "Pool exhausted after deploy. We agreed to add a limit."}]
    extraction = DigestExtraction(
        issues=[DigestItem(text="Pool exhausted", source=1, excerpt="pool exhausted after deploy"),
                DigestItem(text="Made up", source=1, excerpt="the CDN is down")],
        decisions=[DigestItem(text="Add a limit", source=1, excerpt="agreed to add a limit"),
                   DigestItem(text="Bad source", source=4, excerpt="agreed")],
    )
    out = verify_highlights(extraction, sources)
    assert [i["text"] for i in out["issues"]] == ["Pool exhausted"]
    assert [i["text"] for i in out["decisions"]] == ["Add a limit"]
    assert out["open_questions"] == [] and out["issues"][0]["title"] == "chat.json"


def test_weekly_period_and_send_time():
    tz = ZoneInfo("Asia/Kolkata")
    wed = datetime(2026, 11, 4, 10, 0, tzinfo=tz)
    assert last_full_week(wed) == (date(2026, 10, 26), date(2026, 11, 1))
    monday_early = datetime(2026, 11, 2, 8, 59, tzinfo=tz)
    monday_late = datetime(2026, 11, 2, 9, 0, tzinfo=tz)
    assert due_period(monday_early, weekday=0, hour=9) is None
    assert due_period(monday_late, weekday=0, hour=9) == (date(2026, 10, 26), date(2026, 11, 1))
    # Later in the week it's still due (catches up after downtime); the unique key prevents repeats.
    assert due_period(wed, weekday=0, hour=9) == (date(2026, 10, 26), date(2026, 11, 1))
    # Friday schedule, checked on Wednesday: last Friday's digest, covering the week before it.
    assert due_period(wed, weekday=4, hour=9) == (date(2026, 10, 19), date(2026, 10, 25))
    assert due_period(datetime(2026, 11, 6, 8, 0, tzinfo=tz), weekday=4, hour=9) is None  # Friday, before 9
    assert due_period(datetime(2026, 11, 6, 9, 30, tzinfo=tz), weekday=4, hour=9) == (date(2026, 10, 26), date(2026, 11, 1))


def test_digest_email_escapes_content():
    content = {
        "project_name": "P <script>", "new_documents": [{"id": "d", "title": "t", "source_type": "chat"}],
        "questions": 3, "debug_runs": 1, "unanswered": 1, "knowledge_gaps": ["why <b>?"],
        "feedback": {"up": 2, "down": 1}, "incidents": {"opened": ["Outage"], "resolved": [], "open": 1},
        "usage": {"tokens": 10, "cost": 0}, "issues": [{"text": "x", "excerpt": "<PERSON_1> said", "title": "chat"}],
        "decisions": [], "open_questions": [], "quiet": False,
    }
    text, page = render(content, date(2026, 10, 26), date(2026, 11, 1), "http://localhost/p")
    assert "<script>" not in page and "&lt;PERSON_1&gt;" in page and "&lt;b&gt;" in page
    assert "Issues raised".upper() in text and "Opened: Outage" in text and "1 open incidents" in text
