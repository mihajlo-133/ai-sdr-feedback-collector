-- Critic fixes for the proposal step (2026-12-11). Additive, safe to re-run.
-- 1. The anon key alone is not enough to list or write proposals: both functions now need the routine's own token,
--    kept in a private table (no anon access). The 004 versions lose anon access.
-- 2. The database itself refuses a feedback row without a change and a place.
-- The token value is set once, outside this file:
--   insert into public.feedback_proposal_secrets (name, value) values ('propose_token', '<token>')
--   on conflict (name) do update set value = excluded.value;

create table if not exists public.feedback_proposal_secrets (
    name   text primary key,
    value  text not null
);
alter table public.feedback_proposal_secrets enable row level security;
revoke all on public.feedback_proposal_secrets from anon, authenticated;

create or replace function public.feedback_proposal_token_ok(p_token text)
returns boolean language sql stable security definer set search_path = public as $$
    select exists (select 1 from public.feedback_proposal_secrets
                    where name = 'propose_token' and length(value) >= 32 and value = p_token)
$$;
revoke execute on function public.feedback_proposal_token_ok(text) from public, anon, authenticated;

create or replace function public.card_feedback_unproposed(p_token text, p_limit integer default 30)
returns jsonb language plpgsql stable security definer set search_path = public as $$
begin
    if not public.feedback_proposal_token_ok(p_token) then
        raise exception 'bad token';
    end if;
    return public.card_feedback_unproposed(p_limit);
end
$$;

create or replace function public.card_feedback_propose(p_token text, p_rows jsonb)
returns integer language plpgsql security definer set search_path = public as $$
declare bad integer;
begin
    if not public.feedback_proposal_token_ok(p_token) then
        raise exception 'bad token';
    end if;
    if jsonb_typeof(p_rows) <> 'array' then
        raise exception 'p_rows must be an array';
    end if;
    select count(*) into bad
      from jsonb_to_recordset(p_rows) as r(is_feedback boolean, change_general text, where_kind text, where_target text)
     where r.is_feedback and (coalesce(trim(r.change_general), '') = '' or coalesce(trim(r.where_target), '') = ''
                              or r.where_kind = 'none');
    if bad > 0 then
        raise exception '% feedback rows have no change, no place, or where_kind none', bad;
    end if;
    return public.card_feedback_propose(p_rows);
end
$$;

revoke execute on function public.card_feedback_unproposed(integer), public.card_feedback_propose(jsonb)
    from public, anon, authenticated;
revoke execute on function public.card_feedback_unproposed(text, integer), public.card_feedback_propose(text, jsonb)
    from public, authenticated;
grant execute on function public.card_feedback_unproposed(text, integer), public.card_feedback_propose(text, jsonb)
    to anon, service_role;
