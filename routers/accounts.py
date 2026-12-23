# routers/accounts.py
# ---------------------------------------------------------------------------
# FastAPI router for Account CRUD.
# Rails source: app/controllers/entities/accounts_controller.rb
#
# Rails → FastAPI endpoint mapping:
#   GET    /accounts          → index  (paginated list, with search/filter)
#   GET    /accounts/:id      → show
#   POST   /accounts          → create
#   PATCH  /accounts/:id      → update
#   DELETE /accounts/:id      → destroy (soft-delete)
#   PUT    /accounts/:id/restore → restore (this port's own; no Rails route)
#
# Rails patterns preserved:
#   before_action :require_user         → JWT auth dependency
#   respond_with(@account)              → FastAPI response model
#   save_with_permissions               → access field + user_id set from JWT
#   account.destroy (deletes the row)  → soft_delete() sets deleted_at (this port's own)
#   will_paginate pagination            → page/per_page query params
#   ransack search                      → q= text search param
#   scope :text_search                  → Account.scope_text_search()
#   scope :created_by / :assigned_to   → filter query params
#   counter_cache for contacts/opps    → recounted whenever a link changes
# ---------------------------------------------------------------------------

import math
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from database import get_db
from models.account import Account, AccountContact
from models.contact import Contact
from schemas.account import (
    AccountCreate,
    AccountList,
    AccountResponse,
    AccountUpdate,
)
from .common import (
    DEFAULT_PER_PAGE,
    MAX_PER_PAGE,
    MAX_SEARCH_LENGTH,
    count_rows,
    ensure_users_exist,
    get_deleted_or_404,
    get_visible_or_404,
    live_and_visible,
    load_options,
    recount_accounts,
    require_visible,
    set_contact_account,
)
from .dependencies import get_current_user, UserContext

router = APIRouter(prefix="/accounts", tags=["accounts"])


# ---------------------------------------------------------------------------
# GET /accounts
# Rails: AccountsController#index
# ---------------------------------------------------------------------------
@router.get("", response_model=AccountList)
async def list_accounts(
    page: int = Query(default=1, ge=1, description="Page number (Rails: page_param)"),
    per_page: int = Query(default=DEFAULT_PER_PAGE, ge=1, le=MAX_PER_PAGE, description="Per page"),
    q: Optional[str] = Query(default=None, max_length=MAX_SEARCH_LENGTH, description="Text search on name (Rails: ransack)"),
    category: Optional[str] = Query(default=None, description="Filter by category"),
    assigned_to: Optional[int] = Query(default=None, description="Filter by assignee"),
    created_by: Optional[int] = Query(default=None, description="Filter by creator"),
    db: AsyncSession = Depends(get_db),
    current_user: UserContext = Depends(get_current_user),
):
    """
    Rails: AccountsController#index
    Paginated account list with optional text search and filters.

    Rails: @accounts = get_accounts(page: page_param, per_page: per_page_param)
    get_accounts is defined in EntitiesController and applies:
      - current_user visibility scoping
      - text search
      - pagination via will_paginate

    Every filter narrows the same query, so they combine.
    """
    # Rails: visibility scoping — "Public" OR owned/assigned to current_user,
    # and not soft-deleted (soft delete is this port's own).
    stmt = select(Account).where(live_and_visible(Account, current_user.user_id))

    # Rails: scope :text_search (ransack-powered)
    if q:
        stmt = stmt.where(Account.text_search_clause(q))

    # Rails: scope :created_by
    if created_by:
        stmt = stmt.where(Account.user_id == created_by)

    # Rails: scope :assigned_to
    if assigned_to:
        stmt = stmt.where(Account.assigned_to == assigned_to)

    # Rails: scope :by_category (sidebar filter)
    if category:
        stmt = stmt.where(Account.category == category)

    # Count total for pagination (Rails: @accounts.total_entries)
    total = await count_rows(db, stmt)

    # Paginate (Rails: .paginate(page: n, per_page: m)). The id tiebreaker keeps rows with the
    # same name in a fixed order, so a row cannot repeat or vanish across pages.
    stmt = (
        stmt.order_by(Account.name, Account.id)
        .offset((page - 1) * per_page)
        .limit(per_page)
        .options(*load_options(Account, current_user.user_id))
    )
    accounts = (await db.execute(stmt)).scalars().all()

    return AccountList(
        items=[AccountResponse.model_validate(a) for a in accounts],
        total=total,
        page=page,
        per_page=per_page,
        pages=math.ceil(total / per_page) if total else 0,
    )


# ---------------------------------------------------------------------------
# GET /accounts/:id
# Rails: AccountsController#show
# ---------------------------------------------------------------------------
@router.get("/{account_id}", response_model=AccountResponse)
async def get_account(
    account_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: UserContext = Depends(get_current_user),
):
    """
    Rails: AccountsController#show
    Rails: respond_with(@account) — returns the account with the contacts and
    opportunities the current user is allowed to see.
    """
    account = await get_visible_or_404(db, Account, account_id, current_user)
    return AccountResponse.model_validate(account)


# ---------------------------------------------------------------------------
# POST /accounts
# Rails: AccountsController#create
# ---------------------------------------------------------------------------
@router.post("", response_model=AccountResponse, status_code=status.HTTP_201_CREATED)
async def create_account(
    payload: AccountCreate,
    db: AsyncSession = Depends(get_db),
    current_user: UserContext = Depends(get_current_user),
):
    """
    Rails: AccountsController#create
    Rails: @account.save_with_permissions(params.permit!) sets access + user_id.
    """
    await ensure_users_exist(db, assigned_to=payload.assigned_to)

    # Rails: @account.attributes = { user: current_user, access: Setting.default_access }
    account = Account(**payload.model_dump(), user_id=current_user.user_id)
    db.add(account)

    # The after_insert hook stores the creator in subscribed_users.
    await db.commit()
    account = await get_visible_or_404(db, Account, account.id, current_user)
    return AccountResponse.model_validate(account)


# ---------------------------------------------------------------------------
# PATCH /accounts/:id
# Rails: AccountsController#update
# ---------------------------------------------------------------------------
@router.patch("/{account_id}", response_model=AccountResponse)
async def update_account(
    account_id: int,
    payload: AccountUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: UserContext = Depends(get_current_user),
):
    """
    Rails: AccountsController#update
    Rails: @account.update_with_permissions(params.permit!)
    """
    account = await get_visible_or_404(db, Account, account_id, current_user)

    # PATCH semantics: only the fields that were sent. A field sent as null
    # is cleared (see schemas/common.py:PatchModel).
    update_data = payload.model_dump(exclude_unset=True)
    await ensure_users_exist(db, assigned_to=update_data.get("assigned_to"))
    for field, value in update_data.items():
        setattr(account, field, value)

    await db.commit()
    account = await get_visible_or_404(db, Account, account_id, current_user)
    return AccountResponse.model_validate(account)


# ---------------------------------------------------------------------------
# DELETE /accounts/:id (soft delete)
# Rails: AccountsController#destroy (deletes the row; this port soft-deletes)
# ---------------------------------------------------------------------------
@router.delete("/{account_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_account(
    account_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: UserContext = Depends(get_current_user),
):
    """
    Rails: AccountsController#destroy
    Sets deleted_at instead of deleting the row. Upstream deletes the row.
    Links to contacts and opportunities are kept, so restoring the account
    brings them back.
    """
    account = await get_visible_or_404(db, Account, account_id, current_user)
    account.soft_delete()
    await db.commit()


# ---------------------------------------------------------------------------
# PUT /accounts/:id/restore
# No Rails equivalent: upstream deletes the row and cannot restore it.
# ---------------------------------------------------------------------------
@router.put("/{account_id}/restore", response_model=AccountResponse)
async def restore_account(
    account_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: UserContext = Depends(get_current_user),
):
    """
    This port's own. Upstream has no restore.
    Clears deleted_at to un-delete a soft-deleted account. Only someone who
    could see the account before it was deleted can restore it.
    """
    account = await get_deleted_or_404(db, Account, account_id, current_user)
    account.restore()
    await db.commit()
    account = await get_visible_or_404(db, Account, account_id, current_user)
    return AccountResponse.model_validate(account)


# ---------------------------------------------------------------------------
# POST /accounts/:id/contacts/:contact_id
# Rails: AccountContact join — created when a contact is linked to an account.
# ---------------------------------------------------------------------------
@router.post("/{account_id}/contacts/{contact_id}", status_code=status.HTTP_201_CREATED)
async def link_contact(
    account_id: int,
    contact_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: UserContext = Depends(get_current_user),
):
    """
    Rails: contact.account = account
    Links an existing Contact to an Account. Both must be visible to the
    caller. A contact belongs to one account (Rails: has_one :account), so
    linking it here moves it out of any account it was in before.
    """
    await require_visible(db, Account, account_id, current_user)
    await require_visible(db, Contact, contact_id, current_user)

    existing = await db.execute(
        select(AccountContact.id).where(
            AccountContact.account_id == account_id,
            AccountContact.contact_id == contact_id,
            AccountContact.deleted_at.is_(None),
        )
    )
    if existing.scalar_one_or_none() is not None:
        raise HTTPException(status_code=409, detail="Contact already linked to this account")

    await set_contact_account(db, contact_id, account_id)
    await db.commit()
    return {"account_id": account_id, "contact_id": contact_id, "linked": True}


# ---------------------------------------------------------------------------
# DELETE /accounts/:id/contacts/:contact_id
# Rails: account.contacts.delete(contact) → removes join record
# ---------------------------------------------------------------------------
@router.delete("/{account_id}/contacts/{contact_id}", status_code=status.HTTP_204_NO_CONTENT)
async def unlink_contact(
    account_id: int,
    contact_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: UserContext = Depends(get_current_user),
):
    """
    Rails: account.contacts.delete(contact) — removes the AccountContact join.

    The first version had no access check here, and the removal itself never
    ran: it built `db.delete(...)` without awaiting it, then lowered the
    counter anyway.
    """
    await require_visible(db, Account, account_id, current_user)

    link = (
        await db.execute(
            select(AccountContact).where(
                AccountContact.account_id == account_id,
                AccountContact.contact_id == contact_id,
                AccountContact.deleted_at.is_(None),
            )
        )
    ).scalar_one_or_none()
    if link is None:
        raise HTTPException(status_code=404, detail="Contact link not found")

    await db.delete(link)
    await recount_accounts(db, [account_id])
    await db.commit()
