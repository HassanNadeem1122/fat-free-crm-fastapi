# tests/test_query_counts.py
# ---------------------------------------------------------------------------
# How many SQL statements a list endpoint runs, and that the number does not
# grow with the amount of data.
#
# This counts statements; it does not time anything, so it gives the same
# answer on any machine. Every relationship used to be lazy="selectin",
# which loaded each related record's own relationships in turn. The numbers
# measured before and after are in docs/CASE_STUDY.md.
# ---------------------------------------------------------------------------

from contextlib import contextmanager

import pytest
from httpx import AsyncClient
from sqlalchemy import event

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


@contextmanager
def count_statements(engine):
    """Collect every SQL statement the engine runs inside the block."""
    statements: list[str] = []

    def _record(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    event.listen(engine.sync_engine, "before_cursor_execute", _record)
    try:
        yield statements
    finally:
        event.remove(engine.sync_engine, "before_cursor_execute", _record)


async def _seed(client: AsyncClient, headers: dict, accounts: int) -> None:
    """Each account gets 3 contacts and 2 opportunities; each opportunity has a contact."""
    for a in range(accounts):
        resp = await client.post(ACCOUNTS, json=make_account_payload(name=f"Acct {a:03d}"), headers=headers)
        account_id = resp.json()["id"]
        contact_ids = []
        for c in range(3):
            resp = await client.post(
                CONTACTS,
                json=make_contact_payload(
                    last_name=f"Person {a:03d}-{c}",
                    account_id=account_id,
                    business_address={"city": "Lahore"},
                ),
                headers=headers,
            )
            contact_ids.append(resp.json()["id"])
        for o in range(2):
            await client.post(
                OPPS,
                json=make_opportunity_payload(
                    name=f"Deal {a:03d}-{o}", account_id=account_id, contact_id=contact_ids[o]
                ),
                headers=headers,
            )
        resp = await client.post(LEADS, json=make_lead_payload(last_name=f"Lead {a:03d}"), headers=headers)
        await client.post(f"{LEADS}/{resp.json()['id']}/convert", json={}, headers=headers)


# One query to load the logged-in user, one COUNT for pagination, one for the
# page itself, then one per embedded relationship.
EXPECTED = {
    ACCOUNTS: 5,   # + contacts, opportunities
    CONTACTS: 6,   # + account, opportunities, business_address
    LEADS: 5,      # + contact, business_address
    OPPS: 5,       # + account, contacts
}


@pytest.mark.parametrize("url", list(EXPECTED))
async def test_list_query_count_is_fixed(
    url: str, client: AsyncClient, auth_headers: dict, test_engine
):
    await _seed(client, auth_headers, accounts=3)
    with count_statements(test_engine) as small:
        resp = await client.get(f"{url}?per_page=100", headers=auth_headers)
    assert resp.status_code == 200
    assert resp.json()["total"] >= 3

    await _seed(client, auth_headers, accounts=9)
    with count_statements(test_engine) as large:
        resp = await client.get(f"{url}?per_page=100", headers=auth_headers)
    assert resp.status_code == 200
    assert resp.json()["total"] >= 12

    assert len(small) == len(large), "query count grew with the data"
    assert len(large) == EXPECTED[url], "\n".join(large)


async def test_detail_query_count(client: AsyncClient, auth_headers: dict, test_engine):
    await _seed(client, auth_headers, accounts=2)
    with count_statements(test_engine) as statements:
        resp = await client.get(f"{ACCOUNTS}/1", headers=auth_headers)
    assert resp.status_code == 200
    assert len(resp.json()["contacts"]) == 3
    # user + account + contacts + opportunities
    assert len(statements) == 4, "\n".join(statements)
