"""Unit tests for the pure parts of propose.py. Run: python3 -m pytest -q"""
import propose as pp

BOT = pp.SCOUT_BOT_ID
KEY = {"channel": "C0B352QMU4R", "note_ts": "100.5", "card_ts": "100.1", "card_label": "needs_you",
       "human_kind": "no_kb_answer", "human_reason": "no price in kb"}
CARD = {"ts": "100.1", "bot_id": BOT, "text": "fallback",
        "blocks": [{"type": "section", "text": {"type": "mrkdwn", "text": "*Needs you* - Anna asked about price"}},
                   {"type": "context", "elements": [{"type": "mrkdwn", "text": "Lead: anna@x.co"}]}],
        "metadata": {"event_type": "ai_sdr_card", "event_payload": {"run_id": "r1"}}}
AI = {"ts": "100.2", "bot_id": BOT, "text": "*AI sent this reply:*\n&gt;Hi Anna, the price is 5k."}
NOTE = {"ts": "100.5", "user": "U1", "text": "We never quote price in email, it should hand off"}


def good_row(**change):
    row = {"channel": "C0B352QMU4R", "note_ts": "100.5", "is_feedback": True, "feedback_why": "about the price",
           "change_general": "hand off price questions", "where_kind": "kb", "where_target": "kb_rows > price",
           "confidence": "high", "ai_reply": "Hi Anna"}
    row.update(change)
    return row


def test_block_text_reads_blocks_and_unescapes():
    assert pp.block_text(CARD) == "*Needs you* - Anna asked about price\nLead: anna@x.co"
    assert pp.block_text({"text": "a &amp; b"}) == "a & b"


def test_block_text_reads_rich_text_notes():
    note = {"text": "fb", "blocks": [{"type": "rich_text", "elements": [{"type": "rich_text_section", "elements": [
        {"type": "text", "text": "too pushy "}, {"type": "user", "user_id": "U9"}]}]}]}
    assert pp.block_text(note) == "too pushy \n<@U9>"


def test_pending_item_has_note_card_and_ai_reply():
    item = pp.pending_item(KEY, [CARD, AI, NOTE])
    assert item["note"] == NOTE["text"] and "Anna asked about price" in item["card"]
    assert "price is 5k" in item["ai_reply"] and item["has_ai_sdr_metadata"]
    assert item["human_kind"] == "no_kb_answer"


def test_deleted_note_gives_empty_item():
    assert pp.pending_item(KEY, [CARD, AI]) == {}


def test_check_accepts_a_good_row_and_drops_unknown_fields():
    good, problems = pp.check_proposals([good_row(extra="x")], {("C0B352QMU4R", "100.5")})
    assert problems == [] and len(good) == 1 and "extra" not in good[0]


def test_check_rejects_rows_for_notes_that_are_not_pending():
    good, problems = pp.check_proposals([good_row(note_ts="999.1")], {("C0B352QMU4R", "100.5")})
    assert good == [] and "not a pending note" in problems[0]


def test_check_rejects_bad_values_and_duplicates():
    keys = {("C0B352QMU4R", "100.5")}
    for bad, expected in ((good_row(where_kind="engine"), "where_kind"), (good_row(confidence="sure"), "confidence"),
                          (good_row(is_feedback="yes"), "is_feedback"), (good_row(feedback_why=" "), "feedback_why"),
                          (good_row(where_target=""), "change_general and where_target")):
        assert expected in pp.check_proposals([bad], keys)[1][0]
    good, problems = pp.check_proposals([good_row(), good_row()], keys)
    assert len(good) == 1 and "duplicate" in problems[0]


def test_not_feedback_row_needs_no_change():
    row = good_row(is_feedback=False, change_general="", where_kind="none", where_target="")
    assert pp.check_proposals([row], {("C0B352QMU4R", "100.5")}) == ([{k: row[k] for k in (
        "channel", "note_ts", "is_feedback", "feedback_why", "change_general", "where_kind", "where_target",
        "confidence", "ai_reply")}], [])


def test_check_rejects_a_non_list():
    assert pp.check_proposals({"a": 1}, set())[1] == ["proposals file must hold a JSON list"]
