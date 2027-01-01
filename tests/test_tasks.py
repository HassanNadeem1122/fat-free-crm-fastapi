# tests/test_tasks.py
# ---------------------------------------------------------------------------
# Tasks: who sees them, when they are due, and completing them.
# Rails equivalent: spec/models/polymorphic/task_spec.rb and
# spec/controllers/tasks_controller_spec.rb
#
# "Now" is fixed in most tests. 1 January 2014 is a Wednesday, the day
# upstream freezes its own spec at.
# ---------------------------------------------------------------------------

from datetime import datetime, timedelta, timezone

import pytest
from httpx import AsyncClient

import models.task
import routers.tasks
from models.task import Task, completed_windows, due_date_for, due_windows
from tests.conftest import (
    make_account_payload,
    make_contact_payload,
    make_lead_payload,
    make_opportunity_payload,
)
from tests.test_query_counts import count_statements

TASKS = "/api/v1/tasks"
WEDNESDAY = datetime(2014, 1, 1, 16, 14, tzinfo=timezone.utc)
DUE = ["overdue", "due_asap", "due_today", "due_tomorrow", "due_this_week", "due_next_week", "due_later"]
DONE = [
    "completed_today", "completed_yesterday", "completed_this_week",
    "completed_last_week", "completed_this_month", "completed_last_month",
]


def at(year, month, day, hour=0, minute=0) -> datetime:
    return datetime(year, month, day, hour, minute, tzinfo=timezone.utc)


@pytest.fixture
def clock(monkeypatch):
    """Sets what "now" is for the task code. Starts on WEDNESDAY."""

    def set_to(now: datetime) -> None:
        monkeypatch.setattr(models.task, "utcnow", lambda: now)
        monkeypatch.setattr(routers.tasks, "utcnow", lambda: now)

    set_to(WEDNESDAY)
    return set_to


async def _create(client: AsyncClient, headers: dict, name: str = "Call back", **fields) -> dict:
    resp = await client.post(TASKS, json={"name": name, **fields}, headers=headers)
    assert resp.status_code == 201, resp.text
    return resp.json()


async def _names(client: AsyncClient, headers: dict, **params) -> list[str]:
    resp = await client.get(TASKS, params=params, headers=headers)
    assert resp.status_code == 200, resp.text
    assert resp.json()["total"] == len(resp.json()["items"])
    return [task["name"] for task in resp.json()["items"]]


class TestWhoSeesATask:
    """The creator and the assignee. To anyone else it does not exist."""

    async def test_a_stranger_gets_404_everywhere(
        self, client: AsyncClient, auth_headers: dict, other_headers: dict
    ):
        task = await _create(client, auth_headers)
        one = f"{TASKS}/{task['id']}"
        calls = [
            ("GET", one), ("PATCH", one), ("PUT", f"{one}/complete"),
            ("PUT", f"{one}/uncomplete"), ("DELETE", one),
        ]
        for method, url in calls:
            resp = await client.request(
                method, url, headers=other_headers, json={"name": "x"} if method == "PATCH" else None
            )
            assert resp.status_code == 404, f"{method} {url}"
        for view in ("pending", "assigned", "completed"):
            assert await _names(client, other_headers, view=view) == []

        assert (await client.delete(one, headers=auth_headers)).status_code == 204
        assert (await client.put(f"{one}/restore", headers=other_headers)).status_code == 404

        unchanged = await client.put(f"{one}/restore", headers=auth_headers)
        assert unchanged.status_code == 200
        assert unchanged.json()["name"] == "Call back"
        assert unchanged.json()["completed_at"] is None

    async def test_a_token_is_needed(self, client: AsyncClient):
        assert (await client.get(TASKS)).status_code == 401
        assert (await client.get(f"{TASKS}/totals")).status_code == 401
        assert (await client.post(TASKS, json={"name": "x"})).status_code == 401

    async def test_an_admin_follows_the_same_rule(
        self, client: AsyncClient, auth_headers: dict, admin_headers: dict
    ):
        task = await _create(client, auth_headers)
        assert (await client.get(f"{TASKS}/{task['id']}", headers=admin_headers)).status_code == 404

    async def test_the_assignee_can_see_change_and_complete_it(
        self, client: AsyncClient, auth_headers: dict, other_headers: dict, other_user
    ):
        task = await _create(client, auth_headers, assigned_to=other_user.id)
        one = f"{TASKS}/{task['id']}"
        assert (await client.get(one, headers=other_headers)).status_code == 200
        resp = await client.patch(one, json={"category": "email"}, headers=other_headers)
        assert resp.json()["category"] == "email"
        resp = await client.put(f"{one}/complete", headers=other_headers)
        assert resp.json()["completed_by"] == other_user.id

    async def test_handing_a_task_on_works_even_if_you_lose_sight_of_it(
        self, client: AsyncClient, auth_headers: dict, other_headers: dict, other_user, admin_user
    ):
        task = await _create(client, auth_headers, assigned_to=other_user.id)
        one = f"{TASKS}/{task['id']}"
        resp = await client.patch(one, json={"assigned_to": admin_user.id}, headers=other_headers)
        assert resp.status_code == 200
        assert resp.json()["assigned_to"] == admin_user.id
        assert (await client.get(one, headers=other_headers)).status_code == 404

    async def test_the_owner_comes_from_the_token(
        self, client: AsyncClient, auth_headers: dict, test_user, other_user
    ):
        task = await _create(
            client, auth_headers, user_id=other_user.id, completed_by=other_user.id,
            completed_at="2014-01-01T00:00:00Z", deleted_at="2014-01-01T00:00:00Z",
        )
        assert task["user_id"] == test_user.id
        assert task["completed_by"] is None
        assert task["completed_at"] is None
        assert task["deleted_at"] is None


class TestViews:
    """Rails: scopes :my and :assigned_by with :pending and :completed."""

    async def test_each_view_has_its_own_tasks(
        self, client: AsyncClient, auth_headers: dict, other_headers: dict, test_user, other_user
    ):
        await _create(client, auth_headers, "mine")
        await _create(client, auth_headers, "mine, said twice", assigned_to=test_user.id)
        await _create(client, auth_headers, "given away", assigned_to=other_user.id)
        await _create(client, other_headers, "given to me", assigned_to=test_user.id)
        done = await _create(client, auth_headers, "done")
        await client.put(f"{TASKS}/{done['id']}/complete", headers=auth_headers)

        mine = ["mine", "mine, said twice", "given to me"]
        assert await _names(client, auth_headers) == mine
        assert await _names(client, auth_headers, view="assigned") == ["given away"]
        assert await _names(client, auth_headers, view="completed") == ["done"]
        assert await _names(client, other_headers) == ["given away"]

    async def test_an_unknown_view_or_bucket_is_refused(self, client: AsyncClient, auth_headers: dict):
        for params in (
            {"view": "all"},
            {"bucket": "someday"},
            {"bucket": "completed_today"},
            {"view": "completed", "bucket": "due_today"},
        ):
            resp = await client.get(TASKS, params=params, headers=auth_headers)
            assert resp.status_code == 422, params

    async def test_search_takes_percent_literally(self, client: AsyncClient, auth_headers: dict):
        await _create(client, auth_headers, "Offer 10% off")
        await _create(client, auth_headers, "Send contract")
        assert await _names(client, auth_headers, q="%") == ["Offer 10% off"]
        assert await _names(client, auth_headers, q="CONTRACT") == ["Send contract"]

    async def test_pages(self, client: AsyncClient, auth_headers: dict):
        for n in range(3):
            await _create(client, auth_headers, f"task {n}")
        resp = await client.get(TASKS, params={"page": 2, "per_page": 2}, headers=auth_headers)
        assert [t["name"] for t in resp.json()["items"]] == ["task 2"]
        assert resp.json()["total"] == 3
        assert resp.json()["pages"] == 2


class TestDueDates:
    """Rails: Task#set_due_date, Task#computed_bucket and the due date scopes."""

    @pytest.mark.parametrize(
        "bucket, due",
        [
            ("overdue", "2013-12-31T00:00:00Z"),
            ("due_asap", None),
            ("due_today", "2014-01-01T00:00:00Z"),
            ("due_tomorrow", "2014-01-02T00:00:00Z"),
            ("due_this_week", "2014-01-05T23:59:59.999999Z"),
            ("due_next_week", "2014-01-12T23:59:59.999999Z"),
            ("due_later", "2114-01-01T00:00:00Z"),
        ],
    )
    async def test_a_bucket_sets_the_date_and_lists_the_task(
        self, client: AsyncClient, auth_headers: dict, clock, bucket, due
    ):
        task = await _create(client, auth_headers, bucket=bucket)
        assert task["due_at"] == due
        assert task["current_bucket"] == bucket
        for other in DUE:
            expected = ["Call back"] if other == bucket else []
            assert await _names(client, auth_headers, bucket=other) == expected

        resp = await client.get(f"{TASKS}/totals", headers=auth_headers)
        assert resp.json() == {
            "view": "pending", "all": 1, "buckets": {name: int(name == bucket) for name in DUE},
        }

    async def test_a_task_nobody_did_becomes_overdue(
        self, client: AsyncClient, auth_headers: dict, clock
    ):
        task = await _create(client, auth_headers, bucket="due_today")
        clock(WEDNESDAY + timedelta(days=1))
        resp = await client.get(f"{TASKS}/{task['id']}", headers=auth_headers)
        assert resp.json()["bucket"] == "due_today"
        assert resp.json()["current_bucket"] == "overdue"
        assert await _names(client, auth_headers, bucket="overdue") == ["Call back"]

    async def test_most_urgent_first(self, client: AsyncClient, auth_headers: dict, clock):
        for bucket in reversed(DUE):
            await _create(client, auth_headers, bucket, bucket=bucket)
        assert await _names(client, auth_headers) == DUE

    async def test_a_specific_time_is_stored_in_utc(
        self, client: AsyncClient, auth_headers: dict, clock
    ):
        task = await _create(
            client, auth_headers, bucket="specific_time", due_at="2014-01-02T01:30:00+05:00"
        )
        assert task["due_at"] == "2014-01-01T20:30:00Z"
        assert task["current_bucket"] == "due_today"
        task = await _create(
            client, auth_headers, bucket="specific_time", due_at="2014-01-02T01:30:00"
        )
        assert task["due_at"] == "2014-01-02T01:30:00Z"
        assert task["current_bucket"] == "due_tomorrow"

    @pytest.mark.parametrize(
        "fields",
        [
            {"bucket": "specific_time"},
            {"bucket": "due_today", "due_at": "2014-01-02T00:00:00Z"},
            {"bucket": "someday"},
            {"bucket": None},
            {"bucket": "specific_time", "due_at": "0001-01-01T00:00:00+05:00"},
            {"category": "fax"},
            {"name": ""},
            {"name": "x" * 256},
        ],
    )
    async def test_bad_input_is_refused(self, client: AsyncClient, auth_headers: dict, fields):
        resp = await client.post(TASKS, json={"name": "Call back", **fields}, headers=auth_headers)
        assert resp.status_code == 422, resp.text

    @pytest.mark.parametrize("day", range(1, 32))
    def test_every_moment_is_in_exactly_one_bucket(self, day):
        """Upstream's windows overlap on Sundays, Mondays and the first of a month."""
        now = at(2026, 3, day, 9, 30)
        for hours in range(-24 * 75, 24 * 30, 7):
            moment = now + timedelta(hours=hours)
            due = [n for n, w in due_windows(now).items() if models.task._inside(moment, w)]
            assert len(due) == 1, (now, moment, due)
            done = [n for n, w in completed_windows(now).items() if models.task._inside(moment, w)]
            assert len(done) == (moment >= at(2026, 2, 1)), (now, moment, done)

    def test_on_a_sunday_monday_is_tomorrow_and_not_next_week(self):
        sunday = at(2014, 1, 5, 12)
        windows = due_windows(sunday)
        assert windows["due_tomorrow"] == (at(2014, 1, 6), at(2014, 1, 7))
        assert windows["due_next_week"] == (at(2014, 1, 7), at(2014, 1, 13))

    def test_due_dates_over_a_month_end(self):
        assert due_date_for("due_tomorrow", at(2024, 2, 28, 23, 59)) == at(2024, 2, 29)
        assert due_date_for("due_later", at(2024, 2, 29)).year == 2124


class TestUpdate:
    async def test_renaming_leaves_the_date_alone(
        self, client: AsyncClient, auth_headers: dict, clock
    ):
        task = await _create(client, auth_headers, bucket="due_today")
        clock(WEDNESDAY + timedelta(days=3))
        resp = await client.patch(f"{TASKS}/{task['id']}", json={"name": "World"}, headers=auth_headers)
        assert resp.json()["name"] == "World"
        assert resp.json()["due_at"] == task["due_at"]

    async def test_a_new_bucket_sets_a_new_date(
        self, client: AsyncClient, auth_headers: dict, clock
    ):
        one = f"{TASKS}/{(await _create(client, auth_headers, bucket='due_tomorrow'))['id']}"

        async def patch(**fields):
            return await client.patch(one, json=fields, headers=auth_headers)

        assert (await patch(bucket="due_this_week")).json()["due_at"] == "2014-01-05T23:59:59.999999Z"

        # A date needs a bucket that takes one, and the other way round.
        assert (await patch(due_at="2020-03-20T00:00:00Z")).status_code == 422
        assert (await patch(bucket="specific_time")).status_code == 422
        resp = await patch(bucket="specific_time", due_at="2020-03-20T00:00:00Z")
        assert resp.json()["due_at"] == "2020-03-20T00:00:00Z"

        # Once it has a specific time, either half can be sent alone.
        assert (await patch(bucket="specific_time")).json()["due_at"] == "2020-03-20T00:00:00Z"
        assert (await patch(due_at="2020-03-21T00:00:00Z")).json()["due_at"] == "2020-03-21T00:00:00Z"
        assert (await patch(bucket="due_asap")).json()["due_at"] is None
        for field in ("name", "bucket", "due_at"):
            assert (await patch(**{field: None})).status_code == 422

    async def test_take_a_task_back(
        self, client: AsyncClient, auth_headers: dict, other_headers: dict, other_user
    ):
        task = await _create(client, auth_headers, assigned_to=other_user.id)
        resp = await client.patch(
            f"{TASKS}/{task['id']}", json={"assigned_to": None}, headers=auth_headers
        )
        assert resp.json()["assigned_to"] is None
        assert await _names(client, auth_headers) == ["Call back"]
        assert await _names(client, other_headers) == []

    async def test_an_unknown_assignee_is_refused(self, client: AsyncClient, auth_headers: dict):
        resp = await client.post(TASKS, json={"name": "x", "assigned_to": 777}, headers=auth_headers)
        assert resp.status_code == 422
        assert "assigned_to" in resp.json()["errors"]
        task = await _create(client, auth_headers)
        resp = await client.patch(
            f"{TASKS}/{task['id']}", json={"assigned_to": 777}, headers=auth_headers
        )
        assert resp.status_code == 422


class TestAbout:
    """A task can point at a record, if its author may see that record."""

    async def test_one_of_each_kind(self, client: AsyncClient, auth_headers: dict):
        records = {
            "Account": ("accounts", make_account_payload()),
            "Contact": ("contacts", make_contact_payload()),
            "Lead": ("leads", make_lead_payload()),
            "Opportunity": ("opportunities", make_opportunity_payload()),
        }
        for kind, (path, payload) in records.items():
            record = (await client.post(f"/api/v1/{path}", json=payload, headers=auth_headers)).json()
            await _create(client, auth_headers, kind, asset_type=kind, asset_id=record["id"])
        for kind in records:
            assert await _names(client, auth_headers, asset_type=kind, asset_id=1) == [kind]

    async def test_not_a_private_record_of_someone_else(
        self, client: AsyncClient, auth_headers: dict, other_headers: dict
    ):
        secret = await client.post(
            "/api/v1/accounts", json=make_account_payload(access="Private"), headers=auth_headers
        )
        about = {"asset_type": "Account", "asset_id": secret.json()["id"]}
        hidden = await client.post(TASKS, json={"name": "x", **about}, headers=other_headers)
        missing = await client.post(
            TASKS, json={"name": "x", "asset_type": "Account", "asset_id": 777}, headers=other_headers
        )
        assert hidden.status_code == missing.status_code == 404
        assert hidden.json() == missing.json()

        task = await _create(client, other_headers)
        resp = await client.patch(f"{TASKS}/{task['id']}", json=about, headers=other_headers)
        assert resp.status_code == 404

    async def test_type_and_id_go_together(self, client: AsyncClient, auth_headers: dict):
        for half in ({"asset_type": "Lead"}, {"asset_id": 1}, {"asset_type": "Campaign", "asset_id": 1}):
            resp = await client.post(TASKS, json={"name": "x", **half}, headers=auth_headers)
            assert resp.status_code == 422, half

        lead = (await client.post("/api/v1/leads", json=make_lead_payload(), headers=auth_headers)).json()
        task = await _create(client, auth_headers, asset_type="Lead", asset_id=lead["id"])
        one = f"{TASKS}/{task['id']}"
        resp = await client.patch(one, json={"asset_id": None}, headers=auth_headers)
        assert resp.status_code == 422
        resp = await client.patch(one, json={"asset_type": None, "asset_id": None}, headers=auth_headers)
        assert resp.json()["asset_type"] is None
        assert resp.json()["asset_id"] is None


class TestComplete:
    async def test_complete_and_reopen(
        self, client: AsyncClient, auth_headers: dict, test_user, clock
    ):
        task = await _create(
            client, auth_headers, bucket="specific_time", due_at="1992-10-10T00:00:00Z"
        )
        one = f"{TASKS}/{task['id']}"
        done = (await client.put(f"{one}/complete", headers=auth_headers)).json()
        assert done["completed_at"] == "2014-01-01T16:14:00Z"
        assert done["completed_by"] == test_user.id
        assert done["due_at"] == task["due_at"]
        assert done["current_bucket"] == "completed_today"

        resp = await client.patch(one, json={"bucket": "due_today"}, headers=auth_headers)
        assert resp.status_code == 422

        back = (await client.put(f"{one}/uncomplete", headers=auth_headers)).json()
        assert back["completed_at"] is None
        assert back["completed_by"] is None
        assert back["due_at"] == task["due_at"]
        assert back["current_bucket"] == "overdue"

    async def test_the_first_to_complete_it_stays(
        self, client: AsyncClient, auth_headers: dict, other_headers: dict, test_user, other_user, clock
    ):
        task = await _create(client, auth_headers, assigned_to=other_user.id)
        one = f"{TASKS}/{task['id']}"
        first = (await client.put(f"{one}/complete", headers=other_headers)).json()
        clock(WEDNESDAY + timedelta(hours=1))
        again = (await client.put(f"{one}/complete", headers=auth_headers)).json()
        assert again["completed_by"] == other_user.id
        assert again["completed_at"] == first["completed_at"]

    async def test_completed_tasks_by_when(
        self, client: AsyncClient, db_session, auth_headers: dict, test_user, clock
    ):
        """Wednesday 19 March 2014: every bucket has its own day."""
        clock(at(2014, 3, 19, 12))
        days = {
            "completed_today": at(2014, 3, 19, 8),
            "completed_yesterday": at(2014, 3, 18, 8),
            "completed_this_week": at(2014, 3, 17, 8),
            "completed_last_week": at(2014, 3, 12, 8),
            "completed_this_month": at(2014, 3, 2, 8),
            "completed_last_month": at(2014, 2, 1),
            "long ago": at(2013, 1, 1),
        }
        for name, when in reversed(days.items()):
            db_session.add(Task(name=name, user_id=test_user.id, bucket="due_asap", completed_at=when))
        await db_session.commit()

        assert await _names(client, auth_headers, view="completed") == list(days)
        for bucket in DONE:
            assert await _names(client, auth_headers, view="completed", bucket=bucket) == [bucket]
        resp = await client.get(f"{TASKS}/totals", params={"view": "completed"}, headers=auth_headers)
        assert resp.json() == {"view": "completed", "all": 7, "buckets": dict.fromkeys(DONE, 1)}


async def test_deleted_tasks_leave_the_lists_and_can_come_back(
    client: AsyncClient, auth_headers: dict
):
    task = await _create(client, auth_headers)
    one = f"{TASKS}/{task['id']}"
    assert (await client.put(f"{one}/restore", headers=auth_headers)).status_code == 404
    assert (await client.delete(one, headers=auth_headers)).status_code == 204
    assert (await client.get(one, headers=auth_headers)).status_code == 404
    assert await _names(client, auth_headers) == []
    assert (await client.get(f"{TASKS}/totals", headers=auth_headers)).json()["all"] == 0
    assert (await client.put(f"{one}/restore", headers=auth_headers)).json()["deleted_at"] is None
    assert await _names(client, auth_headers) == ["Call back"]


async def test_the_number_of_queries_does_not_grow(
    client: AsyncClient, test_engine, auth_headers: dict
):
    """Two statements for a page, one for all totals, and one to load the user."""
    for n in range(12):
        await _create(client, auth_headers, f"task {n}")
    with count_statements(test_engine) as statements:
        await client.get(TASKS, headers=auth_headers)
    assert len(statements) == 3
    with count_statements(test_engine) as statements:
        await client.get(f"{TASKS}/totals", headers=auth_headers)
    assert len(statements) == 2
