-- Proposal step fix (2026-12-11): the routine must know WHICH writer made the reply, or it puts a change in the
-- wrong prompt (first real run: "later" replies from writer-holding.md were sent to stance-guide.md).
-- card_feedback_reason now also returns reply_category (offer_ready / kb / hitl / hold) and category.
-- Same signature, two extra keys: callers that ignore them are unchanged. Safe to re-run.
create or replace function public.card_feedback_reason(p_run_id text)
returns jsonb language sql stable security definer set search_path = public as $$
    select jsonb_build_object('outcome', outcome, 'human_kind', result->>'human_kind',
                              'human_reason', result->>'human_reason',
                              'reply_category', result->>'reply_category', 'category', result->>'category')
      from public.runs where run_id::text = p_run_id limit 1
$$;
