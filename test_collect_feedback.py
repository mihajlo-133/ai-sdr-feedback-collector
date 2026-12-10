"""Unit tests for the pure parts of collect_feedback.py. Run: python3 -m pytest -q slack-feedback/"""
import collect_feedback as cf

CARD = {"ts": "100.1", "bot_id": cf.SCOUT_BOT_ID, "reply_count": 3,
        "metadata": {"event_type": "ai_sdr_card", "event_payload": {"run_id": "r1", "client": "the-studio",
                                                                     "label": "needs_you", "lead_email": "a@b.co"}}}


def thread(*messages):
    return [CARD] + list(messages)


def test_word_count_ignores_mentions_links_and_emoji():
    assert cf.word_count("<@U123> :+1: <https://x.co|x> good") == 1
    assert cf.word_count("The second sentence is too long, cut it") == 8


def test_short_note_is_stored_but_does_not_count():
    rows = cf.note_rows("C1", CARD, thread({"ts": "100.2", "user": "U1", "text": "ok"}), {}, {})
    assert len(rows) == 1 and rows[0]["counts_as_feedback"] is False


def test_long_note_counts_and_carries_the_reason_from_the_run():
    run = {"outcome": "human", "human_kind": "no_kb_answer", "human_reason": "no approved answer"}
    rows = cf.note_rows("C1", CARD, thread({"ts": "100.2", "user": "U1", "text": "I told her the price is on the call"}),
                        run, {"U1": "Jade"})
    assert rows[0]["counts_as_feedback"] and rows[0]["human_kind"] == "no_kb_answer"
    assert rows[0]["author_name"] == "Jade" and rows[0]["run_id"] == "r1"


def test_bot_messages_and_joins_are_not_notes():
    rows = cf.note_rows("C1", CARD, thread({"ts": "100.2", "bot_id": "B9", "text": "AI sent this reply"},
                                           {"ts": "100.3", "user": "U1", "subtype": "channel_join", "text": "joined"}), {}, {})
    assert rows == []


def test_card_without_ai_sdr_metadata_is_skipped():
    plain = {"ts": "200.1", "bot_id": cf.SCOUT_BOT_ID}
    assert cf.note_rows("C1", plain, [plain, {"ts": "200.2", "user": "U1", "text": "a note with many words here"}], {}, {}) == []


def test_metadata_on_the_bot_thread_message_is_enough():
    card = {"ts": "300.1", "bot_id": cf.SCOUT_BOT_ID}
    reply = {"ts": "300.2", "bot_id": cf.SCOUT_BOT_ID,
             "metadata": {"event_type": "ai_sdr_reply", "event_payload": {"run_id": "r9"}}}
    assert cf.card_metadata(card, [card, reply]) == {"run_id": "r9"}


def test_metadata_from_another_bot_is_ignored():
    card = {"ts": "300.1", "bot_id": cf.SCOUT_BOT_ID}
    other = {"ts": "300.2", "bot_id": "B_OTHER", "metadata": {"event_type": "ai_sdr_reply", "event_payload": {"run_id": "x"}}}
    assert cf.card_metadata(card, [card, other]) == {}


def test_cyrillic_and_html_entities_count_correctly():
    assert cf.word_count("Ово је одговор који бих променио") == 6
    assert cf.word_count("tone &amp; facts") == 2


def test_broadcast_reply_is_a_note_but_a_join_is_not():
    assert cf.is_person_note({"ts": "1.2", "user": "U1", "subtype": "thread_broadcast", "text": "x"}, "1.1")
    assert not cf.is_person_note({"ts": "1.2", "user": "U1", "subtype": "channel_join", "text": "x"}, "1.1")


def test_threads_with_only_scout_replies_are_skipped():
    assert not cf.has_person_reply({"reply_count": 2, "reply_users": ["B0AHKKXQ05Q"]})
    assert cf.has_person_reply({"reply_count": 3, "reply_users": ["U0AJ7PLEN3S", "B0AHKKXQ05Q"]})
    assert cf.has_person_reply({"reply_count": 1})          # no reply_users given: read the thread
    assert not cf.has_person_reply({"reply_users": ["U1"]})  # no replies at all
