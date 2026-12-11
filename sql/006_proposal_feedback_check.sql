-- Critic round 2 (2026-12-11): the rule "a feedback proposal needs a change and a place" lives in the table itself,
-- so no writer (the routine's function or a direct service-role insert) can store a half-empty proposal.
-- Additive. Safe to re-run.
do $$
begin
    if not exists (select 1 from pg_constraint where conname = 'feedback_proposals_feedback_complete') then
        alter table public.feedback_proposals add constraint feedback_proposals_feedback_complete check (
            not is_feedback or (btrim(change_general) <> '' and btrim(where_target) <> '' and where_kind <> 'none'));
    end if;
end $$;
