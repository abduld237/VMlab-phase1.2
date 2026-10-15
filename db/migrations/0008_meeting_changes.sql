-- Self-serve sign-up, reviewable feedback, the AI-edited image, and a daily cap.
--
-- Four changes from the October meeting with the client, kept in one migration
-- because they ship together and none of them adds a table: every new column
-- lands on a table the RLS startup guard (main.py) already covers.

-- ---------------------------------------------------------------------------
-- 1. Self-serve sign-up creates its own workspace.
--
-- Phase 1 provisioned every user by hand (db/provision_user.sql), and anyone
-- who signed in unprovisioned met "user is not assigned to a workspace" at the
-- first API call. A new sign-up now gets a fresh tenant, that tenant's brand
-- row, and an admin profile, all inside the auth insert's own transaction.
--
-- It is opt-in on purpose. Only users created by the sign-up form, which sets
-- raw_user_meta_data.self_signup = true, are provisioned. Users created any
-- other way -- the Supabase dashboard, a script, a future invitation that must
-- join an *existing* workspace -- are left alone, so the trigger can never hand
-- someone a workspace they were not meant to have.
--
-- Client-supplied metadata is safe to act on here because it cannot choose
-- anything that matters. The trigger always creates a NEW tenant and always
-- makes its creator the admin of it; metadata only supplies a display name and
-- a company name. There is no value a caller can send that joins another
-- tenant or raises a role.
--
-- security definer is what lets it insert despite 0006 revoking insert on
-- profiles from authenticated -- and that revoke is still the protection
-- everywhere else, because only this function, with its fixed choices, gets
-- past it.
-- ---------------------------------------------------------------------------
create or replace function public.handle_new_user()
returns trigger
language plpgsql
security definer
set search_path = public, pg_catalog
as $$
declare
    meta         jsonb := coalesce(new.raw_user_meta_data, '{}'::jsonb);
    person       text  := nullif(btrim(meta ->> 'name'), '');
    company      text  := nullif(btrim(meta ->> 'company'), '');
    local_part   text  := split_part(coalesce(new.email, ''), '@', 1);
    workspace    text;
    slug_base    text;
    new_tenant   uuid;
begin
    if coalesce(meta ->> 'self_signup', '') <> 'true' then
        return new;
    end if;
    if exists (select 1 from public.profiles where user_id = new.id) then
        return new;
    end if;

    workspace := left(coalesce(
        company,
        person || '''s workspace',
        nullif(local_part, '') || '''s workspace',
        'New workspace'
    ), 120);

    -- A readable prefix plus eight hex characters of the user's own id. The id
    -- is unique, so a collision on the slug's unique constraint -- which would
    -- fail the whole sign-up with an error the user cannot act on -- needs two
    -- users whose ids share their first 32 bits of md5 *and* the same prefix.
    slug_base := btrim(regexp_replace(lower(coalesce(company, person, local_part, 'workspace')),
                                      '[^a-z0-9]+', '-', 'g'), '-');
    if slug_base = '' then
        slug_base := 'workspace';
    end if;

    insert into public.tenants (slug, name)
    values (left(slug_base, 40) || '-' || substr(md5(new.id::text), 1, 8), workspace)
    returning id into new_tenant;

    insert into public.brand_identity (tenant_id, brand_name)
    values (new_tenant, coalesce(company, workspace));

    insert into public.profiles (user_id, tenant_id, role, display_name)
    values (new.id, new_tenant, 'admin', coalesce(person, local_part));

    insert into public.audit_log (tenant_id, actor_id, action, resource_type, resource_id)
    values (new_tenant, new.id, 'tenant.self_signup', 'tenant', new_tenant::text);

    return new;
end;
$$;

revoke execute on function public.handle_new_user() from public;

drop trigger if exists on_auth_user_created on auth.users;
create trigger on_auth_user_created
    after insert on auth.users
    for each row execute function public.handle_new_user();

comment on function public.handle_new_user() is
    'Provisions a workspace for users created by the sign-up form (self_signup metadata). '
    'Always a new tenant, always admin of it; metadata supplies names only.';

comment on table public.tenants is
    'One retailer workspace. Created by self-serve sign-up (handle_new_user) or by an administrator.';

-- ---------------------------------------------------------------------------
-- 2. A daily analysis cap per workspace.
--
-- Open sign-up means anyone can run analyses on the client's OpenRouter
-- account, and the AI-edited image makes each run several times dearer. Until
-- billing exists this is the only thing standing between a stranger and the
-- bill. Null means unlimited; the three pilot workspaces keep that.
-- ---------------------------------------------------------------------------
alter table public.tenants
    add column if not exists daily_analysis_limit integer default 5
        check (daily_analysis_limit is null or daily_analysis_limit >= 0);

update public.tenants
set daily_analysis_limit = null
where slug in ('pilot-one', 'pilot-two', 'pilot-three');

-- ---------------------------------------------------------------------------
-- 3. Feedback: free text without a verdict, sentiment, and an approval state.
--
-- A user can now leave a written comment on an agent's review without also
-- choosing a verdict, so the verdict becomes optional -- but a row must still
-- say *something*.
--
-- approval_status is the gate the client asked for: positive feedback is
-- approved automatically, anything else waits for a workspace admin. Nothing
-- is deleted; negative feedback is the most useful signal there is.
-- ---------------------------------------------------------------------------
alter table public.feedback alter column verdict drop not null;

alter table public.feedback
    add column if not exists sentiment text
        check (sentiment in ('positive', 'neutral', 'negative')),
    add column if not exists sentiment_confidence numeric(3, 2)
        check (sentiment_confidence between 0 and 1),
    add column if not exists sentiment_reason text,
    add column if not exists classified_at timestamptz,
    add column if not exists approval_status text not null default 'pending'
        check (approval_status in ('pending', 'approved', 'rejected')),
    add column if not exists reviewed_by uuid references auth.users (id) on delete set null,
    add column if not exists reviewed_at timestamptz;

alter table public.feedback drop constraint if exists feedback_says_something;
alter table public.feedback add constraint feedback_says_something
    check (verdict is not null or nullif(btrim(correction), '') is not null);

create index if not exists feedback_tenant_status_idx
    on public.feedback (tenant_id, approval_status, created_at desc);

-- The generic tenant policy from 0004 let any member update any feedback row
-- in the workspace. Harmless while feedback was a rating; once there is an
-- approval state it means a user could approve their own negative feedback.
-- Updating feedback is now a workspace admin's act and nobody else's.
drop policy if exists feedback_tenant_update on public.feedback;
drop policy if exists feedback_admin_review on public.feedback;
create policy feedback_admin_review on public.feedback
    for update to authenticated
    using (tenant_id = public.current_tenant_id() and public.is_tenant_admin())
    with check (tenant_id = public.current_tenant_id());

-- Reading feedback: your own, or everyone's in the workspace if you are its
-- admin. The generic policy let any member read every comment in the
-- workspace, which was tolerable for star ratings and is not for written
-- criticism of a colleague's work.
drop policy if exists feedback_tenant_select on public.feedback;
drop policy if exists feedback_select_own_or_admin on public.feedback;
create policy feedback_select_own_or_admin on public.feedback
    for select to authenticated
    using (
        tenant_id = public.current_tenant_id()
        and (submitted_by = auth.uid() or public.is_tenant_admin())
    );

-- Column grants, as defence in depth for the Data API, which any signed-in
-- browser can reach with the anon key and its own token.
--
-- Insert: only what a person writes. Sentiment and approval are the server's
-- to set, so they fall to their defaults -- otherwise anyone could insert their
-- own feedback already marked approved. The API writes those columns through
-- the service session after classifying.
--
-- Update: only the review fields, and the policy above confines that to
-- admins. Even an admin cannot rewrite what someone actually said.
--
-- Test harnesses that grant blanket privileges after migrating have to restore
-- these by hand, as test_api_isolation.py does.
revoke insert, update on public.feedback from authenticated;
grant insert (tenant_id, analysis_id, perspective, item_index, action_rank,
              verdict, correction, submitted_by)
    on public.feedback to authenticated;
grant update (approval_status, reviewed_by, reviewed_at) on public.feedback to authenticated;

-- ---------------------------------------------------------------------------
-- 4. The AI-edited image of the user's display.
--
-- Generated after the text review is saved, so the reviews never wait for it.
-- 'none' covers every analysis made before this existed.
-- ---------------------------------------------------------------------------
alter table public.analyses
    add column if not exists generated_image_path text,
    add column if not exists image_status text not null default 'none'
        check (image_status in ('none', 'pending', 'complete', 'failed')),
    add column if not exists image_cost_usd numeric(10, 6);
