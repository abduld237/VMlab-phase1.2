-- 0009: approved feedback revises the agent's review, and informs future ones.
--
-- When feedback on one agent's review is approved -- automatically for
-- confident positive sentiment, or by a workspace admin -- that agent is re-run
-- on the same analysis with the feedback in hand, and its revised findings are
-- stored beside the original. The original is never overwritten: the page shows
-- the revision by default with the original one click away, and the audit trail
-- of what the AI first said stays intact.
--
-- Revisions are written by the API's service session, like the analysis
-- results themselves.

alter table public.analysis_sections
    add column if not exists revised_items jsonb,
    add column if not exists revision_status text not null default 'none'
        check (revision_status in ('none', 'pending', 'complete', 'failed')),
    add column if not exists revision_requested_at timestamptz,
    add column if not exists revised_at timestamptz,
    -- Every piece of feedback a revision has taken into account, in order.
    add column if not exists revision_feedback_ids uuid[] not null default '{}',
    add column if not exists revision_cost_usd numeric(10, 6) not null default 0,
    add column if not exists revision_error text;

-- What the feedback was about, frozen at the moment it was written. Item
-- indexes refer to the version the person was looking at, and once a section
-- has been revised that is no longer the original list -- so the index alone
-- would point the review queue, and the next revision, at the wrong item.
-- Written by the API (service session); 0008's column grants keep it out of
-- reach of a browser talking to the Data API.
alter table public.feedback
    add column if not exists item_snapshot text;
