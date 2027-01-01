# schemas/task.py
# ---------------------------------------------------------------------------
# Pydantic v2 schemas for the Task module.
#
# Rails validations (app/models/polymorphic/task.rb) → Pydantic v2:
#   validates_presence_of :name               → min_length=1
#   validates_presence_of :calendar, if: ...  → due_at is required for "specific_time"
#   validate :specific_time                   → due_at is a datetime
#
# Rails permits user_id, completed_by, completed_at and deleted_at in the
# request. Here the first comes from the login token and the others change
# through their own routes.
# ---------------------------------------------------------------------------

from datetime import datetime, timezone
from typing import Annotated, Dict, List, Literal, Optional

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator

from .common import PatchModel

TASK_VIEWS = Literal["pending", "assigned", "completed"]

TASK_BUCKET_VALUES = Literal[
    "overdue", "due_asap", "due_today", "due_tomorrow", "due_this_week",
    "due_next_week", "due_later", "specific_time",
]

# Rails: Setting.unroll(:task_category)
TASK_CATEGORY_VALUES = Literal[
    "call", "email", "follow_up", "lunch", "meeting", "money", "presentation", "trip",
]

# Rails: the models with has_many :tasks, as: :asset. Campaigns are not ported.
TASK_ASSET_TYPES = Literal["Account", "Contact", "Lead", "Opportunity"]

# Buckets that take a date from the user. The others work out their own.
DATED_BUCKETS = ("specific_time", "overdue")


def to_utc(value: datetime) -> datetime:
    """Store UTC. A time without a zone is read as UTC."""
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    try:
        return value.astimezone(timezone.utc)
    except OverflowError:
        raise ValueError("is out of range")


UtcDatetime = Annotated[datetime, AfterValidator(to_utc)]
# The column is a 32-bit integer.
AssetId = Annotated[int, Field(ge=1, le=2**31 - 1)]


class TaskCreate(BaseModel):
    """
    Schema for POST /tasks.

    The bucket says when the task is due. "specific_time" needs `due_at` as
    well, and "overdue" can have it.
    """

    name: str = Field(..., min_length=1, max_length=255)
    # Rails: the first choice in the new task form
    bucket: TASK_BUCKET_VALUES = "due_asap"  # type: ignore[valid-type]
    due_at: Optional[UtcDatetime] = None
    category: Optional[TASK_CATEGORY_VALUES] = None  # type: ignore[valid-type]
    priority: Optional[str] = Field(None, max_length=32)
    background_info: Optional[str] = Field(None, max_length=255)
    assigned_to: Optional[int] = None
    asset_type: Optional[TASK_ASSET_TYPES] = Field(  # type: ignore[valid-type]
        None, description="What the task is about. Goes together with asset_id"
    )
    asset_id: Optional[AssetId] = None

    @model_validator(mode="after")
    def _check_pairs(self) -> "TaskCreate":
        if self.bucket == "specific_time" and self.due_at is None:
            raise ValueError("due_at is required when bucket is specific_time")
        if self.due_at is not None and self.bucket not in DATED_BUCKETS:
            raise ValueError("due_at only goes with the buckets specific_time and overdue")
        if (self.asset_type is None) != (self.asset_id is None):
            raise ValueError("asset_type and asset_id go together")
        return self


class TaskUpdate(PatchModel):
    """
    Schema for PATCH /tasks/{id}. Send null to clear a field.

    The rules about pairs of fields are checked in the router after the patch
    is applied, because the other half may already be stored.
    """

    not_nullable = frozenset({"name", "bucket", "due_at"})

    name: Optional[str] = Field(None, min_length=1, max_length=255)
    bucket: Optional[TASK_BUCKET_VALUES] = None  # type: ignore[valid-type]
    due_at: Optional[UtcDatetime] = None
    category: Optional[TASK_CATEGORY_VALUES] = None  # type: ignore[valid-type]
    priority: Optional[str] = Field(None, max_length=32)
    background_info: Optional[str] = Field(None, max_length=255)
    assigned_to: Optional[int] = None
    asset_type: Optional[TASK_ASSET_TYPES] = None  # type: ignore[valid-type]
    asset_id: Optional[AssetId] = None


class TaskResponse(BaseModel):
    """`bucket` is what was picked. `current_bucket` is where it is listed today."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    user_id: Optional[int] = None
    assigned_to: Optional[int] = None
    completed_by: Optional[int] = None
    name: str
    asset_type: Optional[str] = None
    asset_id: Optional[int] = None
    priority: Optional[str] = None
    category: Optional[str] = None
    bucket: Optional[str] = None
    current_bucket: Optional[str] = None
    due_at: Optional[UtcDatetime] = None
    completed_at: Optional[UtcDatetime] = None
    background_info: Optional[str] = None
    deleted_at: Optional[datetime] = None
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None


class TaskList(BaseModel):
    items: List[TaskResponse]
    total: int
    page: int
    per_page: int
    pages: int


class TaskTotals(BaseModel):
    """Rails: Task.totals(user, view), for the sidebar."""

    view: str
    all: int
    buckets: Dict[str, int]
