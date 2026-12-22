# tests/test_authorization.py
# ---------------------------------------------------------------------------
# Who can see and change what.
# Rails equivalent: CanCan Ability specs (spec/models/users/abilities/*).
#
# The rule being tested everywhere: a record is yours to see and change when
# it is Public, or you created it, or it is assigned to you. Anything else
# must look exactly like a record that does not exist (404), so that record
# ids cannot be probed.
#
# Every test here uses two real users. The original suite only ever had one,
# which is why none of these gaps were caught.
# ---------------------------------------------------------------------------

from httpx import AsyncClient

from tests.conftest import (
    make_account_payload,
    make_contact_payload,
    make_lead_payload,
    make_opportunity_payload,
)

ACCOUNTS = "/api/v1/accounts"
CONTACTS = "/api/v1/contacts"
LEADS = "/api/v1/leads"
OPPS = "/api/v1/opportunities"


async def _create(client: AsyncClient, url: str, payload: dict, headers: dict) -> dict:
    resp = await client.post(url, json=payload, headers=headers)
    assert resp.status_code == 201, resp.text
    return resp.json()


class TestPrivateRecordsAreHidden:
    """A Private record behaves like a missing record for everyone else."""

    async def test_private_records_404_for_other_user(
        self, client: AsyncClient, auth_headers: dict, other_headers: dict
    ):
        created = {
            ACCOUNTS: await _create(client, ACCOUNTS, make_account_payload(access="Private"), auth_headers),
            CONTACTS: await _create(client, CONTACTS, make_contact_payload(access="Private"), auth_headers),
            LEADS: await _create(client, LEADS, make_lead_payload(access="Private"), auth_headers),
            OPPS: await _create(client, OPPS, make_opportunity_payload(access="Private"), auth_headers),
        }
        for url, record in created.items():
            one = f"{url}/{record['id']}"
            assert (await client.get(one, headers=auth_headers)).status_code == 200
            assert (await client.get(one, headers=other_headers)).status_code == 404
            assert (await client.patch(one, json={}, headers=other_headers)).status_code == 404
            assert (await client.delete(one, headers=other_headers)).status_code == 404

            listing = await client.get(url, headers=other_headers)
            assert listing.json()["total"] == 0

    async def test_assignee_can_see_private_record(
        self, client: AsyncClient, auth_headers: dict, other_headers: dict, other_user
    ):
        lead = await _create(
            client, LEADS,
            make_lead_payload(access="Private", assigned_to=other_user.id),
            auth_headers,
        )
        resp = await client.get(f"{LEADS}/{lead['id']}", headers=other_headers)
        assert resp.status_code == 200


class TestRestoreRequiresAccess:
    """PUT /<entity>/{id}/restore used to skip the visibility check entirely."""

    async def test_other_user_cannot_restore_private_records(
        self, client: AsyncClient, auth_headers: dict, other_headers: dict
    ):
        created = {
            ACCOUNTS: await _create(client, ACCOUNTS, make_account_payload(access="Private"), auth_headers),
            CONTACTS: await _create(client, CONTACTS, make_contact_payload(access="Private"), auth_headers),
            LEADS: await _create(client, LEADS, make_lead_payload(access="Private"), auth_headers),
            OPPS: await _create(client, OPPS, make_opportunity_payload(access="Private"), auth_headers),
        }
        for url, record in created.items():
            one = f"{url}/{record['id']}"
            assert (await client.delete(one, headers=auth_headers)).status_code == 204

            # The other user must not be able to bring it back or read it.
            resp = await client.put(f"{one}/restore", headers=other_headers)
            assert resp.status_code == 404, f"{url}: {resp.text}"

            # Still deleted for the owner.
            assert (await client.get(one, headers=auth_headers)).status_code == 404

            # The owner can restore it.
            resp = await client.put(f"{one}/restore", headers=auth_headers)
            assert resp.status_code == 200
            assert resp.json()["deleted_at"] is None


class TestLinkingRequiresAccess:
    """You can only link records you are allowed to see."""

    async def test_cannot_create_contact_in_someone_elses_private_account(
        self, client: AsyncClient, auth_headers: dict, other_headers: dict
    ):
        secret = await _create(
            client, ACCOUNTS, make_account_payload(name="Secret Deal Ltd", access="Private"), auth_headers
        )
        resp = await client.post(
            CONTACTS, json=make_contact_payload(account_id=secret["id"]), headers=other_headers
        )
        assert resp.status_code == 404
        assert "Secret Deal Ltd" not in resp.text

        # Nothing was half-created.
        mine = await client.get(CONTACTS, headers=other_headers)
        assert mine.json()["total"] == 0

    async def test_cannot_move_contact_into_someone_elses_private_account(
        self, client: AsyncClient, auth_headers: dict, other_headers: dict
    ):
        secret = await _create(
            client, ACCOUNTS, make_account_payload(name="Secret Deal Ltd", access="Private"), auth_headers
        )
        contact = await _create(client, CONTACTS, make_contact_payload(), other_headers)
        resp = await client.patch(
            f"{CONTACTS}/{contact['id']}", json={"account_id": secret["id"]}, headers=other_headers
        )
        assert resp.status_code == 404
        assert "Secret Deal Ltd" not in resp.text

    async def test_cannot_create_opportunity_on_someone_elses_private_records(
        self, client: AsyncClient, auth_headers: dict, other_headers: dict
    ):
        secret_account = await _create(
            client, ACCOUNTS, make_account_payload(name="Secret Deal Ltd", access="Private"), auth_headers
        )
        secret_contact = await _create(
            client, CONTACTS, make_contact_payload(last_name="Hidden", access="Private"), auth_headers
        )

        resp = await client.post(
            OPPS, json=make_opportunity_payload(account_id=secret_account["id"]), headers=other_headers
        )
        assert resp.status_code == 404
        assert "Secret Deal Ltd" not in resp.text

        resp = await client.post(
            OPPS, json=make_opportunity_payload(contact_id=secret_contact["id"]), headers=other_headers
        )
        assert resp.status_code == 404
        assert "Hidden" not in resp.text

        assert (await client.get(OPPS, headers=other_headers)).json()["total"] == 0

    async def test_cannot_convert_lead_into_someone_elses_private_account(
        self, client: AsyncClient, auth_headers: dict, other_headers: dict
    ):
        secret = await _create(
            client, ACCOUNTS, make_account_payload(name="Secret Deal Ltd", access="Private"), auth_headers
        )
        lead = await _create(client, LEADS, make_lead_payload(), other_headers)

        resp = await client.post(
            f"{LEADS}/{lead['id']}/convert",
            json={"account": {"id": secret["id"]}},
            headers=other_headers,
        )
        assert resp.status_code == 404
        assert "Secret Deal Ltd" not in resp.text

        # The failed conversion left nothing behind.
        after = await client.get(f"{LEADS}/{lead['id']}", headers=other_headers)
        assert after.json()["status"] == "new"
        assert (await client.get(CONTACTS, headers=other_headers)).json()["total"] == 0

    async def test_cannot_link_someone_elses_private_contact(
        self, client: AsyncClient, auth_headers: dict, other_headers: dict
    ):
        hidden = await _create(
            client, CONTACTS,
            make_contact_payload(last_name="Hidden", email="secret@example.com", access="Private"),
            auth_headers,
        )
        mine = await _create(client, ACCOUNTS, make_account_payload(), other_headers)

        resp = await client.post(
            f"{ACCOUNTS}/{mine['id']}/contacts/{hidden['id']}", headers=other_headers
        )
        assert resp.status_code == 404

        view = await client.get(f"{ACCOUNTS}/{mine['id']}", headers=other_headers)
        assert view.json()["contacts"] == []
        assert "secret@example.com" not in view.text

    async def test_cannot_unlink_contact_from_someone_elses_private_account(
        self, client: AsyncClient, auth_headers: dict, other_headers: dict
    ):
        account = await _create(client, ACCOUNTS, make_account_payload(access="Private"), auth_headers)
        contact = await _create(
            client, CONTACTS, make_contact_payload(account_id=account["id"]), auth_headers
        )

        resp = await client.delete(
            f"{ACCOUNTS}/{account['id']}/contacts/{contact['id']}", headers=other_headers
        )
        assert resp.status_code == 404

        still = await client.get(f"{ACCOUNTS}/{account['id']}", headers=auth_headers)
        assert still.json()["contacts_count"] == 1
        assert [c["id"] for c in still.json()["contacts"]] == [contact["id"]]


class TestNestedRecordsRespectAccess:
    """Related records embedded in a response are filtered the same way."""

    async def test_account_does_not_expose_private_contacts_or_opportunities(
        self, client: AsyncClient, auth_headers: dict, other_headers: dict
    ):
        account = await _create(client, ACCOUNTS, make_account_payload(), auth_headers)
        public = await _create(
            client, CONTACTS,
            make_contact_payload(last_name="Visible", account_id=account["id"]),
            auth_headers,
        )
        await _create(
            client, CONTACTS,
            make_contact_payload(
                last_name="Hidden", email="hidden@example.com",
                access="Private", account_id=account["id"],
            ),
            auth_headers,
        )
        await _create(
            client, OPPS,
            make_opportunity_payload(name="Hidden Deal", access="Private", account_id=account["id"]),
            auth_headers,
        )

        owner_view = (await client.get(f"{ACCOUNTS}/{account['id']}", headers=auth_headers)).json()
        assert len(owner_view["contacts"]) == 2
        assert len(owner_view["opportunities"]) == 1

        other_view = await client.get(f"{ACCOUNTS}/{account['id']}", headers=other_headers)
        assert other_view.status_code == 200
        assert [c["id"] for c in other_view.json()["contacts"]] == [public["id"]]
        assert other_view.json()["opportunities"] == []
        assert "Hidden" not in other_view.text

        listing = await client.get(ACCOUNTS, headers=other_headers)
        assert "Hidden" not in listing.text

    async def test_contact_opportunities_hide_private_ones(
        self, client: AsyncClient, auth_headers: dict, other_headers: dict
    ):
        contact = await _create(client, CONTACTS, make_contact_payload(), auth_headers)
        public = await _create(
            client, OPPS, make_opportunity_payload(name="Open Deal", contact_id=contact["id"]), auth_headers
        )
        await _create(
            client, OPPS,
            make_opportunity_payload(name="Hidden Deal", access="Private", contact_id=contact["id"]),
            auth_headers,
        )

        for url in (f"{CONTACTS}/{contact['id']}/opportunities", f"{CONTACTS}/{contact['id']}"):
            resp = await client.get(url, headers=other_headers)
            assert resp.status_code == 200
            assert [o["id"] for o in resp.json()["opportunities"]] == [public["id"]]
            assert "Hidden Deal" not in resp.text

    async def test_opportunity_hides_private_account_and_contacts(
        self, client: AsyncClient, auth_headers: dict, other_headers: dict
    ):
        account = await _create(
            client, ACCOUNTS, make_account_payload(name="Secret Deal Ltd", access="Private"), auth_headers
        )
        contact = await _create(
            client, CONTACTS, make_contact_payload(last_name="Hidden", access="Private"), auth_headers
        )
        opp = await _create(
            client, OPPS,
            make_opportunity_payload(account_id=account["id"], contact_id=contact["id"]),
            auth_headers,
        )

        resp = await client.get(f"{OPPS}/{opp['id']}", headers=other_headers)
        assert resp.status_code == 200
        assert resp.json()["account"] is None
        assert resp.json()["contacts"] == []
        assert "Secret Deal Ltd" not in resp.text
        assert "Hidden" not in resp.text

    async def test_soft_deleted_contact_leaves_account_listing(
        self, client: AsyncClient, auth_headers: dict
    ):
        account = await _create(client, ACCOUNTS, make_account_payload(), auth_headers)
        contact = await _create(
            client, CONTACTS, make_contact_payload(account_id=account["id"]), auth_headers
        )
        assert (await client.delete(f"{CONTACTS}/{contact['id']}", headers=auth_headers)).status_code == 204

        view = (await client.get(f"{ACCOUNTS}/{account['id']}", headers=auth_headers)).json()
        assert view["contacts"] == []
        assert view["contacts_count"] == 0

        # Restoring the contact puts it back.
        await client.put(f"{CONTACTS}/{contact['id']}/restore", headers=auth_headers)
        view = (await client.get(f"{ACCOUNTS}/{account['id']}", headers=auth_headers)).json()
        assert [c["id"] for c in view["contacts"]] == [contact["id"]]
        assert view["contacts_count"] == 1
