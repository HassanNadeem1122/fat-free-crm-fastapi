# tests/test_regressions.py
# ---------------------------------------------------------------------------
# One test per bug found in the review. Each of these failed against the
# code as first published (see docs/CASE_STUDY.md for the list).
# ---------------------------------------------------------------------------

from decimal import Decimal

import pytest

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


async def _get(client: AsyncClient, url: str, headers: dict) -> dict:
    resp = await client.get(url, headers=headers)
    assert resp.status_code == 200, resp.text
    return resp.json()


# ---------------------------------------------------------------------------
# Requests that used to crash with a 500
# ---------------------------------------------------------------------------
class TestNoMoreServerErrors:

    async def test_contact_with_business_address(self, client: AsyncClient, auth_headers: dict):
        """Used to raise ModuleNotFoundError: models.polymorphic_address."""
        payload = make_contact_payload(
            business_address={"street1": "1 Main St", "city": "Lahore", "country": "PK"}
        )
        created = await _create(client, CONTACTS, payload, auth_headers)
        assert created["business_address"]["street1"] == "1 Main St"
        assert created["business_address"]["address_type"] == "Business"

        fetched = await _get(client, f"{CONTACTS}/{created['id']}", auth_headers)
        assert fetched["business_address"]["city"] == "Lahore"

        # PATCH replaces the address.
        resp = await client.patch(
            f"{CONTACTS}/{created['id']}",
            json={"business_address": {"street1": "2 Side St"}},
            headers=auth_headers,
        )
        assert resp.status_code == 200
        assert resp.json()["business_address"]["street1"] == "2 Side St"
        assert resp.json()["business_address"]["city"] is None

    async def test_lead_with_business_address(self, client: AsyncClient, auth_headers: dict):
        """Lead addresses were accepted and silently thrown away."""
        payload = make_lead_payload(business_address={"street1": "5 High St", "city": "Karachi"})
        lead = await _create(client, LEADS, payload, auth_headers)
        assert lead["business_address"]["city"] == "Karachi"

        # Converting the lead carries the address over to the new contact.
        resp = await client.post(f"{LEADS}/{lead['id']}/convert", json={}, headers=auth_headers)
        assert resp.status_code == 200
        assert resp.json()["business_address"]["street1"] == "5 High St"

    async def test_account_with_dated_opportunity(self, client: AsyncClient, auth_headers: dict):
        """
        The account response declared closes_on as a string while the database
        returns a date, so any account with a dated opportunity returned 500.
        """
        account = await _create(client, ACCOUNTS, make_account_payload(), auth_headers)
        await _create(
            client, OPPS,
            make_opportunity_payload(account_id=account["id"], closes_on="2027-03-31"),
            auth_headers,
        )
        fetched = await _get(client, f"{ACCOUNTS}/{account['id']}", auth_headers)
        assert fetched["opportunities"][0]["closes_on"] == "2027-03-31"
        assert fetched["opportunities_count"] == 1

        listing = await _get(client, ACCOUNTS, auth_headers)
        assert listing["items"][0]["opportunities"][0]["closes_on"] == "2027-03-31"

    async def test_moving_contact_back_to_a_previous_account(
        self, client: AsyncClient, auth_headers: dict
    ):
        """
        Moving a contact A -> B -> A hit the unique (account_id, contact_id)
        constraint, because the first move only soft-deleted the old link.
        """
        a = await _create(client, ACCOUNTS, make_account_payload(name="A Corp"), auth_headers)
        b = await _create(client, ACCOUNTS, make_account_payload(name="B Corp"), auth_headers)
        contact = await _create(client, CONTACTS, make_contact_payload(account_id=a["id"]), auth_headers)
        one = f"{CONTACTS}/{contact['id']}"

        resp = await client.patch(one, json={"account_id": b["id"]}, headers=auth_headers)
        assert resp.status_code == 200
        assert resp.json()["account"]["id"] == b["id"]

        resp = await client.patch(one, json={"account_id": a["id"]}, headers=auth_headers)
        assert resp.status_code == 200, resp.text
        assert resp.json()["account"]["id"] == a["id"]

        assert (await _get(client, f"{ACCOUNTS}/{a['id']}", auth_headers))["contacts_count"] == 1
        assert (await _get(client, f"{ACCOUNTS}/{b['id']}", auth_headers))["contacts_count"] == 0

    async def test_moving_opportunity_back_to_a_previous_account(
        self, client: AsyncClient, auth_headers: dict
    ):
        a = await _create(client, ACCOUNTS, make_account_payload(name="A Corp"), auth_headers)
        b = await _create(client, ACCOUNTS, make_account_payload(name="B Corp"), auth_headers)
        opp = await _create(client, OPPS, make_opportunity_payload(account_id=a["id"]), auth_headers)
        one = f"{OPPS}/{opp['id']}"

        resp = await client.patch(one, json={"account_id": b["id"]}, headers=auth_headers)
        assert resp.status_code == 200
        assert resp.json()["account"]["id"] == b["id"]

        resp = await client.patch(one, json={"account_id": a["id"]}, headers=auth_headers)
        assert resp.status_code == 200, resp.text
        assert resp.json()["account"]["id"] == a["id"]

        assert (await _get(client, f"{ACCOUNTS}/{a['id']}", auth_headers))["opportunities_count"] == 1
        assert (await _get(client, f"{ACCOUNTS}/{b['id']}", auth_headers))["opportunities_count"] == 0

    async def test_vcard_for_non_latin_name(self, client: AsyncClient, auth_headers: dict):
        """
        The name went straight into the Content-Disposition header, which can
        only carry Latin-1, so a contact called Łukasz or 王伟 returned 500.
        """
        for url, payload in (
            (CONTACTS, make_contact_payload(first_name="Łukasz", last_name="王伟")),
            (LEADS, make_lead_payload(first_name="Łukasz", last_name="王伟")),
        ):
            record = await _create(client, url, payload, auth_headers)
            resp = await client.get(f"{url}/{record['id']}/vcard", headers=auth_headers)
            assert resp.status_code == 200, resp.text
            assert "FN:Łukasz 王伟" in resp.text
            disposition = resp.headers["content-disposition"]
            assert disposition.startswith("attachment;")
            assert "filename*=UTF-8''" in disposition

    async def test_vcard_escapes_special_characters(self, client: AsyncClient, auth_headers: dict):
        """A name must not be able to add its own lines or fields to the card."""
        contact = await _create(
            client, CONTACTS,
            make_contact_payload(
                first_name="Ann;Marie", last_name='O"Neil, Jr',
                title="CTO\nEMAIL:attacker@example.com",
            ),
            auth_headers,
        )
        resp = await client.get(f"{CONTACTS}/{contact['id']}/vcard", headers=auth_headers)
        assert resp.status_code == 200
        lines = resp.text.split("\r\n")
        assert "N:O\"Neil\\, Jr;Ann\\;Marie;;;" in lines
        assert "TITLE:CTO\\nEMAIL:attacker@example.com" in lines
        assert not any(line.startswith("EMAIL:attacker") for line in lines)

    async def test_unknown_assignee_is_a_validation_error(self, client: AsyncClient, auth_headers: dict):
        """assigned_to pointing at no user was a foreign-key crash on PostgreSQL."""
        for url, payload in (
            (ACCOUNTS, make_account_payload(assigned_to=12345)),
            (CONTACTS, make_contact_payload(assigned_to=12345)),
            (LEADS, make_lead_payload(assigned_to=12345)),
            (OPPS, make_opportunity_payload(assigned_to=12345)),
        ):
            resp = await client.post(url, json=payload, headers=auth_headers)
            assert resp.status_code == 422, f"{url}: {resp.status_code} {resp.text}"

        contact = await _create(client, CONTACTS, make_contact_payload(), auth_headers)
        resp = await client.patch(
            f"{CONTACTS}/{contact['id']}", json={"reports_to": 12345}, headers=auth_headers
        )
        assert resp.status_code == 422

    async def test_unknown_account_or_contact_is_404(self, client: AsyncClient, auth_headers: dict):
        resp = await client.post(CONTACTS, json=make_contact_payload(account_id=999), headers=auth_headers)
        assert resp.status_code == 404
        resp = await client.post(OPPS, json=make_opportunity_payload(account_id=999), headers=auth_headers)
        assert resp.status_code == 404
        resp = await client.post(OPPS, json=make_opportunity_payload(contact_id=999), headers=auth_headers)
        assert resp.status_code == 404
        resp = await client.post(
            f"{CONTACTS}?related_to_lead_id=999", json=make_contact_payload(), headers=auth_headers
        )
        assert resp.status_code == 404

    async def test_convert_with_bad_close_date_is_a_validation_error(
        self, client: AsyncClient, auth_headers: dict
    ):
        lead = await _create(client, LEADS, make_lead_payload(), auth_headers)
        resp = await client.post(
            f"{LEADS}/{lead['id']}/convert",
            json={"opportunity": {"name": "Deal", "closes_on": "next tuesday"}},
            headers=auth_headers,
        )
        assert resp.status_code == 422

        resp = await client.post(
            f"{LEADS}/{lead['id']}/convert",
            json={"opportunity": {"name": "Deal", "stage": "not-a-stage"}},
            headers=auth_headers,
        )
        assert resp.status_code == 422

        # The lead is untouched by the rejected requests.
        assert (await _get(client, f"{LEADS}/{lead['id']}", auth_headers))["status"] == "new"


    async def test_contact_belongs_to_one_account_at_a_time(
        self, client: AsyncClient, auth_headers: dict
    ):
        """
        Linking a contact to a second account left two live links, and the
        next PATCH with account_id crashed with MultipleResultsFound.
        Rails: Contact has_one :account, so linking moves the contact.
        """
        a = await _create(client, ACCOUNTS, make_account_payload(name="A Corp"), auth_headers)
        b = await _create(client, ACCOUNTS, make_account_payload(name="B Corp"), auth_headers)
        c = await _create(client, ACCOUNTS, make_account_payload(name="C Corp"), auth_headers)
        contact = await _create(client, CONTACTS, make_contact_payload(account_id=a["id"]), auth_headers)

        resp = await client.post(f"{ACCOUNTS}/{b['id']}/contacts/{contact['id']}", headers=auth_headers)
        assert resp.status_code == 201
        assert (await _get(client, f"{ACCOUNTS}/{a['id']}", auth_headers))["contacts_count"] == 0
        assert (await _get(client, f"{ACCOUNTS}/{b['id']}", auth_headers))["contacts_count"] == 1

        resp = await client.patch(
            f"{CONTACTS}/{contact['id']}", json={"account_id": c["id"]}, headers=auth_headers
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["account"]["id"] == c["id"]

    async def test_values_too_long_for_their_column_are_validation_errors(
        self, client: AsyncClient, auth_headers: dict
    ):
        """
        These passed validation and then overflowed the column, which is a
        500 on PostgreSQL (SQLite does not enforce lengths, so it hid them).
        """
        checks = (
            # "https://" is added after validation, so 60 chars became 68 in a varchar(64).
            (ACCOUNTS, make_account_payload(website="w" * 48 + ".example.com")),
            (ACCOUNTS, make_account_payload(latitude="12345.5")),
            (OPPS, make_opportunity_payload(amount="12345678901.00")),  # numeric(12,2)
            (OPPS, make_opportunity_payload(amount="10.001")),
        )
        for url, payload in checks:
            resp = await client.post(url, json=payload, headers=auth_headers)
            assert resp.status_code == 422, f"{url} {payload}: {resp.status_code}"

    async def test_long_email_fits_the_column(self, client: AsyncClient, auth_headers: dict, db_session):
        """
        Upstream stores email in varchar(254). The port declared varchar(64)
        for contacts and leads but validated nothing, so a normal 70-character
        address would have overflowed the column on PostgreSQL.
        """
        from models.contact import Contact
        from models.lead import Lead

        assert Contact.__table__.c.email.type.length == 254
        assert Contact.__table__.c.alt_email.type.length == 254
        assert Lead.__table__.c.email.type.length == 254
        assert Lead.__table__.c.alt_email.type.length == 254

        long_email = f"{'a' * 60}@example.com"  # 72 characters
        contact = await _create(client, CONTACTS, make_contact_payload(email=long_email), auth_headers)
        assert contact["email"] == long_email
        lead = await _create(client, LEADS, make_lead_payload(alt_email=long_email), auth_headers)
        assert lead["alt_email"] == long_email

    async def test_contact_opportunities_endpoint(self, client: AsyncClient, auth_headers: dict):
        """Returned raw ORM objects and died with RecursionError once a link existed."""
        contact = await _create(client, CONTACTS, make_contact_payload(), auth_headers)
        opp = await _create(
            client, OPPS, make_opportunity_payload(name="Deal", contact_id=contact["id"]), auth_headers
        )
        data = await _get(client, f"{CONTACTS}/{contact['id']}/opportunities", auth_headers)
        assert data["contact_id"] == contact["id"]
        assert [o["id"] for o in data["opportunities"]] == [opp["id"]]
        assert data["opportunities"][0]["name"] == "Deal"
        assert "subscribed_users" not in data["opportunities"][0]


# ---------------------------------------------------------------------------
# Requests that returned the wrong answer
# ---------------------------------------------------------------------------
class TestWrongResults:

    async def test_lead_search_and_state_filter_combine(self, client: AsyncClient, auth_headers: dict):
        """state= used to replace the whole query, dropping q=."""
        await _create(client, LEADS, make_lead_payload(last_name="Alpha", status="new"), auth_headers)
        await _create(client, LEADS, make_lead_payload(last_name="Alpha", status="rejected"), auth_headers)
        await _create(client, LEADS, make_lead_payload(last_name="Beta", status="new"), auth_headers)

        data = await _get(client, f"{LEADS}?q=Alpha&state=new", auth_headers)
        assert data["total"] == 1
        assert data["items"][0]["last_name"] == "Alpha"
        assert data["items"][0]["status"] == "new"

    async def test_opportunity_filters_combine(self, client: AsyncClient, auth_headers: dict):
        """stage= used to replace both q= and state=."""
        await _create(client, OPPS, make_opportunity_payload(name="Alpha won", stage="won"), auth_headers)
        await _create(client, OPPS, make_opportunity_payload(name="Alpha open", stage="proposal"), auth_headers)
        await _create(client, OPPS, make_opportunity_payload(name="Beta won", stage="won"), auth_headers)

        data = await _get(client, f"{OPPS}?q=Alpha&stage=won", auth_headers)
        assert [o["name"] for o in data["items"]] == ["Alpha won"]

        data = await _get(client, f"{OPPS}?q=Alpha&state=proposal", auth_headers)
        assert [o["name"] for o in data["items"]] == ["Alpha open"]

        data = await _get(client, f"{OPPS}?q=Alpha&stage=pipeline", auth_headers)
        assert [o["name"] for o in data["items"]] == ["Alpha open"]

    async def test_search_treats_wildcards_as_text(self, client: AsyncClient, auth_headers: dict):
        """q=% matched every row because LIKE wildcards were not escaped."""
        await _create(client, ACCOUNTS, make_account_payload(name="Plain Corp"), auth_headers)
        await _create(client, ACCOUNTS, make_account_payload(name="100% Organic"), auth_headers)

        data = await _get(client, f"{ACCOUNTS}?q=%25", auth_headers)
        assert [a["name"] for a in data["items"]] == ["100% Organic"]

        data = await _get(client, f"{ACCOUNTS}?q=_", auth_headers)
        assert data["total"] == 0

    async def test_patch_can_clear_optional_fields(self, client: AsyncClient, auth_headers: dict, test_user):
        """
        PATCH ignored every null, so a phone number could never be removed and
        a record could never be unassigned.
        """
        contact = await _create(
            client, CONTACTS, make_contact_payload(assigned_to=test_user.id), auth_headers
        )
        assert contact["phone"] == "555-0101"

        resp = await client.patch(
            f"{CONTACTS}/{contact['id']}",
            json={"phone": None, "assigned_to": None},
            headers=auth_headers,
        )
        assert resp.status_code == 200
        assert resp.json()["phone"] is None
        assert resp.json()["assigned_to"] is None
        # Fields that were not sent are left alone.
        assert resp.json()["email"] == "jane.doe@example.com"

    async def test_patch_cannot_null_required_fields(self, client: AsyncClient, auth_headers: dict):
        checks = (
            (ACCOUNTS, make_account_payload(), {"name": None}),
            (ACCOUNTS, make_account_payload(), {"rating": None}),
            (CONTACTS, make_contact_payload(), {"first_name": None}),
            (CONTACTS, make_contact_payload(), {"do_not_call": None}),
            (LEADS, make_lead_payload(), {"last_name": None}),
            (OPPS, make_opportunity_payload(), {"name": None}),
            (OPPS, make_opportunity_payload(), {"access": None}),
        )
        for url, payload, patch in checks:
            record = await _create(client, url, payload, auth_headers)
            resp = await client.patch(f"{url}/{record['id']}", json=patch, headers=auth_headers)
            assert resp.status_code == 422, f"{url} {patch}: {resp.status_code}"

    async def test_discount_checked_against_stored_amount(self, client: AsyncClient, auth_headers: dict):
        """The discount rule only ran when amount and discount arrived together."""
        opp = await _create(
            client, OPPS, make_opportunity_payload(amount=500, discount=100), auth_headers
        )
        one = f"{OPPS}/{opp['id']}"

        # Lowering the amount under the stored discount is rejected...
        resp = await client.patch(one, json={"amount": 50}, headers=auth_headers)
        assert resp.status_code == 422
        # ...and nothing changed.
        assert Decimal((await _get(client, one, auth_headers))["amount"]) == Decimal("500")

        # A valid change still goes through.
        resp = await client.patch(one, json={"amount": 400}, headers=auth_headers)
        assert resp.status_code == 200
        assert Decimal(resp.json()["net_amount"]) == Decimal("300")

    async def test_unlink_really_removes_the_contact(self, client: AsyncClient, auth_headers: dict):
        """
        DELETE /accounts/{id}/contacts/{id} lowered the counter but never
        removed the link (a coroutine was created and not awaited).
        """
        account = await _create(client, ACCOUNTS, make_account_payload(), auth_headers)
        contact = await _create(client, CONTACTS, make_contact_payload(), auth_headers)
        link = f"{ACCOUNTS}/{account['id']}/contacts/{contact['id']}"

        assert (await client.post(link, headers=auth_headers)).status_code == 201
        assert (await client.post(link, headers=auth_headers)).status_code == 409
        assert (await client.delete(link, headers=auth_headers)).status_code == 204

        view = await _get(client, f"{ACCOUNTS}/{account['id']}", auth_headers)
        assert view["contacts"] == []
        assert view["contacts_count"] == 0
        assert (await _get(client, f"{CONTACTS}/{contact['id']}", auth_headers))["account"] is None

        # Unlinking twice is a 404, and linking again works.
        assert (await client.delete(link, headers=auth_headers)).status_code == 404
        assert (await client.post(link, headers=auth_headers)).status_code == 201
        assert (await _get(client, f"{ACCOUNTS}/{account['id']}", auth_headers))["contacts_count"] == 1

    async def test_account_counters_follow_real_links(self, client: AsyncClient, auth_headers: dict):
        """contacts_count / opportunities_count drifted on several paths."""
        account = await _create(client, ACCOUNTS, make_account_payload(), auth_headers)
        one = f"{ACCOUNTS}/{account['id']}"

        # Converting a lead into an existing account counts the new contact
        # and the new opportunity.
        lead = await _create(client, LEADS, make_lead_payload(), auth_headers)
        resp = await client.post(
            f"{LEADS}/{lead['id']}/convert",
            json={"account": {"id": account["id"]}, "opportunity": {"name": "First deal"}},
            headers=auth_headers,
        )
        assert resp.status_code == 200, resp.text
        contact_id = resp.json()["id"]
        view = await _get(client, one, auth_headers)
        assert (view["contacts_count"], view["opportunities_count"]) == (1, 1)
        opp_id = view["opportunities"][0]["id"]

        # Deleting the opportunity and the contact lowers the counters.
        await client.delete(f"{OPPS}/{opp_id}", headers=auth_headers)
        await client.delete(f"{CONTACTS}/{contact_id}", headers=auth_headers)
        view = await _get(client, one, auth_headers)
        assert (view["contacts_count"], view["opportunities_count"]) == (0, 0)

        # Restoring them raises the counters again.
        await client.put(f"{OPPS}/{opp_id}/restore", headers=auth_headers)
        await client.put(f"{CONTACTS}/{contact_id}/restore", headers=auth_headers)
        view = await _get(client, one, auth_headers)
        assert (view["contacts_count"], view["opportunities_count"]) == (1, 1)

    async def test_convert_requires_account_id_or_name(self, client: AsyncClient, auth_headers: dict):
        """An empty account object was accepted and silently ignored."""
        lead = await _create(client, LEADS, make_lead_payload(), auth_headers)
        resp = await client.post(
            f"{LEADS}/{lead['id']}/convert", json={"account": {}}, headers=auth_headers
        )
        assert resp.status_code == 422

    async def test_lists_have_a_stable_order(self, client: AsyncClient, auth_headers: dict):
        """Rows with equal sort keys could repeat or vanish across pages."""
        for _ in range(5):
            await _create(client, ACCOUNTS, make_account_payload(name="Same Name"), auth_headers)

        seen = []
        for page in (1, 2, 3):
            data = await _get(client, f"{ACCOUNTS}?page={page}&per_page=2", auth_headers)
            seen += [a["id"] for a in data["items"]]
        assert seen == sorted(seen)
        assert len(set(seen)) == 5

    async def test_deleted_at_is_timezone_aware_utc(self, client: AsyncClient, auth_headers: dict):
        """soft_delete() stored a naive datetime.utcnow() in a timezone-aware column."""
        from models.account import Account

        account = Account(name="x")
        account.soft_delete()
        assert account.deleted_at.tzinfo is not None
        assert account.deleted_at.utcoffset().total_seconds() == 0


    async def test_stage_can_be_empty(self, client: AsyncClient, auth_headers: dict):
        """
        A stage of null is valid (it is the "other" bucket of the state
        filter) but could not be stored: create replaced it with
        "prospecting" and PATCH ignored it.
        """
        default = await _create(client, OPPS, make_opportunity_payload(), auth_headers)
        assert default["stage"] == "prospecting"

        payload = make_opportunity_payload(name="No stage")
        payload["stage"] = None
        created = await _create(client, OPPS, payload, auth_headers)
        assert created["stage"] is None

        resp = await client.patch(f"{OPPS}/{default['id']}", json={"stage": None}, headers=auth_headers)
        assert resp.json()["stage"] is None

        data = await _get(client, f"{OPPS}?state=other", auth_headers)
        assert data["total"] == 2
        data = await _get(client, f"{OPPS}?stage=pipeline", auth_headers)
        assert data["total"] == 2

    async def test_dashboard_totals_and_scope(
        self, client: AsyncClient, auth_headers: dict, other_headers: dict, test_user, other_user
    ):
        """
        Rails: scope :visible_on_dashboard is (mine and unassigned) or assigned
        to me, and not won or lost. A deal with no stage stays out too, because
        SQL's NULL != 'won' is not true. Weighted totals subtract the discount.
        """
        # On my dashboard: mine and unassigned, or assigned to me by anyone.
        kept = [
            await _create(client, OPPS, make_opportunity_payload(amount="1000.50", probability=50), auth_headers),
            await _create(client, OPPS, make_opportunity_payload(amount=200, probability=None), auth_headers),
            await _create(client, OPPS, make_opportunity_payload(amount=1000, discount=100, probability=20), auth_headers),
            await _create(client, OPPS, make_opportunity_payload(amount=300, probability=10, assigned_to=test_user.id), other_headers),
        ]
        # Not on it: I created this one and handed it to someone else.
        handed_over = await _create(
            client, OPPS, make_opportunity_payload(amount=5000, probability=50, assigned_to=other_user.id), auth_headers
        )
        await _create(client, OPPS, make_opportunity_payload(amount=9000, stage=None), auth_headers)
        await _create(client, OPPS, make_opportunity_payload(amount=9000, stage="won"), auth_headers)
        await _create(client, OPPS, make_opportunity_payload(amount=9000, stage="lost"), auth_headers)
        await _create(client, OPPS, make_opportunity_payload(amount=7000, probability=10), other_headers)

        data = await _get(client, f"{OPPS}/dashboard", auth_headers)
        assert {o["id"] for o in data["pipeline"]} == {o["id"] for o in kept}
        assert Decimal(data["total_pipeline_value"]) == Decimal("2500.50")
        # 1000.50 * 50% + (1000 - 100) * 20% + 300 * 10%
        assert Decimal(data["total_weighted_value"]) == Decimal("710.25")
        assert set(data) == {"pipeline", "total_pipeline_value", "total_weighted_value"}

        # The other user sees their own 7000 deal and the 5000 one handed to
        # them, but not the 300 one they created and assigned to me.
        theirs = await _get(client, f"{OPPS}/dashboard", other_headers)
        assert handed_over["id"] in {o["id"] for o in theirs["pipeline"]}
        assert Decimal(theirs["total_pipeline_value"]) == Decimal("12000")


# ---------------------------------------------------------------------------
# Error responses
# ---------------------------------------------------------------------------
class TestErrorShape:

    async def test_404_keeps_its_message(self, client: AsyncClient, auth_headers: dict):
        """A blanket 404 handler replaced every message with 'Record not found'."""
        resp = await client.get(f"{LEADS}/999", headers=auth_headers)
        assert resp.status_code == 404
        assert resp.json() == {"error": "Lead not found"}

    async def test_unknown_route_is_404(self, client: AsyncClient):
        resp = await client.get("/api/v1/nope")
        assert resp.status_code == 404
        assert resp.json() == {"error": "Not Found"}

    async def test_validation_errors_name_the_field(self, client: AsyncClient, auth_headers: dict):
        resp = await client.post(ACCOUNTS, json={"rating": 9}, headers=auth_headers)
        assert resp.status_code == 422
        body = resp.json()
        assert body["error"] == "Validation failed"
        assert "name" in body["errors"]
        assert "rating" in body["errors"]


# ---------------------------------------------------------------------------
# Request ids and startup
# ---------------------------------------------------------------------------
class TestRequestIdAndStartup:

    async def test_request_id_is_echoed_or_replaced(self, client: AsyncClient):
        resp = await client.get("/health", headers={"X-Request-ID": "abc-123_ok"})
        assert resp.headers["x-request-id"] == "abc-123_ok"

        # Anything that is not a short plain token is replaced with a UUID,
        # so a client cannot write arbitrary text into the logs.
        for bad in ("x" * 500, "has spaces", "new\tline"):
            resp = await client.get("/health", headers={"X-Request-ID": bad})
            assert resp.headers["x-request-id"] != bad
            assert len(resp.headers["x-request-id"]) == 36

    def test_tables_are_only_auto_created_for_sqlite(self):
        from main import should_create_tables

        pg = "postgresql+asyncpg://u:p@db/crm"
        lite = "sqlite+aiosqlite:///./crm_dev.db"
        assert should_create_tables(lite, None) is True
        assert should_create_tables(pg, None) is False
        assert should_create_tables(pg, "1") is True
        assert should_create_tables(lite, "0") is False
        assert should_create_tables(pg, "") is False


@pytest.mark.parametrize("resource", ["accounts", "contacts", "leads", "opportunities"])
async def test_search_term_length_is_capped(client: AsyncClient, auth_headers: dict, resource: str):
    """Every word in q becomes another LIKE pattern, so q needs an upper bound."""
    ok = await client.get(f"/api/v1/{resource}", params={"q": "a" * 100}, headers=auth_headers)
    assert ok.status_code == 200

    too_long = await client.get(f"/api/v1/{resource}", params={"q": "a" * 101}, headers=auth_headers)
    assert too_long.status_code == 422


class TestPicklistsMatchUpstream:
    """
    Fat Free CRM keeps its status, source and stage lists in
    config/settings.default.yml. The first version of this port said it used
    those defaults but shipped different lists, so a lead that Fat Free CRM
    calls "contacted" or "rejected" could not be stored. The expected values
    below are copied from upstream commit 6ac8d4f.
    """

    LEAD_STATUS = ["new", "contacted", "converted", "rejected"]
    LEAD_SOURCE = [
        "campaign", "cold_call", "conference", "online", "referral",
        "self", "web", "word_of_mouth", "other",
    ]
    OPPORTUNITY_STAGE = [
        "prospecting", "analysis", "presentation", "proposal",
        "negotiation", "final_review", "won", "lost",
    ]

    def test_models_and_schemas_use_the_upstream_lists(self):
        from typing import get_args

        from models.lead import LeadSource, LeadStatus
        from models.opportunity import OpportunityStage
        from schemas.lead import LEAD_SOURCE_VALUES, LEAD_STATUS_VALUES
        from schemas.opportunity import OPPORTUNITY_SOURCE_VALUES, OPPORTUNITY_STAGE_VALUES

        assert [s.value for s in LeadStatus] == self.LEAD_STATUS
        assert [s.value for s in LeadSource] == self.LEAD_SOURCE
        assert [s.value for s in OpportunityStage] == self.OPPORTUNITY_STAGE
        assert list(get_args(LEAD_STATUS_VALUES)) == self.LEAD_STATUS
        assert list(get_args(LEAD_SOURCE_VALUES)) == self.LEAD_SOURCE
        assert list(get_args(OPPORTUNITY_STAGE_VALUES)) == self.OPPORTUNITY_STAGE
        assert list(get_args(OPPORTUNITY_SOURCE_VALUES)) == self.LEAD_SOURCE

    async def test_api_accepts_upstream_values_and_refuses_others(
        self, client: AsyncClient, auth_headers: dict
    ):
        lead = await client.post(
            LEADS,
            json=make_lead_payload(status="rejected", source="referral"),
            headers=auth_headers,
        )
        assert lead.status_code == 201, lead.text

        opportunity = await client.post(
            OPPS,
            json=make_opportunity_payload(stage="final_review", source="web"),
            headers=auth_headers,
        )
        assert opportunity.status_code == 201, opportunity.text

        for url, payload in (
            (LEADS, make_lead_payload(email="x@example.com", status="in_process")),
            (LEADS, make_lead_payload(email="y@example.com", source="trade_show")),
            (OPPS, make_opportunity_payload(stage="needs_analysis")),
        ):
            resp = await client.post(url, json=payload, headers=auth_headers)
            assert resp.status_code == 422, resp.text
