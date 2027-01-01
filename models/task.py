# models/task.py
# ---------------------------------------------------------------------------
# Rails source: app/models/polymorphic/task.rb
# Schema source: db/schema.rb (create_table "tasks")
#
# Rails → SQLAlchemy pattern map:
#   belongs_to :user / :assignee / :completor → nullable FKs to users
#   belongs_to :asset, polymorphic: true      → asset_type + asset_id, no FK
#   scope :my / :assigned_by                  → view_clause("pending" / "assigned")
#   scope :overdue, :due_today, ...           → due_windows() + due_clause()
#   scope :completed_today, ...               → completed_windows() + completed_clause()
#   scope :text_search                        → text_search_clause()
#   before_create/update :set_due_date        → due_date_for()
#   Task#computed_bucket                      → current_bucket property
#   deleted_at (column unused upstream)       → soft delete, this port's own
#
# Days and weeks are in UTC. Upstream uses the time zone of the Rails app.
# A week starts on Monday, as in Rails.
#
# Not ported: emails, comments, custom fields and the assignment email.
# ---------------------------------------------------------------------------

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from enum import Enum
from typing import Optional

from sqlalchemy import DateTime, ForeignKey, Index, Integer, String, Text, and_, case, func, or_
from sqlalchemy.orm import Mapped, mapped_column

from database import LIKE_ESCAPE, Base, BigIntPK, like_contains, utcnow


class TaskBucket(str, Enum):
    """
    When a task is due, as the user picks it.
    Rails: Setting.task_bucket, plus "specific_time" from TasksController#new.
    """
    OVERDUE = "overdue"
    DUE_ASAP = "due_asap"
    DUE_TODAY = "due_today"
    DUE_TOMORROW = "due_tomorrow"
    DUE_THIS_WEEK = "due_this_week"
    DUE_NEXT_WEEK = "due_next_week"
    DUE_LATER = "due_later"
    SPECIFIC_TIME = "specific_time"


Window = tuple[Optional[datetime], Optional[datetime]]


def as_utc(value: datetime) -> datetime:
    """SQLite gives times back without a zone. Everything stored is UTC."""
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _midnight(now: datetime) -> datetime:
    return as_utc(now).replace(hour=0, minute=0, second=0, microsecond=0)


def _week_start(now: datetime) -> datetime:
    midnight = _midnight(now)
    return midnight - timedelta(days=midnight.weekday())


def due_windows(now: datetime) -> dict[str, Window]:
    """
    Rails: scopes :overdue to :due_later. From (included) and to (excluded).

    Upstream's windows overlap in two places. On a Sunday a task for Monday
    is under both "tomorrow" and "next week", and the Monday after next week
    counts as next week although Task#computed_bucket says "later". Here each
    due date is in one bucket.
    """
    today = _midnight(now)
    tomorrow = today + timedelta(days=1)
    day_after = today + timedelta(days=2)
    next_week = _week_start(now) + timedelta(days=7)
    later = next_week + timedelta(days=7)
    return {
        "overdue": (None, today),
        "due_today": (today, tomorrow),
        "due_tomorrow": (tomorrow, day_after),
        "due_this_week": (day_after, next_week),
        "due_next_week": (max(day_after, next_week), later),
        "due_later": (later, None),
    }


def completed_windows(now: datetime) -> dict[str, Window]:
    """
    Rails: scopes :completed_today to :completed_last_month.

    Each one ends where the one before it starts, so a task is in one bucket.
    Upstream's overlap on a Monday and at the start of a month.
    """
    today = _midnight(now)
    week = _week_start(now)
    month = today.replace(day=1)
    starts = {
        "completed_today": today,
        "completed_yesterday": today - timedelta(days=1),
        "completed_this_week": week,
        "completed_last_week": week - timedelta(days=7),
        "completed_this_month": month,
        "completed_last_month": (month - timedelta(days=1)).replace(day=1),
    }
    windows: dict[str, Window] = {}
    end: Optional[datetime] = None
    for name, start in starts.items():
        windows[name] = (start, end)
        end = start if end is None else min(start, end)
    return windows


def _inside(value: datetime, window: Window) -> bool:
    start, end = window
    return (start is None or value >= start) and (end is None or value < end)


def _between(column, window: Window):
    start, end = window
    bounds = []
    if start is not None:
        bounds.append(column >= start)
    if end is not None:
        bounds.append(column < end)
    return and_(*bounds)


def due_date_for(
    bucket: str, now: datetime, due_at: Optional[datetime] = None
) -> Optional[datetime]:
    """
    Rails: Task#set_due_date. The due date that goes with a bucket.

    `due_at` is the date the user picked. Only "specific_time" and "overdue"
    look at it.
    """
    today = _midnight(now)
    end_of_week = _week_start(now) + timedelta(days=7) - timedelta(microseconds=1)
    return {
        "overdue": due_at or today - timedelta(days=1),
        "due_asap": None,
        "due_today": today,
        "due_tomorrow": today + timedelta(days=1),
        "due_this_week": end_of_week,
        "due_next_week": end_of_week + timedelta(days=7),
        # The next 29 February this fails on is in 2400.
        "due_later": today.replace(year=today.year + 100),
        "specific_time": due_at,
    }[bucket]


class Task(Base):
    """
    Something to do, for yourself or for the person it is assigned to. It can
    point at an account, contact, lead or opportunity.

    A task has no `access` column. Only its creator and its assignee see it
    (Rails: scope :tracked_by).
    """

    __tablename__ = "tasks"
    __table_args__ = (Index("ix_tasks_asset", "asset_type", "asset_id"),)

    id: Mapped[int] = mapped_column(BigIntPK, primary_key=True, autoincrement=True)

    user_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"), index=True
    )
    assigned_to: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"), index=True
    )
    completed_by: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="SET NULL")
    )

    name: Mapped[str] = mapped_column(String(255), nullable=False, default="")

    # Rails: belongs_to :asset, polymorphic: true
    asset_type: Mapped[Optional[str]] = mapped_column(String(255))
    asset_id: Mapped[Optional[int]] = mapped_column(Integer)

    priority: Mapped[Optional[str]] = mapped_column(String(32))
    category: Mapped[Optional[str]] = mapped_column(String(32))
    bucket: Mapped[Optional[str]] = mapped_column(String(32))

    due_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))

    background_info: Mapped[Optional[str]] = mapped_column(String(255))

    # Column from upstream's schema. Nothing here reads it.
    subscribed_users: Mapped[Optional[str]] = mapped_column(Text)

    deleted_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    # =========================================================================
    # Business logic
    # =========================================================================

    @property
    def is_completed(self) -> bool:
        """Rails: Task#completed?"""
        return self.completed_at is not None

    @property
    def current_bucket(self) -> Optional[str]:
        """
        Rails: Task#computed_bucket. The bucket the task is listed in today.

        `bucket` is what the user picked, so a task picked as "due_today"
        last week is "overdue" here. Upstream answers this only for
        "specific_time" and gives the stored bucket otherwise.
        """
        if self.completed_at is not None:
            value, windows = self.completed_at, completed_windows(utcnow())
        elif self.due_at is not None:
            value, windows = self.due_at, due_windows(utcnow())
        else:
            return self.bucket if self.bucket in ("due_asap", "due_later") else None
        value = as_utc(value)
        return next((name for name, window in windows.items() if _inside(value, window)), None)

    def complete(self, user_id: int) -> None:
        """Rails: @task.update(completed_at: Time.now, completed_by: current_user.id)"""
        self.completed_at = utcnow()
        self.completed_by = user_id

    def reopen(self) -> None:
        """Rails: @task.update(completed_at: nil, completed_by: nil)"""
        self.completed_at = None
        self.completed_by = None

    def soft_delete(self) -> None:
        """Rails: task.destroy removes the row. Here it sets deleted_at."""
        self.deleted_at = utcnow()

    def restore(self) -> None:
        """Clears deleted_at. This port's own: upstream has no restore."""
        self.deleted_at = None

    # =========================================================================
    # Scope equivalents, as bare conditions so they combine
    # =========================================================================

    @classmethod
    def view_clause(cls, view: str, user_id: int):
        """
        Rails: Task.find_all_grouped(user, view).
          pending   → my(user).pending        what this user has to do
          completed → my(user).completed      what of that is done
          assigned  → assigned_by(user).pending  what others do for this user
        """
        if view == "assigned":
            return and_(
                cls.user_id == user_id,
                cls.assigned_to.is_not(None),
                cls.assigned_to != user_id,
                cls.completed_at.is_(None),
            )
        mine = or_(
            and_(cls.user_id == user_id, cls.assigned_to.is_(None)),
            cls.assigned_to == user_id,
        )
        done = cls.completed_at.is_not(None) if view == "completed" else cls.completed_at.is_(None)
        return and_(mine, done)

    @classmethod
    def due_clauses(cls, now: datetime) -> dict:
        """One condition per bucket of open tasks, in the order they are shown."""
        windows = due_windows(now)
        clauses = {name: _between(cls.due_at, window) for name, window in windows.items()}
        # These two can have no date at all.
        asap = and_(cls.due_at.is_(None), cls.bucket == "due_asap")
        clauses["due_later"] = or_(
            clauses["due_later"], and_(cls.due_at.is_(None), cls.bucket == "due_later")
        )
        return {"overdue": clauses.pop("overdue"), "due_asap": asap, **clauses}

    @classmethod
    def completed_clauses(cls, now: datetime) -> dict:
        """One condition per bucket of completed tasks."""
        return {
            name: _between(cls.completed_at, window)
            for name, window in completed_windows(now).items()
        }

    @classmethod
    def bucket_clauses(cls, view: str, now: datetime) -> dict:
        return cls.completed_clauses(now) if view == "completed" else cls.due_clauses(now)

    @classmethod
    def view_order(cls, view: str, now: datetime) -> tuple:
        """Most urgent first. Completed tasks: latest first."""
        if view == "completed":
            return (cls.completed_at.desc(), cls.id.desc())
        ranks = [(clause, rank) for rank, clause in enumerate(cls.due_clauses(now).values())]
        return (case(*ranks, else_=len(ranks)), cls.due_at, cls.id)

    @classmethod
    def text_search_clause(cls, query: str):
        """Rails: scope :text_search. % and _ are literal."""
        return cls.name.ilike(like_contains(query), escape=LIKE_ESCAPE)

    def __repr__(self) -> str:
        return f"<Task id={self.id} name={self.name!r} bucket={self.bucket!r}>"
