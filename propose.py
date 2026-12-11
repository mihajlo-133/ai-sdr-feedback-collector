"""Proposal step of the AI SDR feedback loop: turn stored team notes into change proposals a person can accept or reject.

PROPOSE ONLY. Nothing here changes prompts, the knowledge base, settings, Clay or the engine. Two commands:

  pending  Lists notes in the review log (card_feedback) that have no proposal yet, with what is needed to judge
           each one: the note, the card, the AI's reply in the thread and why the engine handed it over.
           Reads Slack (read only) and writes pending.json. The routine's model then reads it with where_map.md
           and writes proposals.json. A note deleted from Slack cannot be judged: it goes under "missing".
  save     Checks proposals.json and stores the rows through card_feedback_propose (sql/004 + 005): insert only,
           status 'proposed', one proposal per note, never overwrites one. The AI reply shown to the reviewer is
           copied from pending.json, never from the model. "missing" notes are closed as not feedback, so they
           never block the queue. Fails when a pending note got no valid proposal.

Usage (same secrets as collect_feedback.py, plus the routine's proposal token from sql/005):
    python3 propose.py pending --out pending.json --slack-token ... --supabase-url ... --supabase-key ... --token ...
    python3 propose.py save --file proposals.json --pending pending.json --supabase-url ... --supabase-key ... --token ...
"""
import argparse
import html
import json
import os
import re
import sys
import time
from pathlib import Path

from collect_feedback import REPO, SCOUT_BOT_ID, Database, SlackReader, card_metadata, setting

WHERE_KINDS = ("prompt", "kb", "human_only_rule", "client_brain", "client_setting", "clay", "slack_card",
               "not_engine", "none")
CONFIDENCE = ("high", "medium", "low")
MODEL_FIELDS = ("channel", "note_ts", "is_feedback", "feedback_why", "change_general", "where_kind", "where_target",
                "confidence")
MISSING_WHY = "The note (or its card) was deleted in Slack before it could be reviewed."
GONE_ERRORS = ("thread_not_found", "channel_not_found", "message_not_found")   # Slack: the thing is deleted for good
TEXT_CAP = 3000


def propose_token(given: str) -> str:
    value = (given or os.environ.get("PROPOSE_TOKEN", "")).strip()
    path = REPO / "secrets/prospeqt/ai-sdr-feedback-collector.md"
    if not value and path.exists():
        match = re.search(r"PROPOSE_TOKEN=(\S+)", path.read_text(encoding="utf-8"))
        value = match.group(1) if match else ""
    if not value:
        sys.exit("PROPOSE_TOKEN is not set (--token, environment variable or the local secrets file)")
    return value


# ---------- pure logic (unit tested) ----------

def block_text(message: dict) -> str:
    """Readable text of a Slack message: its blocks (cards keep the lead's message there), else its text."""
    parts = []

    def walk(node):
        if isinstance(node, dict):
            if node.get("type") in ("mrkdwn", "plain_text", "text") and isinstance(node.get("text"), str):
                parts.append(node["text"])
            elif node.get("type") == "user" and node.get("user_id"):
                parts.append(f"<@{node['user_id']}>")
            elif node.get("type") == "link" and node.get("url"):
                parts.append(node.get("text") or node["url"])
            for key in ("text", "fields", "elements", "blocks"):
                if isinstance(node.get(key), (list, dict)):
                    walk(node[key])
        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk(message.get("blocks") or [])
    text = "\n".join(p for p in parts if p.strip()) or message.get("text") or ""
    return html.unescape(text).strip()[:TEXT_CAP]


def is_ai_reply(message: dict) -> bool:
    """The bot's thread message that shows the reply the AI sent, or its draft that was not sent."""
    meta = message.get("metadata") or {}
    text = (message.get("text") or "").lower()
    return message.get("bot_id") == SCOUT_BOT_ID and (meta.get("event_type") == "ai_sdr_reply" or "ai sent" in text
                                                      or "ai draft" in text)


def pending_item(key: dict, thread: list) -> dict:
    """Everything the model needs to judge one note. {} when the note is gone from Slack (deleted)."""
    note = next((m for m in thread if m.get("ts") == key["note_ts"]), None)
    if not note:
        return {}
    card = thread[0] if thread else {}
    return {
        "channel": key["channel"], "note_ts": key["note_ts"], "client": key.get("client"),
        "card_label": key.get("card_label"), "outcome": key.get("outcome"), "human_kind": key.get("human_kind"),
        "human_reason": key.get("human_reason"),
        "reply_category": key.get("reply_category") or "", "category": key.get("category") or "",
        "note": block_text(note),
        "card": block_text(card),
        "ai_reply": "\n---\n".join(block_text(m) for m in thread[1:] if is_ai_reply(m))[:TEXT_CAP],
        "bot_thread_messages": [block_text(m) for m in thread[1:] if m.get("bot_id") == SCOUT_BOT_ID][:6],
        "other_person_notes": [block_text(m) for m in thread[1:]
                               if not m.get("bot_id") and m.get("ts") != key["note_ts"]][:6],
        "has_ai_sdr_metadata": bool(card_metadata(card, thread)),
    }


def check_proposals(proposals, pending_keys: set) -> tuple:
    """(good rows with only the model's fields, problems). A row must answer a pending note with allowed values."""
    if not isinstance(proposals, list):
        return [], ["proposals file must hold a JSON list"]
    good, problems, seen = [], [], set()
    for index, row in enumerate(proposals):
        if not isinstance(row, dict):
            problems.append(f"row {index}: not an object")
            continue
        key = (str(row.get("channel")), str(row.get("note_ts")))
        issue = ("not a pending note" if key not in pending_keys else
                 "duplicate note" if key in seen else
                 "is_feedback must be true or false" if not isinstance(row.get("is_feedback"), bool) else
                 "feedback_why is empty" if not str(row.get("feedback_why") or "").strip() else
                 f"where_kind must be one of {WHERE_KINDS}" if row.get("where_kind") not in WHERE_KINDS else
                 f"confidence must be one of {CONFIDENCE}" if row.get("confidence") not in CONFIDENCE else
                 "a feedback row needs change_general, where_target and a where_kind other than none"
                 if row["is_feedback"] and not (str(row.get("change_general") or "").strip()
                                                and str(row.get("where_target") or "").strip()
                                                and row["where_kind"] != "none") else
                 "")
        if issue:
            problems.append(f"row {index} {key[1]}: {issue}")
            continue
        seen.add(key)
        good.append({field: row.get(field) for field in MODEL_FIELDS})
    return good, problems


def missing_rows(missing: list) -> list:
    """A deleted note can never be judged: close it, so it does not sit at the head of the queue forever."""
    return [{"channel": key["channel"], "note_ts": key["note_ts"], "is_feedback": False, "feedback_why": MISSING_WHY,
             "change_general": "", "where_kind": "none", "where_target": "", "confidence": "high", "ai_reply": ""}
            for key in missing]


# ---------- commands ----------

def read_thread(slack, key: dict) -> list:
    return slack.paged("conversations.replies", "messages", channel=key["channel"], ts=key["card_ts"],
                       include_all_metadata="true", limit=200)


def judge_key(slack, key: dict, threads: dict, pause_s: float = 5) -> tuple:
    """("item", item) | ("missing", None) | ("warning", text) | ("error", text) for one pending note.
    A note is closed as missing only when Slack says the thread is gone, or two reads of a non-empty thread both
    lack it (Slack once returned an empty list by mistake, 2026-12-10). Other read errors keep it queued."""
    thread_id = (key["channel"], key["card_ts"])
    try:
        if thread_id not in threads:
            threads[thread_id] = read_thread(slack, key)
        item = pending_item(key, threads[thread_id])
        if item:
            return "item", item
        time.sleep(pause_s)
        threads[thread_id] = read_thread(slack, key)
        item = pending_item(key, threads[thread_id])
        if item:
            return "item", item
        return ("missing", None) if threads[thread_id] else ("warning", f"{key['note_ts']}: thread read empty twice")
    except RuntimeError as error:
        text = f"{key['channel']} {key['note_ts']}: {error}"
        if str(error).endswith(GONE_ERRORS):
            return "missing", None
        return ("error", text) if str(error).endswith("not_in_channel") else ("warning", text)


def cmd_pending(args) -> dict:
    Path(args.out).write_text(json.dumps({"items": [], "missing": []}), encoding="utf-8")   # never leave a stale file
    db = Database(setting("SUPABASE_URL", args.supabase_url), setting("SUPABASE_KEY", args.supabase_key))
    slack = SlackReader(setting("SLACK_BOT_TOKEN", args.slack_token))
    try:
        keys = db.rpc("card_feedback_unproposed", p_token=propose_token(args.token), p_limit=args.limit) or []
    except RuntimeError as error:
        return {"pending": 0, "errors": f"unproposed: {error}"}
    found = {"item": [], "missing": [], "warning": [], "error": []}
    threads = {}
    for key in keys:
        try:   # which writer made the reply decides where a change goes (where_map.md)
            reason = db.run_reason(key.get("run_id") or "")
            key = {**key, "reply_category": reason.get("reply_category"), "category": reason.get("category")}
        except RuntimeError as error:
            found["warning"].append(f"{key['note_ts']}: run reason: {error}")
        kind, value = judge_key(slack, key, threads)
        found[kind].append(value if kind != "missing" else {"channel": key["channel"], "note_ts": key["note_ts"]})
    Path(args.out).write_text(json.dumps({"items": found["item"], "missing": found["missing"]}, ensure_ascii=False,
                                         indent=1), encoding="utf-8")
    return {"pending": len(found["item"]), "missing": len(found["missing"]), "out": args.out,
            "warnings": "; ".join(found["warning"]), "errors": "; ".join(found["error"])}


def cmd_save(args) -> dict:
    db = Database(setting("SUPABASE_URL", args.supabase_url), setting("SUPABASE_KEY", args.supabase_key))
    token = propose_token(args.token)
    try:
        pending = json.loads(Path(args.pending).read_text(encoding="utf-8"))
        items, missing = pending["items"], pending["missing"]
    except (OSError, ValueError, KeyError, TypeError) as error:
        return {"saved": 0, "errors": f"cannot read {args.pending}: {error}"}
    replies = {(item["channel"], item["note_ts"]): item.get("ai_reply") or "" for item in items}
    try:
        proposals = json.loads(Path(args.file).read_text(encoding="utf-8")) if items else []
    except (OSError, ValueError) as error:
        return {"saved": 0, "errors": f"cannot read {args.file}: {error}"}
    good, problems = check_proposals(proposals, set(replies))
    for row in good:
        row["ai_reply"] = replies[(row["channel"], row["note_ts"])]
    rows = good + missing_rows(missing)
    saved = 0
    try:
        if rows:
            saved = db.rpc("card_feedback_propose", p_token=token, p_rows=rows) or 0
        # read back: every row we sent must now have a proposal (new or from an earlier save)
        still_open = {(k["channel"], k["note_ts"]) for k in db.rpc("card_feedback_unproposed", p_token=token,
                                                                    p_limit=100) or []}
        unstored = sum((row["channel"], row["note_ts"]) in still_open for row in rows)
    except RuntimeError as error:
        problems.append(f"save: {error}")
        unstored = len(rows)
    if unstored:
        problems.append(f"{unstored} rows still have no proposal after save")
    not_answered = len(set(replies) - {(row["channel"], row["note_ts"]) for row in good})
    if not_answered:
        problems.append(f"{not_answered} pending notes got no valid proposal")
    return {"pending": len(items), "missing_closed": len(missing), "proposals_ok": len(good), "saved": saved,
            "not_answered": not_answered, "errors": "; ".join(problems)}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("pending", "save"):
        command = sub.add_parser(name)
        command.add_argument("--supabase-url", default="")
        command.add_argument("--supabase-key", default="")
        command.add_argument("--token", default="", help="the routine's proposal token (sql/005)")
        if name == "pending":
            command.add_argument("--slack-token", default="")
            command.add_argument("--out", default="pending.json")
            command.add_argument("--limit", type=int, default=30)
        else:
            command.add_argument("--file", default="proposals.json")
            command.add_argument("--pending", default="pending.json")
    args = parser.parse_args()
    summary = cmd_pending(args) if args.command == "pending" else cmd_save(args)
    print(json.dumps(summary))
    sys.exit(1 if summary["errors"] else 0)


if __name__ == "__main__":
    main()
