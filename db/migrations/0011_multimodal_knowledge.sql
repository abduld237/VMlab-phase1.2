-- ---------------------------------------------------------------------------
-- 0011: the multimodal knowledge index, and no direct reading of the knowledge
-- base by signed-in users.
--
-- kb_cards holds one card per page of the illustrated documents (its words, a
-- written description of its pictures, its rule numbers, sector and the agents
-- it concerns) and one per passage of everything else, with OpenAI embeddings.
-- The API loads the whole table into memory and searches there, so it needs no
-- vector index. kb_documents and kb_chunks stay exactly as they are: they are
-- what a review falls back on when the new search fails, and what it uses when
-- KNOWLEDGE_MODE=text.
--
-- Filled by `scripts/build_multimodal_index.py publish`. Safe to run again.
-- ---------------------------------------------------------------------------
create table if not exists public.kb_cards (
    id                uuid primary key,
    document_id       text not null,
    title             text not null,
    heading           text not null default '',
    kind              text not null check (kind in ('page', 'passage')),
    page              integer,
    agents            text[] not null default '{}',
    sector            text not null default 'any',
    authority         text not null default 'canonical',
    rule_ids          text[] not null default '{}',
    cite_as           text[] not null default '{}',
    content           text not null,
    picture           text not null default '',
    situations        text[] not null default '{}',
    image_path        text,
    text_embedding    vector(1024) not null,
    picture_embedding vector(1024),
    -- null: shared by every tenant. Otherwise private to that one.
    tenant_id         uuid references public.tenants (id) on delete cascade,
    created_at        timestamptz not null default now()
);

create index if not exists kb_cards_document_idx on public.kb_cards (document_id, page);

-- No policy on purpose: only the server, on its service role, may read it.
alter table public.kb_cards enable row level security;
alter table public.kb_cards force row level security;

-- Until now any signed-in user could read every passage of the client's
-- confidential documents through the public API with their own login: 0004
-- allowed it for "universal" knowledge. Nothing in the app reads these tables
-- that way. The server does, on its service role, which this does not touch.
drop policy if exists kb_documents_read on public.kb_documents;
drop policy if exists kb_chunks_read on public.kb_chunks;

-- The privilege as well as the policy, so that a policy added later by mistake
-- still opens nothing. Supabase has an `anon` role; plain Postgres does not.
do $$
declare
    reader text;
begin
    foreach reader in array array['anon', 'authenticated'] loop
        if exists (select from pg_roles where rolname = reader) then
            execute format(
                'revoke all on public.kb_cards, public.kb_chunks, public.kb_documents from %I', reader
            );
        end if;
    end loop;
end
$$;

-- The pictures of the pages. Private, and with no policy on storage.objects for
-- this bucket, so signed-in users can neither list nor open them.
insert into storage.buckets (id, name, public)
values ('kb-pages', 'kb-pages', false)
on conflict (id) do update set public = false;
