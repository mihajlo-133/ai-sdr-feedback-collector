-- AI SDR review log: the only 4 things the daily feedback collector may do, as functions.
-- Target: Supabase project prospeqt-ai-sdr-engine (uxlnumdatrhmhaejldli).
--
-- Why: the collector runs as a cloud routine whose prompt holds its key. With these functions it needs only the
-- project's public (anon) key, not the service role key. The anon role cannot read or write any table directly
-- (row security on, no policies, grants revoked below). It can only call these 4 functions:
--   card_feedback_known(channel)  -> note_ts already stored for a channel
--   card_feedback_reason(run_id)  -> outcome, human_kind, human_reason of one engine run
--   card_feedback_save(rows)      -> upsert notes into card_feedback (max 2000 rows, note max 10000 chars)
--   card_feedback_log_run(row)    -> one row in card_feedback_runs
-- None of them changes prompts, the knowledge base, settings, jobs or runs. Safe to re-run.

revoke all on public.card_feedback from anon, authenticated;
revoke all on public.card_feedback_runs from anon, authenticated;
revoke all on sequence public.card_feedback_runs_id_seq from anon, authenticated;

create or replace function public.card_feedback_known(p_channel text)
returns setof text language sql stable security definer set search_path = public as $$
    select note_ts from public.card_feedback where channel = p_channel
$$;

create or replace function public.card_feedback_reason(p_run_id text)
returns jsonb language sql stable security definer set search_path = public as $$
    select jsonb_build_object('outcome', outcome, 'human_kind', result->>'human_kind', 'human_reason', result->>'human_reason')
      from public.runs where run_id::text = p_run_id limit 1
$$;

create or replace function public.card_feedback_save(p_rows jsonb)
returns integer language plpgsql security definer set search_path = public as $$
declare saved integer;
begin
    if jsonb_typeof(p_rows) <> 'array' or jsonb_array_length(p_rows) > 2000 then
        raise exception 'p_rows must be an array of at most 2000 rows';
    end if;
    insert into public.card_feedback (channel, note_ts, card_ts, client, run_id, card_label, outcome, human_kind,
                                      human_reason, lead_email, author_id, author_name, note_text, words,
                                      counts_as_feedback, note_posted_at, collected_at)
    select r.channel, r.note_ts, r.card_ts, r.client, r.run_id, r.card_label, r.outcome, r.human_kind,
           r.human_reason, r.lead_email, r.author_id, r.author_name, left(r.note_text, 10000), r.words,
           r.counts_as_feedback, r.note_posted_at, now()
      from jsonb_to_recordset(p_rows) as r(channel text, note_ts text, card_ts text, client text, run_id text,
           card_label text, outcome text, human_kind text, human_reason text, lead_email text, author_id text,
           author_name text, note_text text, words integer, counts_as_feedback boolean, note_posted_at timestamptz)
    on conflict (channel, note_ts) do update
       set note_text = excluded.note_text, words = excluded.words,
           counts_as_feedback = excluded.counts_as_feedback, author_name = excluded.author_name,
           outcome = excluded.outcome, human_kind = excluded.human_kind, human_reason = excluded.human_reason,
           collected_at = now();
    get diagnostics saved = row_count;
    return saved;
end
$$;

create or replace function public.card_feedback_log_run(p_run jsonb)
returns void language sql security definer set search_path = public as $$
    insert into public.card_feedback_runs (started_at, channels, cards_seen, notes_found, notes_new, errors)
    values ((p_run->>'started_at')::timestamptz, (p_run->>'channels')::int, (p_run->>'cards_seen')::int,
            (p_run->>'notes_found')::int, (p_run->>'notes_new')::int, left(coalesce(p_run->>'errors', ''), 5000))
$$;

revoke execute on function public.card_feedback_known(text), public.card_feedback_reason(text),
    public.card_feedback_save(jsonb), public.card_feedback_log_run(jsonb) from public, authenticated;
grant execute on function public.card_feedback_known(text), public.card_feedback_reason(text),
    public.card_feedback_save(jsonb), public.card_feedback_log_run(jsonb) to anon, service_role;
