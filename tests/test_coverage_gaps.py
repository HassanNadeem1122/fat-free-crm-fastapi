# tests/test_coverage_gaps.py
# ---------------------------------------------------------------------------
# Routes and branches that no earlier test reached. A review of the suite
# found them by searching the tests for each route and query parameter:
# updating a lead, most list filters, logout, the stage list, the token
# lifetime, discount on create, and records marked "Shared".
# ---------------------------------------------------------------------------

from datetime import timedelta

from httpx import AsyncClient

import auth
from tests.conftest import (
    make_account_payload,
    make_contact_payload,
    make_lead_payload,
    make_opportunity_payload,
)

API = "/api/v1"


async def _create(client: AsyncClient, resource: str, payload: dict, headers: dict) -> dict:
    resp = await client.post(f"{API}/{resource}", json=payload, headers=headers)
    assert resp.status_code == 201, resp.text
    return resp.json()


async def _ids(client: AsyncClient, resource: str, headers: dict, **params) -> set[int]:
    resp = await client.get(f"{API}/{resource}", params=params, headers=headers)
    assert resp.status_code == 200, resp.text
    return {item["id"] for item in resp.json()["items"]}


class TestLeadUpdate:
    """Rails: LeadsController#update. The success path had no test."""

    async def test_patch_changes_fields_and_keeps_the_rest(
        self, client: AsyncClient, auth_headers: dict
    ):
        lead = await _create(client, "leads", make_lead_payload(), auth_headers)

        resp = await client.patch(
            f"{API}/leads/{lead['id']}",
            json={"title": "CTO", "status": "contacted", "rating": 5},
            headers=auth_headers,
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert (body["title"], body["status"], body["rating"]) == ("CTO", "contacted", 5)
        assert body["first_name"] == lead["first_name"]
        assert body["email"] == lead["email"]

        again = await client.get(f"{API}/leads/{lead['id']}", headers=auth_headers)
        assert again.json()["title"] == "CTO"

    async def test_patch_replaces_and_clears_the_address(
        self, client: AsyncClient, auth_headers: dict
    ):
        lead = await _create(
            client,
            "leads",
            make_lead_payload(business_address={"street1": "1 Old Rd", "city": "Leeds"}),
            auth_headers,
        )
        assert lead["business_address"]["city"] == "Leeds"

        resp = await client.patch(
            f"{API}/leads/{lead['id']}",
            json={"business_address": {"street1": "2 New St", "city": "York"}},
            headers=auth_headers,
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["business_address"]["city"] == "York"
        assert resp.json()["business_address"]["street1"] == "2 New St"

        resp = await client.patch(
            f"{API}/leads/{lead['id']}", json={"business_address": None}, headers=auth_headers
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["business_address"] is None


class TestListFilters:
    """Query parameters on the list endpoints that nothing exercised."""

    async def test_assigned_to_and_created_by(
        self, client: AsyncClient, auth_headers: dict, other_headers: dict, test_user, other_user
    ):
        for resource, make in (
            ("accounts", make_account_payload),
            ("contacts", make_contact_payload),
            ("leads", make_lead_payload),
            ("opportunities", make_opportunity_payload),
        ):
            mine = await _create(client, resource, make(), auth_headers)
            handed_over = await _create(
                client, resource, make(name="Second", last_name="Second", email="second@example.com",
                                       assigned_to=other_user.id)
                if resource in ("accounts", "opportunities")
                else make(last_name="Second", email="second@example.com", assigned_to=other_user.id),
                auth_headers,
            )
            theirs = await _create(
                client, resource,
                make(name="Third") if resource in ("accounts", "opportunities")
                else make(last_name="Third", email="third@example.com"),
                other_headers,
            )

            assert await _ids(client, resource, auth_headers, assigned_to=other_user.id) == {
                handed_over["id"]
            }, resource
            assert await _ids(client, resource, auth_headers, created_by=test_user.id) == {
                mine["id"], handed_over["id"]
            }, resource
            assert await _ids(client, resource, auth_headers, created_by=other_user.id) == {
                theirs["id"]
            }, resource

    async def test_contact_source_filter(self, client: AsyncClient, auth_headers: dict):
        web = await _create(client, "contacts", make_contact_payload(source="web"), auth_headers)
        await _create(
            client, "contacts",
            make_contact_payload(last_name="Referred", email="r@example.com", source="referral"),
            auth_headers,
        )
        assert await _ids(client, "contacts", auth_headers, source="web") == {web["id"]}

    async def test_lead_campaign_filter(self, client: AsyncClient, auth_headers: dict):
        in_campaign = await _create(client, "leads", make_lead_payload(campaign_id=7), auth_headers)
        await _create(
            client, "leads", make_lead_payload(last_name="Else", email="e@example.com"), auth_headers
        )
        assert await _ids(client, "leads", auth_headers, campaign_id=7) == {in_campaign["id"]}

    async def test_contacts_and_opportunities_by_account(
        self, client: AsyncClient, auth_headers: dict
    ):
        account = await _create(client, "accounts", make_account_payload(), auth_headers)
        contact = await _create(
            client, "contacts", make_contact_payload(account_id=account["id"]), auth_headers
        )
        await _create(
            client, "contacts",
            make_contact_payload(last_name="Loose", email="loose@example.com"), auth_headers,
        )
        opportunity = await _create(
            client, "opportunities",
            make_opportunity_payload(account_id=account["id"], contact_id=contact["id"]),
            auth_headers,
        )
        await _create(
            client, "opportunities", make_opportunity_payload(name="Unlinked"), auth_headers
        )

        assert await _ids(client, "contacts", auth_headers, account_id=account["id"]) == {
            contact["id"]
        }
        assert await _ids(client, "opportunities", auth_headers, account_id=account["id"]) == {
            opportunity["id"]
        }
        assert await _ids(client, "opportunities", auth_headers, contact_id=contact["id"]) == {
            opportunity["id"]
        }

    async def test_filtering_by_a_private_account_shows_nothing_to_others(
        self, client: AsyncClient, auth_headers: dict, other_headers: dict
    ):
        """
        A Public contact and opportunity inside a Private account. The other
        user may see both records on their own, but asking "what belongs to
        account N" must not confirm what that account holds.
        """
        account = await _create(
            client, "accounts", make_account_payload(access="Private"), auth_headers
        )
        contact = await _create(
            client, "contacts", make_contact_payload(account_id=account["id"]), auth_headers
        )
        opportunity = await _create(
            client, "opportunities",
            make_opportunity_payload(account_id=account["id"]), auth_headers,
        )

        assert contact["id"] in await _ids(client, "contacts", other_headers)
        assert opportunity["id"] in await _ids(client, "opportunities", other_headers)
        assert await _ids(client, "contacts", other_headers, account_id=account["id"]) == set()
        assert await _ids(client, "opportunities", other_headers, account_id=account["id"]) == set()

    async def test_filtering_by_a_private_contact_shows_nothing_to_others(
        self, client: AsyncClient, auth_headers: dict, other_headers: dict
    ):
        contact = await _create(
            client, "contacts", make_contact_payload(access="Private"), auth_headers
        )
        opportunity = await _create(
            client, "opportunities",
            make_opportunity_payload(contact_id=contact["id"]), auth_headers,
        )
        assert opportunity["id"] in await _ids(client, "opportunities", other_headers)
        assert await _ids(client, "opportunities", other_headers, contact_id=contact["id"]) == set()


class TestSharedAccess:
    """The permissions table is not ported, so Shared must act like Private."""

    async def test_shared_record_is_hidden_from_other_users(
        self, client: AsyncClient, auth_headers: dict, other_headers: dict
    ):
        for resource, make in (
            ("accounts", make_account_payload),
            ("contacts", make_contact_payload),
            ("leads", make_lead_payload),
            ("opportunities", make_opportunity_payload),
        ):
            record = await _create(client, resource, make(access="Shared"), auth_headers)
            url = f"{API}/{resource}/{record['id']}"

            assert (await client.get(url, headers=auth_headers)).status_code == 200, resource
            assert (await client.get(url, headers=other_headers)).status_code == 404, resource
            assert record["id"] not in await _ids(client, resource, other_headers), resource


class TestSmallRoutes:

    async def test_stage_list_needs_a_token(self, client: AsyncClient, auth_headers: dict):
        url = f"{API}/opportunities/settings/stages"
        assert (await client.get(url)).status_code == 401

        resp = await client.get(url, headers=auth_headers)
        assert resp.status_code == 200
        stages = resp.json()["stages"]
        assert {"prospecting", "won", "lost"} <= set(stages)

    async def test_logout_answers_but_does_not_revoke_the_token(
        self, client: AsyncClient, auth_headers: dict
    ):
        """Documented limit: tokens are stateless and stay valid until they expire."""
        resp = await client.post(f"{API}/auth/logout", headers=auth_headers)
        assert resp.status_code == 200
        assert "message" in resp.json()

        still_valid = await client.get(f"{API}/accounts", headers=auth_headers)
        assert still_valid.status_code == 200

    def test_token_lifetime(self):
        token = auth.create_access_token(user_id=1, email="a@example.com")
        payload = auth.decode_access_token(token)
        lifetime = timedelta(seconds=payload["exp"] - payload["iat"])
        assert lifetime == timedelta(hours=auth.ACCESS_TOKEN_EXPIRE_HOURS) == timedelta(hours=24)

    async def test_discount_above_amount_is_rejected_on_create(
        self, client: AsyncClient, auth_headers: dict
    ):
        resp = await client.post(
            f"{API}/opportunities",
            json=make_opportunity_payload(amount="100.00", discount="100.01"),
            headers=auth_headers,
        )
        assert resp.status_code == 422
        assert "errors" in resp.json()

        ok = await client.post(
            f"{API}/opportunities",
            json=make_opportunity_payload(amount="100.00", discount="100.00"),
            headers=auth_headers,
        )
        assert ok.status_code == 201
