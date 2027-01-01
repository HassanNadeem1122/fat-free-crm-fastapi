# scripts/smoke_test.py
# ---------------------------------------------------------------------------
# End-to-end check against a real database.
#
# The pytest suite runs on in-memory SQLite. This script walks the main CRM
# flow through the real app, the real `get_db` and whatever database
# DATABASE_URL points at, so the same code can be checked on PostgreSQL.
#
# It expects the schema to exist already:
#
#   DATABASE_URL=... alembic upgrade head
#   DATABASE_URL=... python scripts/smoke_test.py
#
# Each run registers two new users with random email addresses, so it can be
# repeated against the same database. It leaves its rows behind; point it at
# a throwaway database.
# ---------------------------------------------------------------------------

import asyncio
import sys
import uuid
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from httpx import ASGITransport, AsyncClient  # noqa: E402

from database import DATABASE_URL, engine  # noqa: E402
from main import app  # noqa: E402

API = "/api/v1"
PASSWORD = "smoke-test-password"

steps = 0


def check(condition: bool, label: str, detail: object = "") -> None:
    global steps
    if not condition:
        raise SystemExit(f"FAILED: {label} {detail}")
    steps += 1
    print(f"ok  {label}")


async def register(client: AsyncClient, first_name: str) -> dict:
    email = f"smoke-{uuid.uuid4().hex[:12]}@example.com"
    resp = await client.post(
        f"{API}/auth/register",
        json={"email": email, "password": PASSWORD, "first_name": first_name, "last_name": "Smoke"},
    )
    check(resp.status_code == 201, f"register {first_name}", resp.text)

    resp = await client.post(f"{API}/auth/login", json={"email": email, "password": PASSWORD})
    check(resp.status_code == 200, f"login {first_name}", resp.text)
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


async def run(client: AsyncClient) -> None:
    resp = await client.get("/health")
    check(resp.status_code == 200, "health")

    resp = await client.get(f"{API}/accounts")
    check(resp.status_code == 401, "list without a token is rejected")

    owner = await register(client, "Owner")
    other = await register(client, "Other")

    # Account: website is normalised, money and timestamps survive the trip.
    marker = uuid.uuid4().hex[:8]
    resp = await client.post(
        f"{API}/accounts",
        json={"name": f"Smoke {marker}", "access": "Public", "website": "smoke.example", "rating": 4},
        headers=owner,
    )
    check(resp.status_code == 201, "create account", resp.text)
    account = resp.json()
    check(account["website"] == "https://smoke.example", "website gets a scheme")
    check(bool(account["created_at"]), "created_at is returned")

    # A private contact is invisible to the other user.
    resp = await client.post(
        f"{API}/contacts",
        json={"first_name": "Priya", "last_name": f"Private {marker}", "access": "Private"},
        headers=owner,
    )
    check(resp.status_code == 201, "create private contact", resp.text)
    private_id = resp.json()["id"]
    resp = await client.get(f"{API}/contacts/{private_id}", headers=other)
    check(resp.status_code == 404, "private contact is hidden from another user")
    resp = await client.patch(f"{API}/contacts/{private_id}", json={"title": "x"}, headers=other)
    check(resp.status_code == 404, "private contact cannot be edited by another user")

    # Lead with a non-ASCII name and an address, then convert it.
    resp = await client.post(
        f"{API}/leads",
        json={
            "first_name": "Łukasz",
            "last_name": f"Nowak {marker}",
            "company": "Prospect Inc",
            "email": f"lukasz-{marker}@example.com",
            "access": "Public",
            "business_address": {"street1": "1 Main St", "city": "Kraków", "country": "PL"},
        },
        headers=owner,
    )
    check(resp.status_code == 201, "create lead", resp.text)
    lead_id = resp.json()["id"]

    resp = await client.get(f"{API}/leads", params={"q": marker}, headers=owner)
    check(resp.status_code == 200 and resp.json()["total"] == 1, "search finds the lead", resp.text)

    resp = await client.post(
        f"{API}/leads/{lead_id}/convert",
        json={
            "contact_access": "Public",
            "account": {"id": account["id"]},
            "opportunity": {
                "name": f"Deal {marker}",
                "stage": "proposal",
                "amount": "1500.50",
                "probability": 40,
                "closes_on": "2027-01-31",
            },
        },
        headers=owner,
    )
    check(resp.status_code == 200, "convert lead", resp.text)
    contact = resp.json()
    check(contact["account"]["id"] == account["id"], "converted contact is linked to the account")
    check(len(contact["opportunities"]) == 1, "conversion created one opportunity")
    opportunity_id = contact["opportunities"][0]["id"]

    resp = await client.post(f"{API}/leads/{lead_id}/convert", json={}, headers=owner)
    check(resp.status_code == 422, "a lead cannot be converted twice")

    resp = await client.get(f"{API}/accounts/{account['id']}", headers=owner)
    body = resp.json()
    check(resp.status_code == 200, "account detail", resp.text)
    check(body["contacts_count"] == 1, "account counts its contact", body["contacts_count"])
    check(body["opportunities_count"] == 1, "account counts its opportunity", body["opportunities_count"])

    resp = await client.get(f"{API}/opportunities/{opportunity_id}", headers=owner)
    opportunity = resp.json()
    check(resp.status_code == 200, "opportunity detail", resp.text)
    check(Decimal(opportunity["amount"]) == Decimal("1500.50"), "amount keeps its cents", opportunity["amount"])
    check(opportunity["closes_on"] == "2027-01-31", "close date round-trips", opportunity["closes_on"])

    resp = await client.get(f"{API}/opportunities/dashboard", headers=owner)
    dashboard = resp.json()
    check(resp.status_code == 200, "dashboard", resp.text)
    check(
        any(item["id"] == opportunity_id for item in dashboard["pipeline"]),
        "dashboard lists the open opportunity",
    )
    check(Decimal(dashboard["total_pipeline_value"]) >= Decimal("1500.50"), "dashboard sums the pipeline")

    resp = await client.patch(
        f"{API}/opportunities/{opportunity_id}", json={"stage": "won"}, headers=owner
    )
    check(resp.status_code == 200 and resp.json()["stage"] == "won", "mark opportunity won", resp.text)

    resp = await client.get(f"{API}/contacts/{contact['id']}/vcard", headers=owner)
    check(resp.status_code == 200 and "FN:Łukasz" in resp.text, "vCard export keeps the name")

    # Soft delete and restore. Anyone who can see a record may restore it,
    # so the cross-user check uses the private contact.
    resp = await client.delete(f"{API}/accounts/{account['id']}", headers=owner)
    check(resp.status_code == 204, "delete account", resp.text)
    resp = await client.get(f"{API}/accounts/{account['id']}", headers=owner)
    check(resp.status_code == 404, "deleted account is gone from the API")
    resp = await client.put(f"{API}/accounts/{account['id']}/restore", headers=owner)
    check(resp.status_code == 200, "restore the account", resp.text)

    resp = await client.delete(f"{API}/contacts/{private_id}", headers=owner)
    check(resp.status_code == 204, "delete private contact", resp.text)
    resp = await client.put(f"{API}/contacts/{private_id}/restore", headers=other)
    check(resp.status_code == 404, "another user cannot restore a private record")
    resp = await client.put(f"{API}/contacts/{private_id}/restore", headers=owner)
    check(resp.status_code == 200, "owner restores the private contact", resp.text)

    # A task about the account, due at a time in another zone.
    resp = await client.post(
        f"{API}/tasks",
        json={
            "name": f"Call {marker}",
            "bucket": "specific_time",
            "due_at": "2020-03-20T01:30:00+05:00",
            "asset_type": "Account",
            "asset_id": account["id"],
        },
        headers=owner,
    )
    check(resp.status_code == 201, "create task", resp.text)
    task = resp.json()
    check(task["due_at"] == "2020-03-19T20:30:00Z", "due date comes back in UTC", task["due_at"])
    resp = await client.get(f"{API}/tasks/{task['id']}", headers=other)
    check(resp.status_code == 404, "task is hidden from another user")
    resp = await client.get(f"{API}/tasks/totals", headers=owner)
    check(resp.json()["buckets"]["overdue"] == 1, "totals count it as overdue", resp.text)
    resp = await client.get(f"{API}/tasks", params={"bucket": "overdue"}, headers=owner)
    check([t["id"] for t in resp.json()["items"]] == [task["id"]], "list overdue tasks", resp.text)
    resp = await client.put(f"{API}/tasks/{task['id']}/complete", headers=owner)
    check(resp.json()["current_bucket"] == "completed_today", "complete the task", resp.text)
    resp = await client.put(f"{API}/tasks/{task['id']}/uncomplete", headers=owner)
    check(resp.json()["completed_at"] is None, "reopen the task", resp.text)

    for resource in ("accounts", "contacts", "leads", "opportunities", "tasks"):
        resp = await client.get(f"{API}/{resource}", params={"per_page": 5}, headers=owner)
        check(resp.status_code == 200 and resp.json()["total"] >= 1, f"list {resource}", resp.text)


async def main() -> None:
    backend = DATABASE_URL.split(":", 1)[0]
    print(f"database driver: {backend}")
    try:
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://smoke") as client:
            await run(client)
    finally:
        await engine.dispose()
    print(f"\n{steps} checks passed on {backend}")


if __name__ == "__main__":
    asyncio.run(main())
