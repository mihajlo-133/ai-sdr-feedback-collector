"""Proposal step of the AI SDR feedback loop: turn stored team notes into change proposals a person can accept or reject.

PROPOSE ONLY. Nothing here changes prompts, the knowledge base, settings, Clay or the engine. Two commands:

  pending  Lists notes in the review log (card_feedback) that have no proposal yet, with what is needed to judge
           each one: the note, the card, the AI's reply in the thread and why the engine handed it over.
           Reads Slack (read only) and writes a JSON file. The routine's model then reads that file and
           where_map.md and writes proposals.json (format in where_map.md).
  save     Checks proposals.json and stores each row through card_feedback_propose (sql/004): insert only,
           status 'proposed', one proposal per note, never overwrites one.

Usage (same secrets as collect_feedback.py):
    python3 propose.py pending --out pending.json --slack-token ... --supabase-url ... --supabase-key ...
    python3 propose.py save --file proposals.json --pending pending.json --supabase-url ... --supabase-key ...
"""
import argparse
import html
import json
import sys
from pathlib import Path

from collect_feedback import SCOUT_BOT_ID, Database, SlackReader, card_metadata, setting

WHERE_KINDS = ("prompt", "kb", "human_only_rule", "client_brain", "client_setting", "clay", "slack_card",
               "not_engine", "none")
CONFIDENCE = ("high", "medium", "low")
TEXT_CAP = 3000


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
                child = node.get(key)
                if isinstance(child, (list, dict)):
                    walk(child)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk(message.get("blocks") or [])
    text = "\n".join(p for p in parts if p.strip()) or message.get("text") or ""
    return html.unescape(text).strip()[:TEXT_CAP]


def is_ai_reply(message: dict) -> bool:
    """The bot's thread message that shows the reply the AI sent (or drafted)."""
    meta = message.get("metadata") or {}
    text = (message.get("text") or "").lower()
    return message.get("bot_id") == SCOUT_BOT_ID and (meta.get("event_type") == "ai_sdr_reply" or "ai sent" in text
                                                      or "ai reply" in text or "ai drafted" in text)


def pending_item(key: dict, thread: list) -> dict:
    """Everything the model needs to judge one note. {} when the note is gone from Slack (deleted)."""
    note = next((m for m in thread if m.get("ts") == key["note_ts"]), None)
    if not note:
        return {}
    card = thread[0] if thread else {}
    bot_thread = [block_text(m) for m in thread[1:] if m.get("bot_id") == SCOUT_BOT_ID]
    ai_replies = [block_text(m) for m in thread[1:] if is_ai_reply(m)]
    others = [block_text(m) for m in thread[1:] if not m.get("bot_id") and m.get("ts") != key["note_ts"]]
    return {
        "channel": key["channel"], "note_ts": key["note_ts"], "client": key.get("client"),
        "card_label": key.get("card_label"), "outcome": key.get("outcome"), "human_kind": key.get("human_kind"),
        "human_reason": key.get("human_reason"),
        "note": block_text(note),
        "card": block_text(card),
        "ai_reply": "\n---\n".join(ai_replies)[:TEXT_CAP],
        "bot_thread_messages": bot_thread[:6],
        "other_person_notes": others[:6],
        "has_ai_sdr_metadata": bool(card_metadata(card, thread)),
    }


def check_proposals(proposals, pending_keys: set) -> tuple:
    """(good rows, problems). A row must answer a pending note and use the allowed values."""
    if not isinstance(proposals, list):
        return [], ["proposals file must hold a JSON list"]
    good, problems, seen = [], [], set()
    for index, row in enumerate(proposals):
        if not isinstance(row, dict):
            problems.append(f"row {index}: not an object")
            continue
        key = (row.get("channel"), row.get("note_ts"))
        issue = ("not a pending note" if key not in pending_keys else
                 "duplicate note" if key in seen else
                 "is_feedback must be true or false" if not isinstance(row.get("is_feedback"), bool) else
                 "feedback_why is empty" if not str(row.get("feedback_why") or "").strip() else
                 f"where_kind must be one of {WHERE_KINDS}" if row.get("where_kind") not in WHERE_KINDS else
                 f"confidence must be one of {CONFIDENCE}" if row.get("confidence") not in CONFIDENCE else
                 "a feedback row needs change_general and where_target" if row["is_feedback"] and not (
                     str(row.get("change_general") or "").strip() and str(row.get("where_target") or "").strip()) else
                 "")
        if issue:
            problems.append(f"row {index} {key[1]}: {issue}")
            continue
        seen.add(key)
        good.append({field: row.get(field) for field in ("channel", "note_ts", "is_feedback", "feedback_why",
                                                         "change_general", "where_kind", "where_target",
                                                         "confidence", "ai_reply")})
    return good, problems


# ---------- commands ----------

def cmd_pending(args) -> dict:
    db = Database(setting("SUPABASE_URL", args.supabase_url), setting("SUPABASE_KEY", args.supabase_key))
    slack = SlackReader(setting("SLACK_BOT_TOKEN", args.slack_token))
    keys = db.rpc("card_feedback_unproposed", p_limit=args.limit) or []
    items, errors, threads = [], [], {}
    for key in keys:
        thread_id = (key["channel"], key["card_ts"])
        try:
            if thread_id not in threads:
                threads[thread_id] = slack.paged("conversations.replies", "messages", channel=key["channel"],
                                                 ts=key["card_ts"], include_all_metadata="true", limit=200)
            item = pending_item(key, threads[thread_id])
            if item:
                items.append(item)
            else:
                errors.append(f"{key['channel']} {key['note_ts']}: note not found in Slack")
        except RuntimeError as error:
            errors.append(f"{key['channel']} {key['note_ts']}: {error}")
    Path(args.out).write_text(json.dumps(items, ensure_ascii=False, indent=1), encoding="utf-8")
    return {"pending": len(items), "out": args.out, "errors": "; ".join(errors)}


def cmd_save(args) -> dict:
    db = Database(setting("SUPABASE_URL", args.supabase_url), setting("SUPABASE_KEY", args.supabase_key))
    pending = json.loads(Path(args.pending).read_text(encoding="utf-8"))
    pending_keys = {(item["channel"], item["note_ts"]) for item in pending}
    try:
        proposals = json.loads(Path(args.file).read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        return {"saved": 0, "errors": f"cannot read {args.file}: {error}"}
    good, problems = check_proposals(proposals, pending_keys)
    missing = len(pending_keys - {(row["channel"], row["note_ts"]) for row in good})
    saved = 0
    if good:
        try:
            saved = db.rpc("card_feedback_propose", p_rows=good) or 0
        except RuntimeError as error:
            problems.append(f"save: {error}")
    if saved != len(good):
        problems.append(f"{len(good) - saved} rows not stored by the database (already proposed or unknown note)")
    return {"pending": len(pending_keys), "proposals_ok": len(good), "saved": saved, "not_answered": missing,
            "errors": "; ".join(problems)}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("pending", "save"):
        command = sub.add_parser(name)
        command.add_argument("--supabase-url", default="")
        command.add_argument("--supabase-key", default="")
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
