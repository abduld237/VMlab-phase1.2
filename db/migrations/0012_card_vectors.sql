-- ---------------------------------------------------------------------------
-- 0012: finder notes, more ways to find the same page.
--
-- Many pages of the client's standards share almost the same drawing and the
-- same words. For each page card this table holds what sets it apart together
-- with the facts in its picture ('notes'), and questions it answers
-- ('question'), each with its own OpenAI embedding. The API loads them into
-- memory beside kb_cards; a page is found by its best match.
--
-- Optional: without this table, or with it empty, the search works as before.
-- Filled by `scripts/build_multimodal_index.py publish`. Safe to run again.
-- ---------------------------------------------------------------------------
create table if not exists public.kb_card_vectors (
    -- A card that goes takes its notes with it, and with them its privacy.
    card_id   uuid not null references public.kb_cards (id) on delete cascade,
    kind      text not null check (kind in ('notes', 'question')),
    n         integer not null default 0,
    content   text not null,
    embedding vector(1024) not null,
    primary key (card_id, kind, n)
);

-- No policy on purpose, as for kb_cards: only the server, on its service role.
alter table public.kb_card_vectors enable row level security;
alter table public.kb_card_vectors force row level security;

do $$
declare
    reader text;
begin
    foreach reader in array array['anon', 'authenticated'] loop
        if exists (select from pg_roles where rolname = reader) then
            execute format('revoke all on public.kb_card_vectors from %I', reader);
        end if;
    end loop;
end
$$;
