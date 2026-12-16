-- ---------------------------------------------------------------------------
-- 0010: the traffic-light object inventory (Abdul's proposal, chapter 01).
--
-- Every visible object in the photo, boxed and rated green / amber / red by how
-- well the AI recognised and understood it, plus the shares of each. Written
-- after the review, beside the after-image, so it follows the same status
-- pattern as image_status. Additive only: rows and code that predate it are
-- unaffected ('none' by default).
-- ---------------------------------------------------------------------------
alter table public.analyses
    add column if not exists inventory jsonb,
    add column if not exists inventory_status text not null default 'none'
        check (inventory_status in ('none', 'pending', 'complete', 'failed')),
    add column if not exists inventory_cost_usd numeric(10, 6);
