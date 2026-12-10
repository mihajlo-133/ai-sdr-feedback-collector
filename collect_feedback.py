"""Copy the team's written notes from AI SDR Slack card threads into the review log (Supabase card_feedback).

COLLECT ONLY. This script reads Slack and stores notes through 4 database functions (sql/002): it can add notes
and a run row, nothing else. It never posts to Slack, never edits a card, and never touches prompts, the knowledge
base, client settings or the engine. Changes to the AI SDR happen only in the weekly review, by a person.

Which cards: messages posted by the Scout bot that carry AI SDR metadata, on the card itself
(event_type "ai_sdr_card") or on one of the bot's own thread messages (event_type "ai_sdr_reply").
Which notes: thread replies written by a person (not a bot). Reactions are never collected.
A note under MIN_WORDS words is stored with counts_as_feedback = false.

Usage (secrets as arguments: a cloud routine's shell can mangle environment variables):
    python3 collect_feedback.py --channels C0123,C0456 --slack-token 'xoxb-...' \
        --supabase-url 'https://<ref>.supabase.co' --supabase-key '<anon key>' [--days 14] [--dry-run]
Locally, a missing argument falls back to the environment, then to the local secrets files.
"""
import argparse
import html
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
SCOUT_BOT_ID = "B0AHKKXQ05Q"
SCOUT_IDS = {"B0AHKKXQ05Q", "U0AHP8A45T6"}   # reply_users lists Scout by its bot id (seen 2026-12-10); user id too, to be safe
NOTE_SUBTYPES = ("thread_broadcast", "file_share")   # a person's note can carry one of these
CARD_EVENTS = ("ai_sdr_card", "ai_sdr_reply")
MIN_WORDS = 5
SLACK_PAUSE_S = 1.2          # stays under Slack tier-3 limits (50 calls a minute)
TIMEOUT_S = 30


# ---------- settings ----------

def setting(name: str, given: str = "") -> str:
    value = (given or os.environ.get(name, "")).strip()
    if value:
        return value
    local = {
        "SLACK_BOT_TOKEN": (REPO / "secrets/prospeqt/slack.md", r"xoxb-[A-Za-z0-9-]+"),
        "SUPABASE_URL": (REPO / "secrets/prospeqt/ai-sdr-engine-supabase.md", r"https://[a-z0-9]+\.supabase\.co"),
        "SUPABASE_KEY": (REPO / "secrets/prospeqt/ai-sdr-feedback-collector.md", r"SUPABASE_ANON_KEY=(\S+)"),
    }
    path, pattern = local[name]
    match = re.search(pattern, path.read_text(encoding="utf-8")) if path.exists() else None
    if not match:
        sys.exit(f"{name} is not set (environment variable or {path})")
    return match.group(match.lastindex or 0)


# ---------- pure logic (unit tested) ----------

def word_count(text: str) -> int:
    """Words a person wrote: mentions, links, emoji codes and punctuation do not count."""
    cleaned = re.sub(r"<[@#!][^>]*>|<https?://[^>]*>|:[a-z0-9_+-]+:", " ", html.unescape(text or ""))
    return len(re.findall(r"[^\W_]+(?:'[^\W_]+)?", cleaned))   # any alphabet: Serbian Cyrillic counts too


def card_metadata(card: dict, thread: list) -> dict:
    """The AI SDR payload for a card: from the card, else from the bot's own thread messages. {} = not an AI SDR card."""
    for message in [card] + [m for m in thread if m.get("bot_id") == SCOUT_BOT_ID]:
        meta = message.get("metadata") or {}
        if meta.get("event_type") in CARD_EVENTS:
            return meta.get("event_payload") or {}
    return {}


def is_person_note(message: dict, card_ts: str) -> bool:
    return (message.get("ts") != card_ts and not message.get("bot_id")
            and message.get("subtype") in (None, *NOTE_SUBTYPES)
            and bool((message.get("text") or "").strip()) and bool(message.get("user")))


def has_person_reply(card: dict) -> bool:
    """Skip threads where only Scout replied (its own AI reply + review prompt): saves one Slack call per card."""
    repliers = set(card.get("reply_users") or [])
    return bool(card.get("reply_count")) and (not repliers or bool(repliers - SCOUT_IDS))


def note_rows(channel: str, card: dict, thread: list, run: dict, names: dict) -> list:
    """One review-log row per person's note in this card's thread."""
    meta = card_metadata(card, thread)
    if not meta:
        return []
    rows = []
    for message in thread:
        if not is_person_note(message, card["ts"]):
            continue
        words = word_count(message["text"])
        rows.append({
            "channel": channel, "note_ts": message["ts"], "card_ts": card["ts"],
            "client": meta.get("client") or None, "run_id": meta.get("run_id") or None,
            "card_label": meta.get("label") or None, "lead_email": meta.get("lead_email") or None,
            "outcome": run.get("outcome"), "human_kind": run.get("human_kind") or meta.get("human_kind") or None,
            "human_reason": run.get("human_reason"),
            "author_id": message["user"], "author_name": names.get(message["user"]),
            "note_text": message["text"], "words": words, "counts_as_feedback": words >= MIN_WORDS,
            "note_posted_at": datetime.fromtimestamp(float(message["ts"]), timezone.utc).isoformat(),
        })
    return rows


# ---------- Slack (read only) ----------

class SlackReader:
    def __init__(self, token: str):
        self.token = token

    def get(self, method: str, **params) -> dict:
        url = f"https://slack.com/api/{method}?" + urllib.parse.urlencode(params)
        request = urllib.request.Request(url, headers={"Authorization": f"Bearer {self.token}"})
        for _ in range(4):
            try:
                with urllib.request.urlopen(request, timeout=TIMEOUT_S) as response:
                    body = json.load(response)
            except urllib.error.HTTPError as error:
                if error.code == 429:
                    time.sleep(int(error.headers.get("Retry-After", "10")))
                    continue
                raise RuntimeError(f"{method} HTTP {error.code}") from error
            except (urllib.error.URLError, OSError) as error:   # no network, proxy refused the host
                raise RuntimeError(f"{method}: {error}") from error
            time.sleep(SLACK_PAUSE_S)
            if not body.get("ok"):
                raise RuntimeError(f"{method}: {body.get('error')}")
            return body
        raise RuntimeError(f"{method}: still rate limited")

    def paged(self, method: str, key: str, **params) -> list:
        items, cursor = [], ""
        while True:
            body = self.get(method, **params, **({"cursor": cursor} if cursor else {}))
            items += body.get(key, [])
            cursor = (body.get("response_metadata") or {}).get("next_cursor", "")
            if not cursor:
                return items


# ---------- Supabase ----------

class Database:
    def __init__(self, url: str, key: str):
        self.url, self.key = url.rstrip("/"), key

    def call(self, method: str, path: str, body=None, prefer: str = ""):
        headers = {"apikey": self.key, "Authorization": f"Bearer {self.key}", "Content-Type": "application/json"}
        if prefer:
            headers["Prefer"] = prefer
        request = urllib.request.Request(f"{self.url}/rest/v1/{path}", method=method, headers=headers,
                                         data=None if body is None else json.dumps(body).encode())
        try:
            with urllib.request.urlopen(request, timeout=TIMEOUT_S) as response:
                text = response.read().decode()
        except urllib.error.HTTPError as error:
            raise RuntimeError(f"{method} {path.split('?')[0]} -> {error.code}: {error.read().decode()[:300]}") from None
        except (urllib.error.URLError, OSError) as error:
            raise RuntimeError(f"{method} {path.split('?')[0]}: {error}") from None
        return json.loads(text) if text else None

    def rpc(self, function: str, **arguments):
        return self.call("POST", f"rpc/{function}", arguments)

    def run_reason(self, run_id: str) -> dict:
        """outcome + why it went to a person, from the engine's runs log. {} when the run is unknown."""
        return (self.rpc("card_feedback_reason", p_run_id=run_id) or {}) if run_id else {}

    def known_notes(self, channel: str) -> set:
        return set(self.rpc("card_feedback_known", p_channel=channel) or [])

    def save_notes(self, rows: list) -> None:
        if rows:
            self.rpc("card_feedback_save", p_rows=rows)

    def save_run(self, row: dict) -> None:
        self.rpc("card_feedback_log_run", p_run=row)


# ---------- the run ----------

def read_history(slack: SlackReader, channel: str, oldest: str) -> list:
    """Channel messages since `oldest`. Once (2026-12-10) Slack returned an empty list for a channel that had a card
    and the next call returned it, so an empty answer is asked again once."""
    for attempt in range(2):
        history = slack.paged("conversations.history", "messages", channel=channel, oldest=oldest,
                              include_all_metadata="true", limit=200)
        if history or attempt:
            return history
        time.sleep(10)
    return []


def collect(slack: SlackReader, db: Database, channels: list, days: float, dry_run: bool) -> dict:
    started = datetime.now(timezone.utc)
    oldest = str(int(time.time() - days * 86400))   # Slack: a decimal `oldest` can silently return nothing
    counts, errors, names = {"cards": 0, "found": 0, "new": 0}, [], {}
    for channel in channels:
        try:
            history = read_history(slack, channel, oldest)
            known = db.known_notes(channel)
        except RuntimeError as error:
            errors.append(f"{channel}: {error}")
            continue
        rows = []
        for card in history:
            if card.get("bot_id") != SCOUT_BOT_ID or not has_person_reply(card):
                continue
            try:   # one bad thread must not lose the notes of the other cards
                thread = slack.paged("conversations.replies", "messages", channel=channel, ts=card["ts"],
                                     include_all_metadata="true", limit=200)
                meta = card_metadata(card, thread)
                if not meta:
                    continue
                counts["cards"] += 1
                for message in thread:
                    if is_person_note(message, card["ts"]) and message["user"] not in names:
                        names[message["user"]] = (slack.get("users.info", user=message["user"])["user"]
                                                  .get("real_name") or message["user"])
                rows += note_rows(channel, card, thread, db.run_reason(meta.get("run_id", "")), names)
            except RuntimeError as error:
                errors.append(f"{channel} card {card['ts']}: {error}")
        counts["found"] += len(rows)
        counts["new"] += sum(row["note_ts"] not in known for row in rows)
        if not dry_run:
            try:
                db.save_notes(rows)
            except RuntimeError as error:
                errors.append(f"{channel} save: {error}")
    summary = {"started_at": started.isoformat(), "channels": len(channels), "cards_seen": counts["cards"],
               "notes_found": counts["found"], "notes_new": counts["new"], "errors": "; ".join(errors)}
    if not dry_run:
        try:
            db.save_run(summary)
        except RuntimeError as error:   # the run row is the health signal: say loudly that it is missing
            summary["errors"] = "; ".join(filter(None, [summary["errors"], f"run row not saved: {error}"]))
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--channels", required=True, help="comma-separated Slack channel ids")
    parser.add_argument("--slack-token", default="")
    parser.add_argument("--supabase-url", default="")
    parser.add_argument("--supabase-key", default="", help="the project's anon key is enough (sql/002)")
    parser.add_argument("--days", type=float, default=14, help="cards posted in the last N days (notes are re-read, saved once)")
    parser.add_argument("--dry-run", action="store_true", help="read Slack, write nothing")
    args = parser.parse_args()
    channels = sorted({c.strip() for c in args.channels.split(",") if c.strip()})
    if not channels:
        sys.exit("no channels given: nothing to collect")
    summary = collect(SlackReader(setting("SLACK_BOT_TOKEN", args.slack_token)),
                      Database(setting("SUPABASE_URL", args.supabase_url), setting("SUPABASE_KEY", args.supabase_key)),
                      channels, args.days, args.dry_run)
    print(json.dumps(summary))
    sys.exit(1 if summary["errors"] else 0)


if __name__ == "__main__":
    main()
