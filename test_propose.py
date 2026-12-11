"""Unit tests for the pure parts of propose.py. Run: python3 -m pytest -q"""
import propose as pp

BOT = pp.SCOUT_BOT_ID
KEY = {"channel": "C0B352QMU4R", "note_ts": "100.5", "card_ts": "100.1", "card_label": "needs_you",
       "human_kind": "no_kb_answer", "human_reason": "no price in kb", "reply_category": "hold", "category": "later"}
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
    assert item["reply_category"] == "hold" and item["category"] == "later"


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
                          (good_row(where_target=""), "change_general, where_target"),
                          (good_row(where_kind="none"), "other than none")):
        assert expected in pp.check_proposals([bad], keys)[1][0]
    good, problems = pp.check_proposals([good_row(), good_row()], keys)
    assert len(good) == 1 and "duplicate" in problems[0]


def test_not_feedback_row_needs_no_change():
    row = good_row(is_feedback=False, change_general="", where_kind="none", where_target="")
    assert pp.check_proposals([row], {("C0B352QMU4R", "100.5")}) == ([{k: row[k] for k in pp.MODEL_FIELDS}], [])


def test_model_cannot_set_the_ai_reply_the_reviewer_sees():
    good, _ = pp.check_proposals([good_row(ai_reply="made up")], {("C0B352QMU4R", "100.5")})
    assert "ai_reply" not in good[0]


def test_unhashable_channel_is_a_problem_not_a_crash():
    good, problems = pp.check_proposals([good_row(channel=["C1"])], {("C0B352QMU4R", "100.5")})
    assert good == [] and "not a pending note" in problems[0]


def test_deleted_note_is_closed_as_not_feedback():
    rows = pp.missing_rows([{"channel": "C1", "note_ts": "1.2"}])
    assert rows[0]["is_feedback"] is False and rows[0]["where_kind"] == "none" and rows[0]["feedback_why"]


def test_unsent_draft_counts_as_the_ai_reply():
    draft = {"ts": "1.3", "bot_id": BOT, "text": "🤖 *AI draft, NOT sent.* Check it and send it from the inbox."}
    sent = {"ts": "1.4", "bot_id": BOT, "text": "🤖 *The AI sent this reply*"}
    prompt = {"ts": "1.5", "bot_id": BOT, "text": "📝 Review this reply. Answer both"}
    assert pp.is_ai_reply(draft) and pp.is_ai_reply(sent) and not pp.is_ai_reply(prompt)


def test_check_rejects_a_non_list():
    assert pp.check_proposals({"a": 1}, set())[1] == ["proposals file must hold a JSON list"]


# ---------- command paths with fake Slack and database ----------

class FakeSlack:
    def __init__(self, *answers):
        self.answers = list(answers)   # each: a thread list, or an exception to raise

    def paged(self, *_args, **_kwargs):
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


KEY2 = {**KEY, "client": "the-studio"}


def test_judge_key_closes_a_note_only_after_two_reads_of_a_real_thread():
    assert pp.judge_key(FakeSlack([CARD, AI], [CARD, AI]), KEY2, {}, pause_s=0) == ("missing", None)
    kind, item = pp.judge_key(FakeSlack([CARD, AI], [CARD, AI, NOTE]), KEY2, {}, pause_s=0)
    assert kind == "item" and item["note"] == NOTE["text"]


def test_judge_key_keeps_the_note_when_slack_reads_empty():
    assert pp.judge_key(FakeSlack([], []), KEY2, {}, pause_s=0)[0] == "warning"


def test_judge_key_closes_a_deleted_thread_and_flags_a_lost_channel():
    gone = pp.judge_key(FakeSlack(RuntimeError("conversations.replies: thread_not_found")), KEY2, {}, pause_s=0)
    lost = pp.judge_key(FakeSlack(RuntimeError("conversations.replies: not_in_channel")), KEY2, {}, pause_s=0)
    slow = pp.judge_key(FakeSlack(RuntimeError("conversations.replies HTTP 500")), KEY2, {}, pause_s=0)
    assert gone == ("missing", None) and lost[0] == "error" and slow[0] == "warning"


class FakeDb:
    def __init__(self, open_after_save):
        self.open_after_save, self.sent = open_after_save, None

    def rpc(self, function, **arguments):
        if function == "card_feedback_propose":
            self.sent = arguments["p_rows"]
            return len(self.sent)
        return self.open_after_save


def run_save(tmp_path, monkeypatch, pending, proposals, open_after_save=()):
    db = FakeDb(list(open_after_save))
    monkeypatch.setattr(pp, "Database", lambda *_: db)
    monkeypatch.setattr(pp, "setting", lambda name, given="": "x")
    (tmp_path / "pending.json").write_text(pp.json.dumps(pending))
    (tmp_path / "proposals.json").write_text(pp.json.dumps(proposals))
    args = pp.argparse.Namespace(supabase_url="", supabase_key="", token="t" * 40,
                                 file=str(tmp_path / "proposals.json"), pending=str(tmp_path / "pending.json"))
    return pp.cmd_save(args), db


def test_save_closes_missing_notes_without_a_proposals_file(tmp_path, monkeypatch):
    summary, db = run_save(tmp_path, monkeypatch, {"items": [], "missing": [{"channel": "C1", "note_ts": "1.2"}]}, "x")
    assert summary["errors"] == "" and db.sent[0]["feedback_why"] == pp.MISSING_WHY


def test_save_takes_the_ai_reply_from_pending_and_fails_on_unanswered(tmp_path, monkeypatch):
    item = {"channel": "C0B352QMU4R", "note_ts": "100.5", "ai_reply": "real reply"}
    other = {"channel": "C0B352QMU4R", "note_ts": "100.6", "ai_reply": ""}
    summary, db = run_save(tmp_path, monkeypatch, {"items": [item, other], "missing": []},
                           [good_row(ai_reply="made up")])
    assert db.sent[0]["ai_reply"] == "real reply" and "1 pending notes got no valid proposal" in summary["errors"]


def test_save_fails_when_the_read_back_still_shows_the_note_open(tmp_path, monkeypatch):
    item = {"channel": "C0B352QMU4R", "note_ts": "100.5", "ai_reply": ""}
    summary, _ = run_save(tmp_path, monkeypatch, {"items": [item], "missing": []}, [good_row()],
                          open_after_save=[{"channel": "C0B352QMU4R", "note_ts": "100.5"}])
    assert "1 rows still have no proposal after save" in summary["errors"]


def test_pending_adds_which_writer_made_the_reply(tmp_path, monkeypatch):
    class Db:
        def rpc(self, function, **_):
            return [{k: v for k, v in KEY.items() if k not in ("reply_category", "category")} | {"run_id": "r1"}]

        def run_reason(self, run_id):
            return {"reply_category": "hold", "category": "later"} if run_id == "r1" else {}
    monkeypatch.setattr(pp, "Database", lambda *_: Db())
    monkeypatch.setattr(pp, "SlackReader", lambda *_: FakeSlack([CARD, AI, NOTE]))
    monkeypatch.setattr(pp, "setting", lambda name, given="": "x")
    out = tmp_path / "pending.json"
    args = pp.argparse.Namespace(supabase_url="", supabase_key="", token="t" * 40, slack_token="", out=str(out), limit=30)
    summary = pp.cmd_pending(args)
    item = pp.json.loads(out.read_text())["items"][0]
    assert summary["errors"] == "" and item["reply_category"] == "hold" and item["category"] == "later"
