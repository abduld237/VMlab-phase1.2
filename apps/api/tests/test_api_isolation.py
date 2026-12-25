"""The API surface, exercised over HTTP against a real database.

The isolation tests elsewhere prove the SQL policies and the session layer. This
file proves the thing a penetration tester would actually try: authenticate as a
real user of tenant B, then request tenant A's resources by id over HTTP and
confirm the API returns 404 rather than data -- and 404 rather than 403, because
403 would confirm the id exists.
"""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import time
import uuid

import pytest
from PIL import Image, ImageDraw

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

psycopg = pytest.importorskip("psycopg")
pytest.importorskip("psycopg_pool")
jwt = pytest.importorskip("jwt")
httpx = pytest.importorskip("httpx")

CONTAINER = "vmlab-pg-api"
PORT = 55435
ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))
SECRET = "test-jwt-secret-not-a-real-one"

ALICE = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
BOB = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"
NOBODY = "cccccccc-cccc-cccc-cccc-cccccccccccc"
ALPHA = "11111111-1111-1111-1111-111111111111"
BETA = "22222222-2222-2222-2222-222222222222"
ALPHA_ANALYSIS = "a0000000-0000-0000-0000-0000000000a1"


def _docker_available() -> bool:
    try:
        return subprocess.run(["docker", "info"], capture_output=True, timeout=20).returncode == 0
    except Exception:
        return False


pytestmark = pytest.mark.skipif(not _docker_available(), reason="docker unavailable")


def token_for(user_id: str) -> str:
    return jwt.encode(
        {"sub": user_id, "aud": "authenticated", "exp": int(time.time()) + 3600},
        SECRET,
        algorithm="HS256",
    )


def photo_bytes() -> bytes:
    image = Image.new("RGB", (1200, 900), (140, 140, 140))
    draw = ImageDraw.Draw(image)
    for i in range(0, 1200, 21):
        draw.line([(i, 0), (i, 900)], fill=(230, 40, 90), width=3)
    for i in range(0, 900, 17):
        draw.line([(0, i), (1200, i)], fill=(20, 200, 140), width=2)
    buffer = io.BytesIO()
    image.save(buffer, format="JPEG", quality=92)
    return buffer.getvalue()


@pytest.fixture(scope="module")
def api(tmp_path_factory):
    subprocess.run(["docker", "rm", "-f", CONTAINER], capture_output=True)
    subprocess.run(
        [
            "docker", "run", "-d", "--name", CONTAINER,
            "-e", "POSTGRES_PASSWORD=vmlab", "-e", "POSTGRES_DB=vmlab",
            "-p", f"{PORT}:5432", "pgvector/pgvector:pg16",
        ],
        capture_output=True,
        check=True,
    )
    url = f"postgresql://postgres:vmlab@localhost:{PORT}/vmlab"

    for _ in range(60):
        try:
            with psycopg.connect(url, connect_timeout=2) as conn:
                conn.execute("select 1")
            break
        except Exception:
            time.sleep(1)
    else:
        subprocess.run(["docker", "rm", "-f", CONTAINER], capture_output=True)
        pytest.skip("postgres did not start")

    with psycopg.connect(url, autocommit=True) as conn:
        conn.execute("create role authenticated nologin")
        # Globbed rather than listed. This was a hardcoded list of the first
        # four migrations, so every later one was silently absent from the test
        # schema -- a column added in 0007 existed in production and not here,
        # and the first thing that noticed was a query failing at runtime. The
        # sort is what makes the glob safe: migrations are ordered by filename.
        paths = ["db/test/00_supabase_stubs.sql"]
        paths += sorted(
            os.path.join("db/migrations", entry)
            for entry in os.listdir(os.path.join(ROOT, "db/migrations"))
            if entry.endswith(".sql")
        )
        for name in paths:
            with open(os.path.join(ROOT, name)) as handle:
                conn.execute(handle.read())

        conn.execute(
            "insert into public.tenants (id,slug,name) values (%s,'alpha','Alpha'),(%s,'beta','Beta')",
            (ALPHA, BETA),
        )
        conn.execute(
            "insert into auth.users (id,email) values (%s,'a@x.test'),(%s,'b@x.test'),(%s,'c@x.test')",
            (ALICE, BOB, NOBODY),
        )
        conn.execute(
            "insert into public.profiles (user_id,tenant_id,role) values (%s,%s,'admin'),(%s,%s,'user')",
            (ALICE, ALPHA, BOB, BETA),
        )
        conn.execute(
            "insert into public.brand_identity (tenant_id,brand_name) values (%s,'Alpha Secret Brand')",
            (ALPHA,),
        )
        upload_id = uuid.uuid4()
        conn.execute(
            """insert into public.uploads (id,tenant_id,uploaded_by,storage_path,mime_type,byte_size)
               values (%s,%s,%s,%s,'image/jpeg',10)""",
            (upload_id, ALPHA, ALICE, f"tenant/{ALPHA}/secret.jpg"),
        )
        conn.execute(
            """insert into public.analyses (id,tenant_id,upload_id,requested_by,status,overall_summary)
               values (%s,%s,%s,%s,'complete','Alpha confidential summary')""",
            (ALPHA_ANALYSIS, ALPHA, upload_id, ALICE),
        )
        conn.execute("grant usage on schema public to authenticated")
        conn.execute(
            "grant select,insert,update,delete on all tables in schema public to authenticated"
        )
        conn.execute("revoke update,delete on public.audit_log from authenticated")
        # The blanket grant above re-grants table-wide UPDATE on feedback, which
        # 0008 deliberately narrowed to the review columns. Restore production's
        # shape, as the audit_log line does, so that restriction is tested too.
        conn.execute("revoke insert, update on public.feedback from authenticated")
        conn.execute(
            "grant insert (tenant_id, analysis_id, perspective, item_index, action_rank, "
            "verdict, correction, submitted_by) on public.feedback to authenticated"
        )
        conn.execute(
            "grant update (approval_status, reviewed_by, reviewed_at) "
            "on public.feedback to authenticated"
        )
        conn.execute("grant usage,select on all sequences in schema public to authenticated")
        conn.execute(
            """insert into public.kb_documents (id, document_id, title, domain) values
               ('d0000000-0000-0000-0000-00000000000d', 'VMLAB-KB-12', 'A confidential standard', 'creative_vm')"""
        )
        conn.execute(
            """insert into public.kb_chunks (kb_document_id, domain, chunk_index, content) values
               ('d0000000-0000-0000-0000-00000000000d', 'creative_vm', 0, 'Confidential guidance')"""
        )
        conn.execute(
            """insert into public.kb_cards
                   (id, document_id, title, kind, page, agents, content, cite_as, image_path, text_embedding)
               values ('d0000000-0000-0000-0000-0000000000c1', 'VMLAB-VM-001', 'Product facing', 'page', 4,
                       '{creative_vm}', 'Boxes show their front', '{VM-001-04}', 'VM-001/p004.jpg',
                       (select array_agg(0.5)::vector(1024) from generate_series(1, 1024)))"""
        )
        conn.execute(
            """insert into public.kb_card_vectors (card_id, kind, content, embedding)
               values ('d0000000-0000-0000-0000-0000000000c1', 'question', 'Which way should a carton face?',
                       (select array_agg(0.25)::vector(1024) from generate_series(1, 1024)))"""
        )
        conn.execute(
            "insert into storage.objects (bucket_id, name) values ('kb-pages', 'VM-001/p004.jpg')"
        )
        conn.execute("grant usage on schema storage to authenticated")
        conn.execute("grant select on storage.objects to authenticated")

    os.environ.update(
        DATABASE_URL=url,
        SUPABASE_JWT_SECRET=SECRET,
        ENVIRONMENT="development",
        SUPABASE_URL="",
        SUPABASE_SERVICE_ROLE_KEY="",
    )
    os.chdir(tmp_path_factory.mktemp("storage"))

    from vmlab.config import get_settings
    from vmlab.tenancy import session as session_module

    get_settings.cache_clear()
    session_module._pool = None

    from vmlab.main import app

    yield app
    subprocess.run(["docker", "rm", "-f", CONTAINER], capture_output=True)


@pytest.fixture
async def client(api):
    """A client per test, with the connection pool torn down afterwards.

    pytest-asyncio gives each test its own event loop, and an AsyncConnectionPool
    is bound to the loop that opened it. Carrying one across tests deadlocks on
    the second acquire rather than failing, so the pool is closed between tests
    and rebuilt lazily on first use.
    """
    from vmlab.tenancy.session import close_pool

    transport = httpx.ASGITransport(app=api)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c
    await close_pool()


def auth(user_id: str) -> dict:
    return {"Authorization": f"Bearer {token_for(user_id)}"}


# -- authentication ---------------------------------------------------------


async def test_requests_without_a_token_are_rejected(client):
    assert (await client.get("/api/analyses")).status_code == 401


async def test_a_forged_token_is_rejected(client):
    forged = jwt.encode(
        {"sub": ALICE, "aud": "authenticated", "exp": int(time.time()) + 3600},
        "the-wrong-secret",
        algorithm="HS256",
    )
    response = await client.get("/api/analyses", headers={"Authorization": f"Bearer {forged}"})

    # Signature verification is the whole basis of tenant identity: a token
    # signed with any key would let a caller name any user.
    assert response.status_code == 401


async def test_an_expired_token_is_rejected(client):
    # Well past the 30s clock-skew tolerance in deps.JWT_LEEWAY_SECONDS.
    expired = jwt.encode(
        {"sub": ALICE, "aud": "authenticated", "exp": int(time.time()) - 120},
        SECRET,
        algorithm="HS256",
    )
    response = await client.get("/api/analyses", headers={"Authorization": f"Bearer {expired}"})
    assert response.status_code == 401


async def test_a_user_with_no_workspace_is_refused(client):
    response = await client.get("/api/analyses", headers=auth(NOBODY))
    assert response.status_code == 403


# -- cross-tenant access ----------------------------------------------------


async def test_another_tenants_analysis_returns_404_not_403(client):
    response = await client.get(f"/api/analyses/{ALPHA_ANALYSIS}", headers=auth(BOB))

    assert response.status_code == 404, "403 would confirm the id exists"
    assert "Alpha confidential" not in response.text


async def test_the_owner_can_read_their_own_analysis(client):
    response = await client.get(f"/api/analyses/{ALPHA_ANALYSIS}", headers=auth(ALICE))

    assert response.status_code == 200
    assert response.json()["overall_summary"] == "Alpha confidential summary"


async def test_listing_shows_only_the_callers_workspace(client):
    alpha = (await client.get("/api/analyses", headers=auth(ALICE))).json()
    beta = (await client.get("/api/analyses", headers=auth(BOB))).json()

    assert len(alpha) == 1
    assert beta == []


async def test_brand_profile_does_not_cross_tenants(client):
    alpha = (await client.get("/api/brand", headers=auth(ALICE))).json()
    beta = (await client.get("/api/brand", headers=auth(BOB))).json()

    assert alpha["brand_name"] == "Alpha Secret Brand"
    assert beta == {}


async def test_feedback_on_another_tenants_analysis_is_refused(client):
    response = await client.post(
        f"/api/analyses/{ALPHA_ANALYSIS}/feedback",
        json={"verdict": "useful"},
        headers=auth(BOB),
    )
    assert response.status_code == 404


# -- upload -----------------------------------------------------------------


async def test_upload_accepts_a_valid_photo(client):
    response = await client.post(
        "/api/uploads",
        files={"file": ("display.jpg", photo_bytes(), "image/jpeg")},
        data={"display_type": "end-cap"},
        headers=auth(BOB),
    )

    assert response.status_code == 201, response.text
    body = response.json()
    assert body["low_confidence"] is False
    assert max(body["width"], body["height"]) <= 1600


async def test_upload_rejects_a_non_image(client):
    response = await client.post(
        "/api/uploads",
        files={"file": ("notes.txt", b"definitely not an image", "text/plain")},
        headers=auth(BOB),
    )

    assert response.status_code == 422
    assert "readable image" in response.text


async def test_an_uploaded_image_lands_under_its_own_tenant_prefix(client, api):
    await client.post(
        "/api/uploads",
        files={"file": ("display.jpg", photo_bytes(), "image/jpeg")},
        headers=auth(BOB),
    )

    from vmlab.tenancy.session import service_session

    async with service_session() as connection:
        async with connection.cursor() as cursor:
            await cursor.execute(
                "select storage_path from public.uploads where tenant_id = %s", (BETA,)
            )
            paths = [row[0] for row in await cursor.fetchall()]

    assert paths
    assert all(path.startswith(f"tenant/{BETA}/") for path in paths)


# -- starting an analysis ---------------------------------------------------


async def test_starting_an_analysis_on_another_tenants_upload_is_refused(client):
    """The upload id is the only thing the caller supplies, so it is the attack.

    RLS makes Bob's upload invisible to Alice, so the lookup finds nothing and
    the handler returns 404 -- the analysis must never be created, and no work
    must be paid for on another tenant's image.
    """
    created = await client.post(
        "/api/uploads",
        files={"file": ("display.jpg", photo_bytes(), "image/jpeg")},
        headers=auth(BOB),
    )
    upload_id = created.json()["upload_id"]

    response = await client.post(
        "/api/analyses", json={"upload_id": upload_id}, headers=auth(ALICE)
    )

    assert response.status_code == 404, response.text

    from vmlab.tenancy.session import service_session

    async with service_session() as connection:
        async with connection.cursor() as cursor:
            await cursor.execute(
                "select count(*) from public.analyses where upload_id = %s", (upload_id,)
            )
            assert (await cursor.fetchone())[0] == 0, "no row may be created for a refused request"


async def test_starting_an_analysis_on_a_missing_upload_is_refused(client):
    response = await client.post(
        "/api/analyses", json={"upload_id": str(uuid.uuid4())}, headers=auth(BOB)
    )
    assert response.status_code == 404


async def test_starting_an_analysis_requires_authentication(client):
    response = await client.post("/api/analyses", json={"upload_id": str(uuid.uuid4())})
    assert response.status_code in (401, 403)


async def test_a_priority_mix_that_does_not_total_one_hundred_is_refused(client):
    """Rejected rather than rescaled.

    Normalising a bad mix would run the analysis against sliders the user never
    set, and they would have no way of knowing -- the report would simply be
    weighted wrongly.
    """
    created = await client.post(
        "/api/uploads",
        files={"file": ("display.jpg", photo_bytes(), "image/jpeg")},
        headers=auth(ALICE),
    )
    upload_id = created.json()["upload_id"]

    response = await client.post(
        "/api/analyses",
        json={
            "upload_id": upload_id,
            "priorities": {"creative_vm": 50, "retail_psychology": 30, "commercial": 30},
        },
        headers=auth(ALICE),
    )

    assert response.status_code == 422, response.text
    assert "100" in response.text


async def test_a_priority_mix_may_not_silence_a_perspective(client):
    created = await client.post(
        "/api/uploads",
        files={"file": ("display.jpg", photo_bytes(), "image/jpeg")},
        headers=auth(ALICE),
    )
    response = await client.post(
        "/api/analyses",
        json={
            "upload_id": created.json()["upload_id"],
            "priorities": {"creative_vm": 0, "retail_psychology": 50, "commercial": 50},
        },
        headers=auth(ALICE),
    )
    assert response.status_code == 422, response.text


async def test_the_mix_is_recorded_against_the_analysis(client):
    """An analysis that cannot be explained later is a report nobody can trust.

    Two runs over the same photograph differ when the mix differs, so the mix
    has to be stored beside the result rather than inferred from it.
    """
    created = await client.post(
        "/api/uploads",
        files={"file": ("display.jpg", photo_bytes(), "image/jpeg")},
        headers=auth(ALICE),
    )
    mix = {"creative_vm": 60, "retail_psychology": 25, "commercial": 15}

    response = await client.post(
        "/api/analyses",
        json={"upload_id": created.json()["upload_id"], "priorities": mix},
        headers=auth(ALICE),
    )
    assert response.status_code == 202, response.text

    from vmlab.tenancy.session import service_session

    async with service_session() as connection:
        async with connection.cursor() as cursor:
            await cursor.execute(
                "select priority_weights from public.analyses where id = %s",
                (response.json()["id"],),
            )
            assert (await cursor.fetchone())[0] == mix


async def test_an_omitted_mix_is_stored_as_balanced(client):
    created = await client.post(
        "/api/uploads",
        files={"file": ("display.jpg", photo_bytes(), "image/jpeg")},
        headers=auth(ALICE),
    )
    response = await client.post(
        "/api/analyses", json={"upload_id": created.json()["upload_id"]}, headers=auth(ALICE)
    )
    assert response.status_code == 202, response.text

    from vmlab.tenancy.session import service_session

    async with service_session() as connection:
        async with connection.cursor() as cursor:
            await cursor.execute(
                "select priority_weights from public.analyses where id = %s",
                (response.json()["id"],),
            )
            stored = (await cursor.fetchone())[0]

    assert sum(stored.values()) == 100
    assert stored == {"creative_vm": 34, "retail_psychology": 33, "commercial": 33}


# -- brand profile writes ---------------------------------------------------


async def test_brand_updates_do_not_cross_tenants(client):
    """Bob's save must never touch Alice's brand profile.

    The update is scoped by the session's tenant, and RLS forces it, so there is
    no request field that could redirect the write.
    """
    before = await client.get("/api/brand", headers=auth(ALICE))
    alice_name = before.json().get("brand_name")

    await client.put(
        "/api/brand",
        json={"brand_name": "Bob's Rebrand", "colours": [], "fonts": [], "categories": []},
        headers=auth(BOB),
    )

    after = await client.get("/api/brand", headers=auth(ALICE))
    assert after.json().get("brand_name") == alice_name, "another tenant's brand changed"


async def test_brand_update_requires_authentication(client):
    response = await client.put("/api/brand", json={"brand_name": "Anon"})
    assert response.status_code in (401, 403)


# -- self-serve sign-up -----------------------------------------------------


async def _sign_up(user_id: str, email: str, meta: str) -> None:
    """Insert an auth user the way Supabase's sign-up does, metadata included."""
    from vmlab.tenancy.session import service_session

    async with service_session() as connection:
        await connection.execute(
            "insert into auth.users (id, email, raw_user_meta_data) values (%s, %s, %s::jsonb)",
            (user_id, email, meta),
        )


async def _workspace_of(user_id: str):
    from vmlab.tenancy.session import service_session

    async with service_session() as connection:
        async with connection.cursor() as cursor:
            await cursor.execute(
                """
                select t.id, t.name, t.daily_analysis_limit, p.role, p.display_name,
                       (select brand_name from public.brand_identity b where b.tenant_id = t.id)
                from public.profiles p join public.tenants t on t.id = p.tenant_id
                where p.user_id = %s
                """,
                (user_id,),
            )
            return await cursor.fetchone()


async def test_a_self_signup_gets_its_own_workspace(client):
    """Signing up must land the person in a fresh workspace they administer.

    Before this, every new user hit "not assigned to a workspace" until someone
    ran SQL by hand -- and the first place they met it was Start analysis.
    """
    user = str(uuid.uuid4())
    await _sign_up(user, f"{user}@x.test",
                   '{"self_signup": true, "name": "Dana", "company": "Acme Home"}')

    row = await _workspace_of(user)
    assert row is not None, "no workspace was provisioned"
    tenant_id, name, limit, role, display_name, brand = row
    assert name == "Acme Home"
    assert role == "admin"
    assert display_name == "Dana"
    assert brand == "Acme Home", "the brand row is missing, so the Brand page would 403"
    assert limit == 5, "a new workspace must start capped"

    # And the API resolves them to it: their brand profile is their own.
    response = await client.get("/api/brand", headers=auth(user))
    assert response.status_code == 200
    assert response.json()["brand_name"] == "Acme Home"


async def test_a_signup_without_a_company_is_named_after_the_person(client):
    user = str(uuid.uuid4())
    await _sign_up(user, f"{user}@x.test", '{"self_signup": true, "name": "Priya"}')
    assert (await _workspace_of(user))[1] == "Priya's workspace"


async def test_users_created_any_other_way_get_no_workspace(client):
    """The trigger is opt-in, so a dashboard user or a future invitee is untouched.

    Without that, an invitation meant to join an existing workspace would also
    silently create a second one.
    """
    user = str(uuid.uuid4())
    await _sign_up(user, f"{user}@x.test", "{}")
    assert await _workspace_of(user) is None

    response = await client.get("/api/analyses", headers=auth(user))
    assert response.status_code == 403


async def test_signup_metadata_cannot_choose_a_tenant_or_a_role(client):
    """Metadata comes from the browser, so it must not be able to steer anything.

    Naming Alice's tenant and asking for a role is ignored: the person gets a new
    workspace of their own and nothing in Alpha changes.
    """
    user = str(uuid.uuid4())
    await _sign_up(
        user, f"{user}@x.test",
        f'{{"self_signup": true, "tenant_id": "{ALPHA}", "role": "user", "name": "Mallory"}}',
    )
    tenant_id, *_ , role, _name, _brand = await _workspace_of(user)
    assert str(tenant_id) != ALPHA
    assert role == "admin", "the role is always admin of their own new workspace"

    response = await client.get(f"/api/analyses/{ALPHA_ANALYSIS}", headers=auth(user))
    assert response.status_code == 404


async def test_a_name_full_of_symbols_still_produces_a_usable_slug(client):
    """A failure inside the trigger fails the whole sign-up, opaquely."""
    user = str(uuid.uuid4())
    await _sign_up(user, f"{user}@x.test", '{"self_signup": true, "company": "!!! ★★★ !!!"}')
    from vmlab.tenancy.session import service_session

    async with service_session() as connection:
        async with connection.cursor() as cursor:
            await cursor.execute(
                "select t.slug from public.profiles p join public.tenants t on t.id = p.tenant_id "
                "where p.user_id = %s",
                (user,),
            )
            slug = (await cursor.fetchone())[0]
    assert slug.startswith("workspace-")


async def test_a_workspace_is_stopped_at_its_daily_limit(client):
    """Open sign-up must not mean an open tab on the client's model account."""
    user = str(uuid.uuid4())
    await _sign_up(user, f"{user}@x.test", '{"self_signup": true, "name": "Capped"}')
    tenant_id = (await _workspace_of(user))[0]

    from vmlab.tenancy.session import service_session

    async with service_session() as connection:
        await connection.execute(
            "update public.tenants set daily_analysis_limit = 1 where id = %s", (tenant_id,)
        )

    async def start() -> int:
        upload = await client.post(
            "/api/uploads",
            files={"file": ("display.jpg", photo_bytes(), "image/jpeg")},
            headers=auth(user),
        )
        assert upload.status_code == 201, upload.text
        response = await client.post(
            "/api/analyses", json={"upload_id": upload.json()["upload_id"]}, headers=auth(user)
        )
        return response.status_code, response.text

    first = await start()
    assert first[0] == 202, first[1]
    second = await start()
    assert second[0] == 429, second[1]
    assert "midnight UTC" in second[1]


async def test_an_unlimited_workspace_is_never_capped(client):
    """The pilot workspaces carry a null limit; Alpha stands in for them here."""
    from vmlab.tenancy.session import service_session

    async with service_session() as connection:
        await connection.execute(
            "update public.tenants set daily_analysis_limit = null where id = %s", (ALPHA,)
        )
    upload = await client.post(
        "/api/uploads",
        files={"file": ("display.jpg", photo_bytes(), "image/jpeg")},
        headers=auth(ALICE),
    )
    response = await client.post(
        "/api/analyses", json={"upload_id": upload.json()["upload_id"]}, headers=auth(ALICE)
    )
    assert response.status_code == 202, response.text


async def test_me_reports_the_callers_own_workspace(client):
    user = str(uuid.uuid4())
    await _sign_up(user, f"{user}@x.test", '{"self_signup": true, "name": "Ola", "company": "Ola Living"}')
    response = await client.get("/api/me", headers=auth(user))
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["workspace"] == "Ola Living"
    assert body["role"] == "admin"
    assert body["daily_analysis_limit"] == 5
    assert body["used_today"] == 0

    bob = (await client.get("/api/me", headers=auth(BOB))).json()
    assert bob["role"] == "user" and bob["workspace"] != "Ola Living"


# -- feedback: written comments ---------------------------------------------


async def test_a_comment_on_an_agent_needs_no_verdict(client):
    """Each agent's review has its own comment box; a rating is optional."""
    response = await client.post(
        f"/api/analyses/{ALPHA_ANALYSIS}/feedback",
        json={"perspective": "commercial", "correction": "The pricing advice was spot on."},
        headers=auth(ALICE),
    )
    assert response.status_code == 201, response.text


async def test_feedback_must_say_something(client):
    for body in ({"perspective": "commercial"}, {"perspective": "commercial", "correction": "   "}):
        response = await client.post(
            f"/api/analyses/{ALPHA_ANALYSIS}/feedback", json=body, headers=auth(ALICE)
        )
        assert response.status_code == 422, body


async def test_a_comment_is_capped_in_length(client):
    response = await client.post(
        f"/api/analyses/{ALPHA_ANALYSIS}/feedback",
        json={"perspective": "commercial", "correction": "x" * 2001},
        headers=auth(ALICE),
    )
    assert response.status_code == 422


# -- feedback: sentiment and admin review -----------------------------------

CAROL = "dddddddd-dddd-dddd-dddd-dddddddddddd"  # a non-admin member of Alpha


def _classifier(kind=None, confidence=0.9):
    """A stand-in for the model: fixed sentiment for comments, real mapping for ratings."""
    from vmlab.feedback import sentiment

    async def classify(verdict, text):
        if not text:
            return sentiment.Classification(result=sentiment.from_verdict(verdict)) if verdict else None
        if kind is None:
            return None
        return sentiment.Classification(
            result=sentiment.SentimentResult(sentiment=kind, confidence=confidence, reason="stub")
        )

    return classify


@pytest.fixture
def classifier(api):
    """Swap the classifier for the length of one test, then restore it."""
    from vmlab.api.routes.analyses import feedback_classifier

    def use(fn):
        api.dependency_overrides[feedback_classifier] = lambda: fn

    yield use
    api.dependency_overrides.pop(feedback_classifier, None)


async def _carol_exists():
    from vmlab.tenancy.session import service_session

    async with service_session() as connection:
        await connection.execute(
            "insert into auth.users (id, email) values (%s, 'carol@x.test') on conflict do nothing",
            (CAROL,),
        )
        await connection.execute(
            "insert into public.profiles (user_id, tenant_id, role, display_name) "
            "values (%s, %s, 'user', 'Carol') on conflict do nothing",
            (CAROL, ALPHA),
        )


async def _feedback_row(feedback_id):
    from vmlab.tenancy.session import service_session

    async with service_session() as connection:
        async with connection.cursor() as cursor:
            await cursor.execute(
                "select sentiment, approval_status, sentiment_confidence, reviewed_by "
                "from public.feedback where id = %s",
                (feedback_id,),
            )
            return await cursor.fetchone()


async def _post(client, user, body):
    response = await client.post(
        f"/api/analyses/{ALPHA_ANALYSIS}/feedback", json=body, headers=auth(user)
    )
    assert response.status_code == 201, response.text
    return response.json()["feedback_id"]


async def test_positive_feedback_is_approved_automatically(client, classifier):
    classifier(_classifier("positive", 0.92))
    fid = await _post(client, ALICE, {"perspective": "commercial", "correction": "Spot on."})
    sentiment, status_, confidence, _ = await _feedback_row(fid)
    assert (sentiment, status_) == ("positive", "approved")
    assert float(confidence) == 0.92


async def test_negative_feedback_is_kept_for_review_not_discarded(client, classifier):
    classifier(_classifier("negative", 0.95))
    fid = await _post(client, ALICE, {"perspective": "commercial", "correction": "Generic advice."})
    assert await _feedback_row(fid) is not None, "negative feedback must never be thrown away"
    assert (await _feedback_row(fid))[:2] == ("negative", "pending")


async def test_a_hesitant_positive_still_goes_to_review(client, classifier):
    classifier(_classifier("positive", 0.55))
    fid = await _post(client, ALICE, {"perspective": "creative_vm", "correction": "Maybe ok?"})
    assert (await _feedback_row(fid))[1] == "pending"


async def test_when_classification_fails_the_feedback_is_saved_and_pending(client, classifier):
    classifier(_classifier(None))
    fid = await _post(client, ALICE, {"perspective": "commercial", "correction": "Hmm."})
    sentiment, status_, *_ = await _feedback_row(fid)
    assert sentiment is None and status_ == "pending"


async def test_a_useful_rating_alone_is_approved(client, classifier):
    classifier(_classifier(None))  # proves no model call is needed for a bare rating
    fid = await _post(client, ALICE, {"verdict": "useful", "perspective": "commercial", "item_index": 0})
    assert (await _feedback_row(fid))[:2] == ("positive", "approved")


async def test_the_response_does_not_reveal_approval(client, classifier):
    classifier(_classifier("negative"))
    response = await client.post(
        f"/api/analyses/{ALPHA_ANALYSIS}/feedback",
        json={"perspective": "commercial", "correction": "Not useful."},
        headers=auth(ALICE),
    )
    assert set(response.json()) == {"feedback_id"}


async def test_an_admin_can_approve_and_reject(client, classifier):
    classifier(_classifier("negative"))
    fid = await _post(client, ALICE, {"perspective": "commercial", "correction": "Wrong."})
    for decision in ("approved", "rejected"):
        response = await client.post(
            f"/api/feedback/{fid}/review", json={"decision": decision}, headers=auth(ALICE)
        )
        assert response.status_code == 200, response.text
        row = await _feedback_row(fid)
        assert row[1] == decision and str(row[3]) == ALICE


async def test_a_member_cannot_approve_feedback(client, classifier):
    """The whole point of the gate: nobody approves their own criticism."""
    await _carol_exists()
    classifier(_classifier("negative"))
    fid = await _post(client, CAROL, {"perspective": "commercial", "correction": "Bad."})
    response = await client.post(
        f"/api/feedback/{fid}/review", json={"decision": "approved"}, headers=auth(CAROL)
    )
    assert response.status_code == 403
    assert (await _feedback_row(fid))[1] == "pending"


async def test_an_admin_cannot_review_another_workspaces_feedback(client, classifier):
    classifier(_classifier("negative"))
    fid = await _post(client, ALICE, {"perspective": "commercial", "correction": "Alpha only."})
    other_admin = str(uuid.uuid4())
    await _sign_up(other_admin, f"{other_admin}@x.test", '{"self_signup": true, "name": "Eve"}')
    response = await client.post(
        f"/api/feedback/{fid}/review", json={"decision": "approved"}, headers=auth(other_admin)
    )
    assert response.status_code == 404, "another workspace's feedback must not even be confirmed"
    assert (await _feedback_row(fid))[1] == "pending"


async def test_members_see_their_own_feedback_and_admins_see_all(client, classifier):
    await _carol_exists()
    classifier(_classifier("negative"))
    mine = await _post(client, CAROL, {"perspective": "commercial", "correction": "Carol's note."})
    alices = await _post(client, ALICE, {"perspective": "commercial", "correction": "Alice's note."})

    carol_sees = {r["id"] for r in (await client.get("/api/feedback", headers=auth(CAROL))).json()}
    alice_sees = {r["id"] for r in (await client.get("/api/feedback", headers=auth(ALICE))).json()}
    bob_sees = {r["id"] for r in (await client.get("/api/feedback", headers=auth(BOB))).json()}

    assert mine in carol_sees and alices not in carol_sees
    assert {mine, alices} <= alice_sees
    assert not ({mine, alices} & bob_sees), "another workspace sees nothing"


async def test_the_data_api_cannot_mark_feedback_approved(client):
    """A browser can reach Postgres directly with the anon key and its own token.

    So the column grants are tested as Postgres sees them, not via our API:
    inserting a pre-approved row, or approving an existing one as a member, is
    refused by the database itself.
    """
    await _carol_exists()
    url = os.environ["DATABASE_URL"]
    with psycopg.connect(url, autocommit=True) as conn:
        conn.execute("set role authenticated")
        conn.execute("select set_config('request.jwt.claim.sub', %s, false)", (CAROL,))
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute(
                "insert into public.feedback (tenant_id, analysis_id, verdict, submitted_by, approval_status) "
                "values (%s, %s, 'useful', %s, 'approved')",
                (ALPHA, ALPHA_ANALYSIS, CAROL),
            )
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute(
                "update public.feedback set correction = 'rewritten' where submitted_by = %s", (CAROL,)
            )
        # The review fields are grantable, but the policy keeps a member's update at zero rows.
        cursor = conn.execute(
            "update public.feedback set approval_status = 'approved' where submitted_by = %s", (CAROL,)
        )
        assert cursor.rowcount == 0


# -- the AI-edited image ----------------------------------------------------


class _ImageClient:
    """Stands in for OpenRouterClient inside _generate_display_image."""

    fail = False
    prompt = ""

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return None

    async def generate_image(self, *, model, prompt, image_bytes, mime_type):
        from vmlab.models.openrouter import Completion, OpenRouterError

        if _ImageClient.fail:
            raise OpenRouterError("the model answered without an image")
        _ImageClient.prompt = prompt
        buffer = io.BytesIO()
        Image.new("RGB", (80, 60), (10, 120, 200)).save(buffer, format="PNG")
        return buffer.getvalue(), "image/png", Completion(text="", model="stub-image", cost_usd=0.039)


class _MarksClient(_ImageClient):
    """The same for IMAGE_MODE=marks, where nothing but a look at the photo is allowed."""

    async def generate_image(self, **kwargs):
        raise AssertionError("the photo has to stay as it is")

    async def complete(self, **kwargs):
        from vmlab.models.openrouter import Completion, OpenRouterError

        if _ImageClient.fail:
            raise OpenRouterError("the model did not answer")
        return Completion(text=json.dumps({"points": [
            {"point": 1, "kind": "add", "caption": "Add a price sign", "marks": [
                {"what": "free spot on the shelf", "at": [100, 100, 200, 160], "whole": True, "to": []}]},
            {"point": 2, "kind": "turn", "caption": "Turn the vase to the front", "marks": [
                {"what": "vase", "at": [300, 100, 400, 300], "whole": True, "to": []}]},
        ]}), model="stub", cost_usd=0.014)


def _review():
    """A finished review with one top action and one more finding."""
    from vmlab.graph.schemas import AnalysisResult

    return AnalysisResult.model_validate({
        "evidence": {"display_type": "table"},
        "findings": [{"perspective": "creative_vm", "items": [{
            "observation": "The vase shows its back.", "recommendation": "Turn the vase to the front.",
            "reason": "Its pattern sells it.", "confidence": 0.8, "severity": "high",
            "supporting_rule_ids": ["VM-004.26"],
        }]}],
        "synthesis": {"overall_summary": "Good, but silent.", "actions": [{
            "rank": 1, "action": "Add signage", "rationale": "No price can be read.",
            "effort": "quick_win", "confidence": 0.9, "customer_impact": 4, "commercial_impact": 4,
            "urgency": 4, "effort_score": 1, "priority_score": 80,
        }]},
    })


async def _analysis_with_pending_image() -> str:
    from vmlab.tenancy.session import service_session

    analysis_id = str(uuid.uuid4())
    async with service_session() as connection:
        upload = await connection.execute(
            """insert into public.uploads (tenant_id, uploaded_by, storage_path, mime_type, byte_size)
               values (%s, %s, %s, 'image/jpeg', 10) returning id""",
            (ALPHA, ALICE, f"tenant/{ALPHA}/{uuid.uuid4()}.jpg"),
        )
        upload_id = (await upload.fetchone())[0]
        await connection.execute(
            """insert into public.analyses (id, tenant_id, upload_id, requested_by, status, image_status)
               values (%s, %s, %s, %s, 'complete', 'pending')""",
            (analysis_id, ALPHA, upload_id, ALICE),
        )
    return analysis_id


def test_the_picture_of_a_new_review_is_the_marked_photo():
    """The edited picture changed the goods, so it is no longer what a review gets by itself."""
    from vmlab.config import Settings

    assert Settings.model_fields["image_mode"].default == "marks"


async def test_a_generated_image_is_stored_and_served_signed(client, monkeypatch):
    from vmlab.api.routes.analyses import _generate_display_image
    from vmlab.config import get_settings
    from vmlab.graph.nodes import visualise

    monkeypatch.setattr(get_settings(), "image_mode", "reset")
    _ImageClient.fail = False
    analysis_id = await _analysis_with_pending_image()
    await _generate_display_image(
        analysis_id=analysis_id, tenant_id=ALPHA, photo=photo_bytes(),
        mime_type="image/jpeg", result=_review(), client_factory=_ImageClient,
    )

    body = (await client.get(f"/api/analyses/{analysis_id}", headers=auth(ALICE))).json()
    assert body["image_status"] == "complete"
    assert body["generated_image_url"] and body["photo_url"]
    assert f"tenant/{ALPHA}/" in body["generated_image_url"], "stored under the tenant's own path"
    assert float(body["image_cost_usd"]) == pytest.approx(0.039)
    assert body["image_changes"] is None
    assert _ImageClient.prompt == visualise.build_prompt(
        ["Add signage"], display_type=None, hero_product=None, vm_fixes=["Turn the vase to the front."]
    )
    assert "storage_path" not in body and "generated_image_path" not in body, "raw paths stay server-side"


async def test_a_failed_image_never_breaks_the_review(client, monkeypatch):
    """The review is already saved; losing the picture must cost only the picture."""
    from vmlab.api.routes.analyses import _generate_display_image
    from vmlab.config import get_settings

    monkeypatch.setattr(get_settings(), "image_mode", "reset")
    _ImageClient.fail = True
    analysis_id = await _analysis_with_pending_image()
    await _generate_display_image(  # must not raise
        analysis_id=analysis_id, tenant_id=ALPHA, photo=photo_bytes(),
        mime_type="image/jpeg", result=_review(), client_factory=_ImageClient,
    )
    _ImageClient.fail = False

    body = (await client.get(f"/api/analyses/{analysis_id}", headers=auth(ALICE))).json()
    assert body["status"] == "complete"
    assert body["image_status"] == "failed"
    assert body["generated_image_url"] is None


async def test_the_marks_are_saved_and_the_photo_stays_the_only_picture(client, monkeypatch):
    from vmlab.api.routes.analyses import _generate_display_image
    from vmlab.config import get_settings

    monkeypatch.setattr(get_settings(), "image_mode", "marks")
    analysis_id = await _analysis_with_pending_image()
    await _generate_display_image(
        analysis_id=analysis_id, tenant_id=ALPHA, photo=photo_bytes(),
        mime_type="image/jpeg", result=_review(), client_factory=_MarksClient,
    )
    body = (await client.get(f"/api/analyses/{analysis_id}", headers=auth(ALICE))).json()
    assert body["image_status"] == "complete" and body["photo_url"]
    assert body["generated_image_url"] is None, "there is no second picture"
    assert float(body["image_cost_usd"]) == pytest.approx(0.014)
    first, second = body["image_changes"]["points"]
    assert (first["n"], first["action"], first["advice"]) == (1, 1, "Add signage")
    assert (second["n"], second["action"], second["perspective"]) == (2, 0, "creative_vm")
    assert second["sources"] == ["VM-004.26"] and len(second["marks"][0]["at"]) == 4


async def test_marks_that_fail_never_break_the_review(client, monkeypatch):
    from vmlab.api.routes.analyses import _generate_display_image
    from vmlab.config import get_settings

    monkeypatch.setattr(get_settings(), "image_mode", "marks")
    monkeypatch.setattr(_ImageClient, "fail", True)
    analysis_id = await _analysis_with_pending_image()
    await _generate_display_image(  # must not raise
        analysis_id=analysis_id, tenant_id=ALPHA, photo=photo_bytes(),
        mime_type="image/jpeg", result=_review(), client_factory=_MarksClient,
    )
    body = (await client.get(f"/api/analyses/{analysis_id}", headers=auth(ALICE))).json()
    assert (body["status"], body["image_status"], body["image_changes"]) == ("complete", "failed", None)


async def test_without_the_new_column_only_the_marks_are_missing(client, monkeypatch):
    """A push deploys at once, a migration is applied by hand. Between the two, every page
    still opens, the edited picture still works, and a marked photo fails quietly."""
    from vmlab.api.routes.analyses import _generate_display_image
    from vmlab.config import get_settings
    from vmlab.tenancy.session import service_session

    async with service_session() as connection:
        await connection.execute("alter table public.analyses drop column image_changes")
    try:
        for mode, factory, status_ in (
            ("reset", _ImageClient, "complete"), ("marks", _MarksClient, "failed"),
        ):
            monkeypatch.setattr(get_settings(), "image_mode", mode)
            analysis_id = await _analysis_with_pending_image()
            await _generate_display_image(
                analysis_id=analysis_id, tenant_id=ALPHA, photo=photo_bytes(),
                mime_type="image/jpeg", result=_review(), client_factory=factory,
            )
            answer = await client.get(f"/api/analyses/{analysis_id}", headers=auth(ALICE))
            assert answer.status_code == 200
            assert (answer.json()["image_status"], answer.json()["image_changes"]) == (status_, None)
    finally:
        async with service_session() as connection:
            with open(os.path.join(ROOT, "db/migrations/0013_image_changes.sql")) as handle:
                await connection.execute(handle.read())


async def test_an_image_left_pending_by_a_restart_is_marked_failed(client):
    """Otherwise the page would wait forever for a picture nobody is making."""
    from vmlab.tenancy.session import service_session

    analysis_id = await _analysis_with_pending_image()
    async with service_session() as connection:
        await connection.execute(
            "update public.analyses set created_at = now() - interval '1 hour' where id = %s",
            (analysis_id,),
        )
    body = (await client.get(f"/api/analyses/{analysis_id}", headers=auth(ALICE))).json()
    assert body["image_status"] == "failed"


class _InventoryClient:
    """Stands in for OpenRouterClient inside _generate_inventory."""

    fail = False

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return None

    async def complete(self, **kwargs):
        from vmlab.models.openrouter import Completion, OpenRouterError

        if _InventoryClient.fail:
            raise OpenRouterError("stub inventory failure")
        return Completion(
            text=json.dumps({"objects": [
                {"id": 1, "box_2d": [100, 100, 400, 400], "label": "vase", "object_class": "product",
                 "role": "merchandise", "status": "green", "uncertainty": ""},
                {"id": 2, "box_2d": [500, 500, 900, 900], "label": "cup", "object_class": "other",
                 "role": "unclear", "status": "amber", "uncertainty": "prop or customer's cup"},
            ]}),
            model="stub", cost_usd=0.02,
        )


async def _analysis_with_pending_inventory() -> str:
    from vmlab.tenancy.session import service_session

    analysis_id = await _analysis_with_pending_image()
    async with service_session() as connection:
        await connection.execute(
            "update public.analyses set inventory_status = 'pending' where id = %s", (analysis_id,)
        )
    return analysis_id


async def test_a_traffic_light_inventory_is_stored_and_returned(client):
    from vmlab.api.routes.analyses import _generate_inventory

    _InventoryClient.fail = False
    analysis_id = await _analysis_with_pending_inventory()
    await _generate_inventory(
        analysis_id=analysis_id, photo=photo_bytes(), client_factory=_InventoryClient
    )

    body = (await client.get(f"/api/analyses/{analysis_id}", headers=auth(ALICE))).json()
    assert body["inventory_status"] == "complete"
    assert [o["status"] for o in body["inventory"]["objects"]] == ["green", "amber"]
    assert body["inventory"]["summary"]["percent"] == {"green": 50.0, "amber": 50.0, "red": 0.0}
    assert float(body["inventory_cost_usd"]) == pytest.approx(0.02)


async def test_a_failed_inventory_never_breaks_the_review(client):
    from vmlab.api.routes.analyses import _generate_inventory

    _InventoryClient.fail = True
    analysis_id = await _analysis_with_pending_inventory()
    await _generate_inventory(  # must not raise
        analysis_id=analysis_id, photo=photo_bytes(), client_factory=_InventoryClient
    )
    _InventoryClient.fail = False

    body = (await client.get(f"/api/analyses/{analysis_id}", headers=auth(ALICE))).json()
    assert body["status"] == "complete"
    assert body["inventory_status"] == "failed"
    assert body["inventory"] is None


async def test_an_inventory_left_pending_by_a_restart_is_marked_failed(client):
    from vmlab.tenancy.session import service_session

    analysis_id = await _analysis_with_pending_inventory()
    async with service_session() as connection:
        await connection.execute(
            "update public.analyses set created_at = now() - interval '1 hour' where id = %s",
            (analysis_id,),
        )
    body = (await client.get(f"/api/analyses/{analysis_id}", headers=auth(ALICE))).json()
    assert body["inventory_status"] == "failed"


async def test_another_tenant_cannot_reach_the_image(client):
    analysis_id = await _analysis_with_pending_image()
    response = await client.get(f"/api/analyses/{analysis_id}", headers=auth(BOB))
    assert response.status_code == 404


# -- approved feedback: revisions and guidance --------------------------------


@pytest.fixture(autouse=True)
def revisions(api):
    """Record revision requests instead of starting real ones.

    Autouse, so no test in this module can start a detached revision that
    outlives it and calls a model. Tests that care read the recorded calls.
    """
    from vmlab.api.routes.analyses import section_reviser

    calls: list[tuple[str, str, str]] = []

    async def record(analysis_id, tenant_id, perspective):
        calls.append((analysis_id, tenant_id, perspective))

    api.dependency_overrides[section_reviser] = lambda: record
    yield calls
    api.dependency_overrides.pop(section_reviser, None)


ITEM = {
    "observation": "o", "recommendation": "Original point", "reason": "r",
    "confidence": 0.7, "severity": "medium", "supporting_rule_ids": [],
}


async def _section(perspective="commercial", items=None, revised=None, status_="none",
                   requested_ago_seconds=0):
    import json as _json

    from vmlab.tenancy.session import service_session

    async with service_session() as connection:
        await connection.execute(
            "delete from public.analysis_sections where analysis_id = %s and perspective = %s",
            (ALPHA_ANALYSIS, perspective),
        )
        await connection.execute(
            """insert into public.analysis_sections
                   (tenant_id, analysis_id, perspective, items, revised_items,
                    revision_status, revision_requested_at)
               values (%s, %s, %s, %s, %s, %s, now() - make_interval(secs => %s))""",
            (ALPHA, ALPHA_ANALYSIS, perspective, _json.dumps(items or [ITEM]),
             _json.dumps(revised) if revised is not None else None, status_,
             requested_ago_seconds),
        )


async def test_an_approved_comment_on_an_agent_starts_its_revision(client, classifier, revisions):
    await _section()
    classifier(_classifier("positive", 0.95))
    await _post(client, ALICE, {"perspective": "commercial", "correction": "Great, more on pricing please."})
    assert revisions == [(ALPHA_ANALYSIS, ALPHA, "commercial")]


async def test_feedback_waiting_for_review_changes_nothing_until_approved(client, classifier, revisions):
    await _section()
    classifier(_classifier("negative", 0.95))
    fid = await _post(client, ALICE, {"perspective": "commercial", "correction": "Missed the glare."})
    assert revisions == [], "pending feedback must not reach the AI"

    response = await client.post(f"/api/feedback/{fid}/review", json={"decision": "approved"},
                                 headers=auth(ALICE))
    assert response.status_code == 200
    assert revisions == [(ALPHA_ANALYSIS, ALPHA, "commercial")]


async def test_rejected_feedback_never_starts_a_revision(client, classifier, revisions):
    await _section()
    classifier(_classifier("negative", 0.95))
    fid = await _post(client, ALICE, {"perspective": "commercial", "correction": "Rubbish."})
    await client.post(f"/api/feedback/{fid}/review", json={"decision": "rejected"}, headers=auth(ALICE))
    assert revisions == []


@pytest.mark.parametrize(
    "body",
    [
        {"verdict": "useful", "perspective": "commercial", "item_index": 0},  # nothing to change
        {"verdict": "useful", "action_rank": 1, "correction": "Good call."},  # not about one agent
        {"correction": "Nice overall."},  # the analysis as a whole
    ],
)
async def test_approved_feedback_that_gives_an_agent_nothing_to_act_on(client, classifier, revisions, body):
    await _section()
    classifier(_classifier("positive", 0.95))
    await _post(client, ALICE, body)
    assert revisions == []


async def test_feedback_records_the_point_as_the_person_saw_it(client, classifier):
    """After a revision, item 0 is the revised point, not the original one."""
    await _section(revised=[{**ITEM, "recommendation": "Revised point"}], status_="complete")
    classifier(_classifier("negative", 0.9))
    fid = await _post(client, ALICE, {"verdict": "not_useful", "perspective": "commercial", "item_index": 0})

    from vmlab.tenancy.session import service_session

    async with service_session() as connection:
        cursor = await connection.execute("select item_snapshot from public.feedback where id = %s", (fid,))
        assert (await cursor.fetchone())[0] == "Revised point"
    queue = (await client.get("/api/feedback?status=pending", headers=auth(ALICE))).json()
    assert next(r for r in queue if r["id"] == fid)["item_text"] == "Revised point"


async def test_the_page_receives_the_revision_beside_the_original(client):
    await _section(revised=[{**ITEM, "recommendation": "Revised point"}], status_="complete")
    body = (await client.get(f"/api/analyses/{ALPHA_ANALYSIS}", headers=auth(ALICE))).json()
    section = next(s for s in body["sections"] if s["perspective"] == "commercial")
    assert section["items"][0]["recommendation"] == "Original point"
    assert section["revised_items"][0]["recommendation"] == "Revised point"
    assert section["revision_status"] == "complete"


async def test_a_revision_cut_off_by_a_restart_falls_back_to_the_original(client):
    await _section(status_="pending", requested_ago_seconds=3600)
    body = (await client.get(f"/api/analyses/{ALPHA_ANALYSIS}", headers=auth(ALICE))).json()
    section = next(s for s in body["sections"] if s["perspective"] == "commercial")
    assert section["revision_status"] == "failed"
    assert section["revised_items"] is None


async def test_marking_a_revision_pending_needs_a_real_section(client):
    from vmlab.feedback import revise

    await _section()
    assert await revise.mark_pending(ALPHA_ANALYSIS, ALPHA, "commercial") is True
    assert await revise.mark_pending(ALPHA_ANALYSIS, BETA, "commercial") is False, \
        "another tenant's section must not be touchable"


async def _raw_feedback(tenant, analysis, perspective, correction, approval):
    from vmlab.tenancy.session import service_session

    async with service_session() as connection:
        await connection.execute(
            """insert into public.feedback
                   (tenant_id, analysis_id, perspective, correction, submitted_by, approval_status)
               values (%s, %s, %s, %s, %s, %s)""",
            (tenant, analysis, perspective, correction, ALICE, approval),
        )


async def test_guidance_holds_only_this_workspaces_approved_feedback(client):
    from vmlab.feedback import revise
    from vmlab.tenancy.session import service_session

    tag = uuid.uuid4().hex[:8]
    await _raw_feedback(ALPHA, ALPHA_ANALYSIS, "commercial", f"approved {tag}", "approved")
    await _raw_feedback(ALPHA, ALPHA_ANALYSIS, "commercial", f"pending {tag}", "pending")
    await _raw_feedback(ALPHA, ALPHA_ANALYSIS, "commercial", f"rejected {tag}", "rejected")
    await _raw_feedback(ALPHA, ALPHA_ANALYSIS, None, f"general {tag}", "approved")

    # Another workspace's approved feedback, on an analysis of its own.
    upload_id, beta_analysis = uuid.uuid4(), uuid.uuid4()
    async with service_session() as connection:
        await connection.execute(
            """insert into public.uploads (id,tenant_id,uploaded_by,storage_path,mime_type,byte_size)
               values (%s,%s,%s,%s,'image/jpeg',10)""",
            (upload_id, BETA, BOB, f"tenant/{BETA}/{upload_id}.jpg"),
        )
        await connection.execute(
            """insert into public.analyses (id,tenant_id,upload_id,requested_by,status)
               values (%s,%s,%s,%s,'complete')""",
            (beta_analysis, BETA, upload_id, BOB),
        )
    await _raw_feedback(BETA, beta_analysis, "commercial", f"beta {tag}", "approved")

    guidance = await revise.load_guidance(ALPHA)
    commercial = " ".join(guidance.get("commercial", []))
    assert f"approved {tag}" in commercial
    assert f"general {tag}" in commercial, "feedback on the whole analysis reaches every agent"
    for absent in (f"pending {tag}", f"rejected {tag}", f"beta {tag}"):
        assert absent not in " ".join(line for lines in guidance.values() for line in lines)
    assert f"general {tag}" in " ".join(guidance.get("creative_vm", []))


class _ReviseStub:
    """The model for a revision: revised items, then a duplicate judge's verdict."""

    def __init__(self, items, judge_groups=()):
        self.items = items
        self.judge_groups = list(judge_groups)
        self.prompts: list[str] = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def complete(self, *, messages, **kwargs):
        import json as _json

        from vmlab.models.openrouter import Completion

        if kwargs.get("schema_name") == "duplicates":
            groups = [{"reason": "same", "items": g} for g in self.judge_groups]
            return Completion(text=_json.dumps({"groups": groups}), model="judge", cost_usd=0.001)
        self.prompts.append(messages[-1]["content"])
        return Completion(text=_json.dumps({"items": self.items}), model="reviser", cost_usd=0.002)


async def _ready_for_revision():
    import json as _json

    from tests.test_pipeline import EVIDENCE
    from vmlab.tenancy.session import service_session

    async with service_session() as connection:
        await connection.execute(
            "update public.analyses set visual_evidence = %s where id = %s",
            (_json.dumps(EVIDENCE), ALPHA_ANALYSIS),
        )
        await connection.execute("delete from public.feedback where analysis_id = %s", (ALPHA_ANALYSIS,))
    await _section("commercial", items=[ITEM, {**ITEM, "recommendation": "Second point"},
                                        {**ITEM, "recommendation": "Third point"}])
    await _section("creative_vm", items=[{**ITEM, "recommendation": "Creative point"}])
    await _raw_feedback(ALPHA, ALPHA_ANALYSIS, "commercial", "You missed the glare on the window.", "approved")


async def _commercial_section():
    from psycopg.rows import dict_row

    from vmlab.tenancy.session import service_session

    async with service_session() as connection:
        async with connection.cursor(row_factory=dict_row) as cursor:
            await cursor.execute(
                "select items, revised_items, revision_status, revision_feedback_ids, revision_cost_usd "
                "from public.analysis_sections where analysis_id = %s and perspective = 'commercial'",
                (ALPHA_ANALYSIS,),
            )
            return await cursor.fetchone()


async def test_a_revision_keeps_the_original_and_stores_the_revised_review(client):
    from vmlab.feedback import revise

    await _ready_for_revision()
    revised = [{**ITEM, "recommendation": f"Revised {n}"} for n in range(3)]
    stub = _ReviseStub(revised)

    await revise.revise(analysis_id=ALPHA_ANALYSIS, tenant_id=ALPHA, perspective="commercial",
                        client_factory=lambda: stub)

    row = await _commercial_section()
    assert row["revision_status"] == "complete"
    assert [i["recommendation"] for i in row["items"]][0] == "Original point", "never overwritten"
    assert [i["recommendation"] for i in row["revised_items"]] == ["Revised 0", "Revised 1", "Revised 2"]
    assert len(row["revision_feedback_ids"]) == 1
    assert float(row["revision_cost_usd"]) == pytest.approx(0.003)
    prompt = stub.prompts[0]
    assert "You missed the glare on the window." in prompt
    assert "Original point" in prompt, "the agent revises its current review"
    assert "Creative point" in prompt, "the other agents' points are shown as off limits"


async def test_a_revised_point_that_repeats_another_agent_is_dropped(client):
    from vmlab.feedback import revise

    await _ready_for_revision()
    revised = [{**ITEM, "recommendation": f"Revised {n}"} for n in range(3)]
    stub = _ReviseStub(revised, judge_groups=[["COM-2", "CVM-1"]])

    await revise.revise(analysis_id=ALPHA_ANALYSIS, tenant_id=ALPHA, perspective="commercial",
                        client_factory=lambda: stub)

    row = await _commercial_section()
    assert [i["recommendation"] for i in row["revised_items"]] == ["Revised 0", "Revised 2"]


async def test_a_failed_revision_leaves_the_original_on_screen(client):
    from vmlab.feedback import revise

    await _ready_for_revision()

    class Broken(_ReviseStub):
        async def complete(self, **kwargs):
            raise RuntimeError("model down")

    await revise.revise(analysis_id=ALPHA_ANALYSIS, tenant_id=ALPHA, perspective="commercial",
                        client_factory=lambda: Broken([]))

    row = await _commercial_section()
    assert row["revision_status"] == "failed"
    assert row["revised_items"] is None


async def test_a_point_the_agent_kept_unchanged_is_never_dropped_as_a_repeat(client):
    """It passed the duplicate check when first written; a second look must not remove it."""
    from vmlab.feedback import revise

    await _ready_for_revision()
    revised = [ITEM, {**ITEM, "recommendation": "Brand new point"}, {**ITEM, "recommendation": "Third point"}]
    # The judge now groups the untouched first point and the new one with Creative.
    stub = _ReviseStub(revised, judge_groups=[["COM-1", "CVM-1"], ["COM-2", "CVM-1"]])

    await revise.revise(analysis_id=ALPHA_ANALYSIS, tenant_id=ALPHA, perspective="commercial",
                        client_factory=lambda: stub)

    row = await _commercial_section()
    assert [i["recommendation"] for i in row["revised_items"]] == ["Original point", "Third point"]


async def test_a_token_from_a_slightly_faster_clock_is_accepted(client):
    """Supabase's clock ten seconds ahead of ours must not lock everyone out."""
    now = int(time.time())
    early = jwt.encode({"sub": ALICE, "aud": "authenticated", "iat": now + 10, "exp": now + 3600},
                       SECRET, algorithm="HS256")
    response = await client.get("/api/me", headers={"Authorization": f"Bearer {early}"})
    assert response.status_code == 200, response.text



# -- the knowledge base is for the server only (migration 0011) ---------------

KNOWLEDGE = ("kb_documents", "kb_chunks", "kb_cards", "kb_card_vectors")


async def test_a_signed_in_user_cannot_read_the_clients_documents(client):
    """Until 0011 anyone who signed up could read every passage with their own login."""
    from vmlab.tenancy.session import service_session, tenant_session

    # The test database hands out every table privilege, so this is the policies alone.
    async with tenant_session(ALICE) as connection:
        for table in KNOWLEDGE:
            rows = await (await connection.execute(f"select count(*) from public.{table}")).fetchone()
            assert rows[0] == 0, f"{table} is readable"
        rows = await (await connection.execute(
            "select count(*) from storage.objects where bucket_id = 'kb-pages'"
        )).fetchone()
        assert rows[0] == 0, "page pictures can be listed"

    async with service_session() as connection:
        for table in KNOWLEDGE:
            rows = await (await connection.execute(f"select count(*) from public.{table}")).fetchone()
            assert rows[0] == 1, f"the server must still read {table}"


async def test_the_migration_takes_the_privilege_away_too(client):
    """Applied again, as in production after the tables exist: now even asking is refused."""
    from vmlab.tenancy.session import service_session, tenant_session

    async with service_session() as connection:
        for name in ("0011_multimodal_knowledge.sql", "0012_card_vectors.sql"):
            with open(os.path.join(ROOT, "db/migrations", name)) as handle:
                await connection.execute(handle.read())
    for table in KNOWLEDGE:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            async with tenant_session(ALICE) as connection:
                await connection.execute(f"select 1 from public.{table}")


async def test_the_server_loads_the_index_from_the_database(client):
    from vmlab.retrieval.multimodal import load_index
    from vmlab.tenancy.session import service_session

    async with service_session() as connection:
        index = await load_index(connection)
    assert [card.cite_as for card in index.cards] == [["VM-001-04"]]
    assert index.is_page.all() and index.rank(["boxes"], None, within=index.is_page) == [0]
    assert index.has_notes and index.cards[0].asks == ["Which way should a carton face?"]


async def test_the_index_loads_without_the_finder_notes_table(client, monkeypatch):
    """The code goes live before the migration can be applied, and must not need it."""
    from vmlab.config import get_settings
    from vmlab.retrieval.multimodal import load_index
    from vmlab.tenancy.session import service_session

    async with service_session() as connection:
        await connection.execute("alter table public.kb_card_vectors rename to kb_card_vectors_away")
    try:
        async with service_session() as connection:
            assert not (await load_index(connection)).has_notes
    finally:
        async with service_session() as connection:
            await connection.execute("alter table public.kb_card_vectors_away rename to kb_card_vectors")
    monkeypatch.setattr(get_settings(), "knowledge_finder_notes", False)
    async with service_session() as connection:
        index = await load_index(connection)
    assert not index.has_notes and index.cards[0].asks == [], "switched off, the notes are not even read"


@pytest.mark.parametrize("table", ["kb_cards", "kb_card_vectors"])
async def test_start_up_refuses_a_knowledge_table_without_row_level_security(client, table):
    from vmlab.main import assert_rls_enabled
    from vmlab.tenancy.session import service_session

    await assert_rls_enabled()
    async with service_session() as connection:
        await connection.execute(f"alter table public.{table} no force row level security")
    try:
        with pytest.raises(RuntimeError, match=f"'{table}'"):
            await assert_rls_enabled()
    finally:
        async with service_session() as connection:
            await connection.execute(f"alter table public.{table} force row level security")


async def test_the_health_check_reports_the_index(client):
    body = (await client.get("/health/db")).json()
    assert body["kb_cards"] == 1 and body["kb_chunks"] == 1 and body["knowledge_mode"] == "multimodal"
