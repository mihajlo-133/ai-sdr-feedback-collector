-- Hardening after the critic review (2026-12-10). Safe to re-run.
-- 1. A re-save never blanks stored engine data (outcome, human_kind, human_reason): coalesce keeps the old value.
-- 2. A re-save can update a note's text only for the same author (an edited Slack message), never re-attribute it.
-- 3. Input checks: Slack ts format, channel id format, field lengths. Bad rows are refused, not stored.
-- 4. Run rows: numbers must be sane and errors are capped.

create or replace function public.card_feedback_save(p_rows jsonb)
returns integer language plpgsql security definer set search_path = public as $$
declare saved integer;
begin
    if jsonb_typeof(p_rows) <> 'array' or jsonb_array_length(p_rows) > 2000 then
        raise exception 'p_rows must be an array of at most 2000 rows';
    end if;
    if exists (
        select 1 from jsonb_to_recordset(p_rows) as r(channel text, note_ts text, card_ts text, author_id text)
         where coalesce(r.channel, '') !~ '^[CGD][A-Z0-9]{6,15}$'
            or coalesce(r.note_ts, '') !~ '^[0-9]{9,11}\.[0-9]{6}$'
            or coalesce(r.card_ts, '') !~ '^[0-9]{9,11}\.[0-9]{6}$'
            or coalesce(r.author_id, '') !~ '^[UW][A-Z0-9]{6,15}$') then
        raise exception 'p_rows has a row with a bad channel, ts or author id';
    end if;
    insert into public.card_feedback (channel, note_ts, card_ts, client, run_id, card_label, outcome, human_kind,
                                      human_reason, lead_email, author_id, author_name, note_text, words,
                                      counts_as_feedback, note_posted_at, collected_at)
    select r.channel, r.note_ts, r.card_ts, left(r.client, 50), left(r.run_id, 64), left(r.card_label, 30),
           left(r.outcome, 30), left(r.human_kind, 30), left(r.human_reason, 2000), left(r.lead_email, 320),
           r.author_id, left(r.author_name, 200), left(r.note_text, 10000), least(greatest(r.words, 0), 5000),
           r.counts_as_feedback, r.note_posted_at, now()
      from jsonb_to_recordset(p_rows) as r(channel text, note_ts text, card_ts text, client text, run_id text,
           card_label text, outcome text, human_kind text, human_reason text, lead_email text, author_id text,
           author_name text, note_text text, words integer, counts_as_feedback boolean, note_posted_at timestamptz)
    on conflict (channel, note_ts) do update
       set note_text = excluded.note_text, words = excluded.words,
           counts_as_feedback = excluded.counts_as_feedback,
           author_name = coalesce(excluded.author_name, card_feedback.author_name),
           outcome = coalesce(excluded.outcome, card_feedback.outcome),
           human_kind = coalesce(excluded.human_kind, card_feedback.human_kind),
           human_reason = coalesce(excluded.human_reason, card_feedback.human_reason),
           collected_at = now()
     where card_feedback.author_id = excluded.author_id;
    get diagnostics saved = row_count;
    return saved;
end
$$;

create or replace function public.card_feedback_log_run(p_run jsonb)
returns void language plpgsql security definer set search_path = public as $$
begin
    if (p_run->>'channels')::int not between 0 and 500 or (p_run->>'cards_seen')::int not between 0 and 100000
       or (p_run->>'notes_found')::int not between 0 and 100000 or (p_run->>'notes_new')::int not between 0 and 100000
       or abs(extract(epoch from now() - (p_run->>'started_at')::timestamptz)) > 86400 then
        raise exception 'p_run has out-of-range values';
    end if;
    insert into public.card_feedback_runs (started_at, channels, cards_seen, notes_found, notes_new, errors)
    values ((p_run->>'started_at')::timestamptz, (p_run->>'channels')::int, (p_run->>'cards_seen')::int,
            (p_run->>'notes_found')::int, (p_run->>'notes_new')::int, left(coalesce(p_run->>'errors', ''), 5000));
end
$$;

revoke execute on function public.card_feedback_save(jsonb), public.card_feedback_log_run(jsonb) from public, authenticated;
grant execute on function public.card_feedback_save(jsonb), public.card_feedback_log_run(jsonb) to anon, service_role;
