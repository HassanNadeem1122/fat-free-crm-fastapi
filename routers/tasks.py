# routers/tasks.py
# ---------------------------------------------------------------------------
# FastAPI router for tasks.
# Rails source: app/controllers/tasks_controller.rb
#
# Rails → FastAPI endpoint mapping:
#   GET    /tasks?view=         → index  (one list with pages; ?bucket= gives one group)
#   update_sidebar              → GET /tasks/totals
#   GET    /tasks/:id           → show
#   POST   /tasks               → create
#   PATCH  /tasks/:id           → update
#   DELETE /tasks/:id           → destroy (soft-delete)
#   PUT    /tasks/:id/complete  → complete
#   PUT    /tasks/:id/uncomplete → uncomplete
#   PUT    /tasks/:id/restore   → this port's own
#
# Rails: Task.tracked_by(current_user).find(params[:id]) → get_visible_or_404
#
# Not ported: versions, filter (it stores the sidebar in the session),
# comments and the xls, csv and xml exports.
# ---------------------------------------------------------------------------

import math
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from database import get_db, utcnow
from models.task import Task, due_date_for
from schemas.task import (
    DATED_BUCKETS,
    TASK_ASSET_TYPES,
    TASK_VIEWS,
    AssetId,
    TaskCreate,
    TaskList,
    TaskResponse,
    TaskTotals,
    TaskUpdate,
)

from .common import (
    DEFAULT_PER_PAGE,
    ENTITIES,
    MAX_PER_PAGE,
    MAX_SEARCH_LENGTH,
    count_rows,
    ensure_users_exist,
    get_deleted_or_404,
    get_visible_or_404,
    live_and_visible,
    require_visible,
)
from .dependencies import UserContext, get_current_user

router = APIRouter(prefix="/tasks", tags=["tasks"])

ASSET_MODELS = {model.__name__: model for model in ENTITIES}


def _invalid(field: str, message: str) -> HTTPException:
    return HTTPException(status_code=422, detail={"errors": {field: [message]}})


async def _saved(db: AsyncSession, task: Task) -> TaskResponse:
    """
    Commit and answer with the task as stored. It is not looked up again with
    the access rule: whoever hands a task on may not see it afterwards, and
    their request still worked.
    """
    await db.commit()
    await db.refresh(task)
    return TaskResponse.model_validate(task)


# ---------------------------------------------------------------------------
# GET /tasks
# Rails: TasksController#index, Task.find_all_grouped(current_user, @view)
# ---------------------------------------------------------------------------
@router.get("", response_model=TaskList)
async def list_tasks(
    view: TASK_VIEWS = Query(  # type: ignore[valid-type]
        default="pending",
        description="pending: for you to do. assigned: you gave it to someone. completed: you did it",
    ),
    bucket: Optional[str] = Query(
        default=None, description="Only one group, by its name in /tasks/totals"
    ),
    q: Optional[str] = Query(default=None, max_length=MAX_SEARCH_LENGTH, description="Search in the name"),
    asset_type: Optional[TASK_ASSET_TYPES] = Query(default=None),  # type: ignore[valid-type]
    asset_id: Optional[AssetId] = Query(default=None),
    page: int = Query(default=1, ge=1),
    per_page: int = Query(default=DEFAULT_PER_PAGE, ge=1, le=MAX_PER_PAGE),
    db: AsyncSession = Depends(get_db),
    current_user: UserContext = Depends(get_current_user),
):
    """
    Your tasks, most urgent first. Upstream returns every task in groups.
    Here it is one list with pages, and `current_bucket` names the group.
    """
    now = utcnow()
    stmt = select(Task).where(
        live_and_visible(Task, current_user.user_id),
        Task.view_clause(view, current_user.user_id),
    )
    if bucket is not None:
        clauses = Task.bucket_clauses(view, now)
        if bucket not in clauses:
            raise _invalid("bucket", f"is not one of {', '.join(clauses)}")
        stmt = stmt.where(clauses[bucket])
    if q:
        stmt = stmt.where(Task.text_search_clause(q))
    if asset_type is not None:
        stmt = stmt.where(Task.asset_type == asset_type)
    if asset_id is not None:
        stmt = stmt.where(Task.asset_id == asset_id)

    total = await count_rows(db, stmt)
    stmt = stmt.order_by(*Task.view_order(view, now)).offset((page - 1) * per_page).limit(per_page)
    tasks = (await db.execute(stmt)).scalars().all()
    return TaskList(
        items=[TaskResponse.model_validate(task) for task in tasks],
        total=total,
        page=page,
        per_page=per_page,
        pages=math.ceil(total / per_page) if total else 0,
    )


# ---------------------------------------------------------------------------
# GET /tasks/totals
# Rails: Task.totals(current_user, @view). Declared before /{task_id}.
# ---------------------------------------------------------------------------
@router.get("/totals", response_model=TaskTotals)
async def task_totals(
    view: TASK_VIEWS = Query(default="pending"),  # type: ignore[valid-type]
    db: AsyncSession = Depends(get_db),
    current_user: UserContext = Depends(get_current_user),
):
    """
    How many tasks are in each group. Upstream runs one query per group, this
    runs one for all of them. `all` also counts what is in no group, such as
    a task completed a year ago.
    """
    clauses = Task.bucket_clauses(view, utcnow())
    counts = [func.count(case((clause, 1))) for clause in clauses.values()]
    row = (
        await db.execute(
            select(func.count(), *counts).select_from(Task).where(
                live_and_visible(Task, current_user.user_id),
                Task.view_clause(view, current_user.user_id),
            )
        )
    ).one()
    return TaskTotals(view=view, all=row[0], buckets=dict(zip(clauses, row[1:])))


# ---------------------------------------------------------------------------
# GET /tasks/:id
# ---------------------------------------------------------------------------
@router.get("/{task_id}", response_model=TaskResponse)
async def get_task(
    task_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: UserContext = Depends(get_current_user),
):
    """Rails: TasksController#show"""
    return TaskResponse.model_validate(await get_visible_or_404(db, Task, task_id, current_user))


# ---------------------------------------------------------------------------
# POST /tasks
# ---------------------------------------------------------------------------
@router.post("", response_model=TaskResponse, status_code=status.HTTP_201_CREATED)
async def create_task(
    payload: TaskCreate,
    db: AsyncSession = Depends(get_db),
    current_user: UserContext = Depends(get_current_user),
):
    """
    Rails: TasksController#create. The record the task is about has to be one
    you can see, as in TasksController#new.
    """
    await ensure_users_exist(db, assigned_to=payload.assigned_to)
    if payload.asset_type is not None:
        await require_visible(db, ASSET_MODELS[payload.asset_type], payload.asset_id, current_user)

    data = payload.model_dump()
    data["due_at"] = due_date_for(payload.bucket, utcnow(), payload.due_at)
    task = Task(**data, user_id=current_user.user_id)
    db.add(task)
    return await _saved(db, task)


# ---------------------------------------------------------------------------
# PATCH /tasks/:id
# ---------------------------------------------------------------------------
@router.patch("/{task_id}", response_model=TaskResponse)
async def update_task(
    task_id: int,
    payload: TaskUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: UserContext = Depends(get_current_user),
):
    """
    Rails: TasksController#update.

    Rails works the due date out again on every save, because its form always
    sends the bucket. Here it changes only when the request has a bucket or a
    due_at, so renaming a task leaves its date alone.
    """
    task = await get_visible_or_404(db, Task, task_id, current_user)
    data = payload.model_dump(exclude_unset=True)
    await ensure_users_exist(db, assigned_to=data.get("assigned_to"))

    if "asset_type" in data or "asset_id" in data:
        asset_type = data.get("asset_type", task.asset_type)
        asset_id = data.get("asset_id", task.asset_id)
        if (asset_type is None) != (asset_id is None):
            raise _invalid("base", "asset_type and asset_id go together")
        if asset_type is not None:
            await require_visible(db, ASSET_MODELS[asset_type], asset_id, current_user)

    if "bucket" in data or "due_at" in data:
        # Rails: before_update :set_due_date, unless: :completed?
        if task.is_completed:
            raise _invalid("base", "reopen the task before you change when it is due")
        bucket = data.get("bucket", task.bucket)
        due_at = data.get("due_at")
        if due_at is not None and bucket not in DATED_BUCKETS:
            raise _invalid("due_at", "only goes with the buckets specific_time and overdue")
        if due_at is None and bucket == "specific_time":
            if task.bucket != "specific_time":
                raise _invalid("due_at", "is required when bucket is specific_time")
            due_at = task.due_at
        data["due_at"] = due_date_for(bucket, utcnow(), due_at)

    for field, value in data.items():
        setattr(task, field, value)
    return await _saved(db, task)


# ---------------------------------------------------------------------------
# DELETE /tasks/:id (soft-delete)
# ---------------------------------------------------------------------------
@router.delete("/{task_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_task(
    task_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: UserContext = Depends(get_current_user),
):
    """Rails: TasksController#destroy deletes the row. Here it sets deleted_at."""
    task = await get_visible_or_404(db, Task, task_id, current_user)
    task.soft_delete()
    await db.commit()


# ---------------------------------------------------------------------------
# PUT /tasks/:id/restore
# ---------------------------------------------------------------------------
@router.put("/{task_id}/restore", response_model=TaskResponse)
async def restore_task(
    task_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: UserContext = Depends(get_current_user),
):
    """This port's own. Upstream has no restore."""
    task = await get_deleted_or_404(db, Task, task_id, current_user)
    task.restore()
    return await _saved(db, task)


# ---------------------------------------------------------------------------
# PUT /tasks/:id/complete and /tasks/:id/uncomplete
# ---------------------------------------------------------------------------
@router.put("/{task_id}/complete", response_model=TaskResponse)
async def complete_task(
    task_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: UserContext = Depends(get_current_user),
):
    """
    Rails: TasksController#complete. Completing a task twice keeps the first
    time and person. Upstream writes over them.
    """
    task = await get_visible_or_404(db, Task, task_id, current_user)
    if not task.is_completed:
        task.complete(current_user.user_id)
    return await _saved(db, task)


@router.put("/{task_id}/uncomplete", response_model=TaskResponse)
async def uncomplete_task(
    task_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: UserContext = Depends(get_current_user),
):
    """
    Rails: TasksController#uncomplete. The task keeps its due date. Upstream
    works it out again from the bucket, and its validation refuses to reopen
    a "specific_time" task.
    """
    task = await get_visible_or_404(db, Task, task_id, current_user)
    task.reopen()
    return await _saved(db, task)
