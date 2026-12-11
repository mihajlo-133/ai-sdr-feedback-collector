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

## Proposal step (propose only)

After collecting, the routine turns each new note into ONE change proposal a person can accept or reject:
is it feedback on what the AI did (and why), the general change, where in the system it would go
(`where_map.md`: file and section names only), and a confidence. Stored in `feedback_proposals` (`sql/004`)
with status `proposed`. **Nothing is applied automatically.** Both proposal functions need the routine's own token
(`sql/005`, `--token`): the anon key alone cannot list or write proposals. A note deleted from Slack is closed as
not feedback, so it never blocks the queue. The AI reply shown to the reviewer comes from Slack, not from the model.

```bash
python3 propose.py pending --out pending.json --token ... ...   # notes without a proposal + their card and AI reply
# the routine's model writes proposals.json, following where_map.md
python3 propose.py save --file proposals.json --pending pending.json --token ... ...
```

## Schedule

Runs daily as a Claude cloud scheduled task. The task prompt holds the channel list and the keys.
