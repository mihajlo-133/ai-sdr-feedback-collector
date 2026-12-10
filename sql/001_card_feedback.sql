-- AI SDR: review log for team feedback on Slack cards (Mihajlo, 2026-12-10).
-- Target: Supabase project prospeqt-ai-sdr-engine (uxlnumdatrhmhaejldli).
--
-- One row per written note a person left in a card's Slack thread. Filled ONLY by the daily collector
-- (slack-feedback/collect_feedback.py, run by a cloud routine). The collector never changes prompts, the
-- knowledge base, settings or cards: it copies notes here, and the weekly review reads them.
-- The reason a reply needed a person (human_kind, human_reason) is copied from public.runs by run_id,
-- so the review sees why the AI handed it over next to what the team wrote.
-- counts_as_feedback: false for one-word or very short notes (fewer than 5 words). Reactions are never stored.
-- Safe to re-run.

create table if not exists public.card_feedback (
    channel             text        not null,
    note_ts             text        not null,
    card_ts             text        not null,
    client              text,
    run_id              text,
    card_label          text,
    outcome             text,
    human_kind          text,
    human_reason        text,
    lead_email          text,
    author_id           text,
    author_name         text,
    note_text           text        not null,
    words               integer     not null,
    counts_as_feedback  boolean     not null,
    note_posted_at      timestamptz not null,
    collected_at        timestamptz not null default now(),
    primary key (channel, note_ts)
);

create index if not exists card_feedback_run_id on public.card_feedback (run_id);
create index if not exists card_feedback_posted on public.card_feedback (note_posted_at);

-- One row per collector run, so a silent stop is visible (no row for a day = the routine did not run).
create table if not exists public.card_feedback_runs (
    id            bigserial   primary key,
    started_at    timestamptz not null,
    finished_at   timestamptz not null default now(),
    channels      integer     not null,
    cards_seen    integer     not null,
    notes_found   integer     not null,
    notes_new     integer     not null,
    errors        text        not null default ''
);

alter table public.card_feedback enable row level security;
alter table public.card_feedback_runs enable row level security;
