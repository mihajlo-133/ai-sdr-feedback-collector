-- AI SDR: change proposals built from the team's Slack card notes (Mihajlo, 2026-12-11). Additive, safe to re-run.
--
-- The daily cloud routine reads each new note (card_feedback) with its card and the AI's reply, and writes ONE
-- proposal per note: is it feedback on what the AI did, the general change, and where in the system it would go.
-- NOTHING is applied automatically. A person sets status to accepted or rejected; only then may someone make
-- the change by hand.
--
-- Access: the anon key (held by the routine) can only call 2 functions:
--   card_feedback_unproposed(limit) -> keys + engine reason of notes that have no proposal yet (no note text)
--   card_feedback_propose(rows)     -> insert new proposals with status 'proposed' (never updates a row)
-- The anon role has no table or view access. Status changes need the service role (Mihajlo, locally).

create table if not exists public.feedback_proposals (
    id              bigserial   primary key,
    channel         text        not null,
    note_ts         text        not null,
    card_ts         text        not null,
    client          text,
    run_id          text,
    is_feedback     boolean     not null,
    feedback_why    text        not null,
    change_general  text        not null default '',
    where_kind      text        not null,
    where_target    text        not null default '',
    confidence      text        not null,
    ai_reply        text        not null default '',
    status          text        not null default 'proposed',
    decided_at      timestamptz,
    decided_by      text,
    decision_note   text,
    proposed_at     timestamptz not null default now(),
    unique (channel, note_ts),
    constraint feedback_proposals_status check (status in ('proposed', 'accepted', 'rejected', 'done')),
    constraint feedback_proposals_confidence check (confidence in ('high', 'medium', 'low')),
    constraint feedback_proposals_where check (where_kind in
        ('prompt', 'kb', 'human_only_rule', 'client_brain', 'client_setting', 'clay', 'slack_card', 'not_engine', 'none'))
);

create index if not exists feedback_proposals_status on public.feedback_proposals (status, proposed_at);

alter table public.feedback_proposals enable row level security;
revoke all on public.feedback_proposals from anon, authenticated;
revoke all on sequence public.feedback_proposals_id_seq from anon, authenticated;

-- What Mihajlo reads: the proposal next to the note. security_invoker: the reader's own rights apply.
create or replace view public.feedback_proposals_review with (security_invoker = true) as
select p.id, p.status, p.client, f.card_label, f.human_kind, f.author_name, f.note_text, p.ai_reply,
       p.is_feedback, p.feedback_why, p.change_general, p.where_kind, p.where_target, p.confidence,
       p.proposed_at, p.decided_at, p.decided_by, p.decision_note, p.channel, p.note_ts, p.card_ts, p.run_id
  from public.feedback_proposals p
  left join public.card_feedback f on f.channel = p.channel and f.note_ts = p.note_ts;
revoke all on public.feedback_proposals_review from anon, authenticated;

create or replace function public.card_feedback_unproposed(p_limit integer default 30)
returns jsonb language sql stable security definer set search_path = public as $$
    select coalesce(jsonb_agg(x order by x->>'note_ts'), '[]'::jsonb) from (
        select jsonb_build_object('channel', f.channel, 'note_ts', f.note_ts, 'card_ts', f.card_ts, 'client', f.client,
                                  'run_id', f.run_id, 'card_label', f.card_label, 'outcome', f.outcome,
                                  'human_kind', f.human_kind, 'human_reason', f.human_reason) as x
          from public.card_feedback f
         where not exists (select 1 from public.feedback_proposals p where p.channel = f.channel and p.note_ts = f.note_ts)
         order by f.note_posted_at
         limit least(greatest(coalesce(p_limit, 30), 1), 100)) s
$$;

create or replace function public.card_feedback_propose(p_rows jsonb)
returns integer language plpgsql security definer set search_path = public as $$
declare saved integer;
begin
    if jsonb_typeof(p_rows) <> 'array' or jsonb_array_length(p_rows) > 100 then
        raise exception 'p_rows must be an array of at most 100 rows';
    end if;
    insert into public.feedback_proposals (channel, note_ts, card_ts, client, run_id, is_feedback, feedback_why,
                                           change_general, where_kind, where_target, confidence, ai_reply)
    select f.channel, f.note_ts, f.card_ts, f.client, f.run_id, r.is_feedback, left(r.feedback_why, 1000),
           left(coalesce(r.change_general, ''), 2000), r.where_kind, left(coalesce(r.where_target, ''), 300),
           r.confidence, left(coalesce(r.ai_reply, ''), 3000)
      from jsonb_to_recordset(p_rows) as r(channel text, note_ts text, is_feedback boolean, feedback_why text,
           change_general text, where_kind text, where_target text, confidence text, ai_reply text)
      join public.card_feedback f on f.channel = r.channel and f.note_ts = r.note_ts   -- only for a stored note
     where r.is_feedback is not null and coalesce(r.feedback_why, '') <> ''
       and r.where_kind in ('prompt', 'kb', 'human_only_rule', 'client_brain', 'client_setting', 'clay',
                            'slack_card', 'not_engine', 'none')
       and r.confidence in ('high', 'medium', 'low')
    on conflict (channel, note_ts) do nothing;                                        -- never overwrite a proposal
    get diagnostics saved = row_count;
    return saved;
end
$$;

revoke execute on function public.card_feedback_unproposed(integer), public.card_feedback_propose(jsonb)
    from public, authenticated;
grant execute on function public.card_feedback_unproposed(integer), public.card_feedback_propose(jsonb)
    to anon, service_role;
