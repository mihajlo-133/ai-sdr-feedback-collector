# AI SDR feedback collector

Copies the team's written notes from AI SDR Slack card threads into a review log (Supabase `card_feedback`).

**Collect only.** It reads Slack and calls 4 database functions (`sql/002`) that can add notes and a run row. It never posts to Slack, never edits a card, and never changes prompts, the knowledge base, settings or the engine. Changes happen only in the weekly review, by a person.

- Cards: Scout bot messages with `ai_sdr_card` metadata (or a bot thread message with `ai_sdr_reply`).
- Notes: thread replies written by a person. Reactions are never collected. Notes under 5 words are stored with `counts_as_feedback = false`.
- The reason a reply went to a person (`human_kind`, `human_reason`) is copied from the engine's `runs` row.
- Every run writes one `card_feedback_runs` row, so a missed day is visible.

## Usage

Stdlib only (Python 3.10+). Secrets as arguments:

```bash
python3 collect_feedback.py --channels C0123,C0456 --slack-token 'xoxb-...' \
  --supabase-url 'https://<ref>.supabase.co' --supabase-key '<anon key>' --days 7
```

`--dry-run` reads Slack and writes nothing. Tests: `python3 -m pytest -q`.

## Schedule

Runs daily as a Claude cloud scheduled task. The task prompt holds the channel list and the keys.
