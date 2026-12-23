# routers/contacts.py
# ---------------------------------------------------------------------------
# FastAPI router for Contact CRUD.
# Rails source: app/controllers/entities/contacts_controller.rb
#
# Rails → FastAPI endpoint mapping:
#   GET    /contacts            → index  (paginated + search)
#   GET    /contacts/:id        → show
#   GET    /contacts/:id/vcard  → show, format.vcf
#   POST   /contacts            → create (with nested address + account link)
#   PATCH  /contacts/:id        → update
#   DELETE /contacts/:id        → destroy (soft-delete)
#   PUT    /contacts/:id/restore → restore
#   GET    /contacts/:id/opportunities → related opportunities
#
# Rails patterns preserved:
#   before_action :get_accounts, only: %i[new create edit update]
#     → accounts available via GET /accounts (separate call in SPA context)
#   respond_with @contact, format: :vcf
#     → GET /contacts/:id/vcard endpoint
#   params[:related] — create contact pre-linked to a lead
#     → related_to_lead_id query param on create
#   save_with_permissions — sets access + user_id
#     → applied in create/update
#   Contact.text_search — Arel name search
#     → q= query param
#
# Not ported: the activity timeline shown on the Rails contact page.
# ---------------------------------------------------------------------------

import math
from typing import Optional

from fastapi import APIRouter, Depends, Query, Response, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from database import get_db
from models.account import Account, AccountContact
from models.contact import Contact
from models.lead import Lead
from schemas.contact import (
    ContactCreate,
    ContactList,
    ContactOpportunities,
    ContactResponse,
    ContactUpdate,
)
from .common import (
    DEFAULT_PER_PAGE,
    MAX_PER_PAGE,
    MAX_SEARCH_LENGTH,
    build_vcard,
    count_rows,
    ensure_users_exist,
    get_deleted_or_404,
    get_visible_or_404,
    linked_account_ids,
    live_and_visible,
    load_options,
    recount_accounts,
    replace_business_address,
    require_visible,
    set_contact_account,
    vcard_escape,
    vcard_filename_header,
)
from .dependencies import get_current_user, UserContext

router = APIRouter(prefix="/contacts", tags=["contacts"])


# ---------------------------------------------------------------------------
# GET /contacts
# Rails: ContactsController#index
# ---------------------------------------------------------------------------
@router.get("", response_model=ContactList)
async def list_contacts(
    page: int = Query(default=1, ge=1),
    per_page: int = Query(default=DEFAULT_PER_PAGE, ge=1, le=MAX_PER_PAGE),
    q: Optional[str] = Query(default=None, max_length=MAX_SEARCH_LENGTH, description="Text search on first and last name"),
    source: Optional[str] = Query(default=None),
    assigned_to: Optional[int] = Query(default=None),
    created_by: Optional[int] = Query(default=None),
    account_id: Optional[int] = Query(default=None, description="Filter by account"),
    do_not_call: Optional[bool] = Query(default=None, description="Filter do_not_call flag"),
    db: AsyncSession = Depends(get_db),
    current_user: UserContext = Depends(get_current_user),
):
    """
    Rails: ContactsController#index
    Paginated list of contacts with filtering.

    Rails: @contacts = get_contacts(page: page_param, per_page: per_page_param)
    get_contacts is defined in EntitiesController with visibility scoping.
    """
    # Rails: visibility scoping (access = Public OR owned/assigned), not deleted
    stmt = select(Contact).where(live_and_visible(Contact, current_user.user_id))

    if q:
        # Rails: scope :text_search — searches first+last name in any order
        stmt = stmt.where(Contact.text_search_clause(q))
    if source:
        stmt = stmt.where(Contact.source == source)
    if assigned_to:
        stmt = stmt.where(Contact.assigned_to == assigned_to)
    if created_by:
        stmt = stmt.where(Contact.user_id == created_by)
    if do_not_call is not None:
        stmt = stmt.where(Contact.do_not_call == do_not_call)
    if account_id:
        # Contacts of one account, and only if the caller may see that account.
        stmt = stmt.where(
            Contact.id.in_(
                select(AccountContact.contact_id)
                .join(Account, Account.id == AccountContact.account_id)
                .where(
                    AccountContact.account_id == account_id,
                    AccountContact.deleted_at.is_(None),
                    live_and_visible(Account, current_user.user_id),
                )
            )
        )

    total = await count_rows(db, stmt)

    # Paginate + sort (Rails: .order("last_name, first_name")); id breaks ties.
    stmt = (
        stmt.order_by(Contact.last_name, Contact.first_name, Contact.id)
        .offset((page - 1) * per_page)
        .limit(per_page)
        .options(*load_options(Contact, current_user.user_id))
    )
    contacts = (await db.execute(stmt)).scalars().all()

    return ContactList(
        items=[ContactResponse.model_validate(c) for c in contacts],
        total=total,
        page=page,
        per_page=per_page,
        pages=math.ceil(total / per_page) if total else 0,
    )


# ---------------------------------------------------------------------------
# GET /contacts/:id
# Rails: ContactsController#show
# ---------------------------------------------------------------------------
@router.get("/{contact_id}", response_model=ContactResponse)
async def get_contact(
    contact_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: UserContext = Depends(get_current_user),
):
    """Rails: ContactsController#show"""
    contact = await get_visible_or_404(db, Contact, contact_id, current_user)
    return ContactResponse.model_validate(contact)


# ---------------------------------------------------------------------------
# GET /contacts/:id/vcard
# Rails: format.vcf { send_data helpers.vcard_for(@contact) }
# ---------------------------------------------------------------------------
@router.get("/{contact_id}/vcard")
async def export_vcard(
    contact_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: UserContext = Depends(get_current_user),
):
    """
    Rails: respond_with(@contact) { format.vcf { send_data vcard_for(@contact) } }
    Returns basic vCard 3.0 format for contact export.
    """
    contact = await get_visible_or_404(db, Contact, contact_id, current_user)
    return Response(
        content=_build_vcard(contact),
        media_type="text/x-vcard",
        headers={"Content-Disposition": vcard_filename_header(contact.full_name)},
    )


# ---------------------------------------------------------------------------
# POST /contacts
# Rails: ContactsController#create
# ---------------------------------------------------------------------------
@router.post("", response_model=ContactResponse, status_code=status.HTTP_201_CREATED)
async def create_contact(
    payload: ContactCreate,
    related_to_lead_id: Optional[int] = Query(
        default=None,
        description="Rails: params[:related] = 'lead_ID' — pre-link to lead"
    ),
    db: AsyncSession = Depends(get_db),
    current_user: UserContext = Depends(get_current_user),
):
    """
    Rails: ContactsController#create
    Rails: @contact.save_with_permissions(params.permit!)
    Rails: params[:related] — pre-link to a lead.

    Business logic preserved:
      - Sets user_id from current_user (Rails: current_user assignment)
      - Links to account via AccountContact join table if account_id provided
      - Links to lead if related_to_lead_id provided (Rails: :related param)
      - Nested address created if business_address provided

    Every record named in the request (account, lead, assignee, manager) is
    checked before anything is written. The contact, its account link and its
    address are saved in one transaction.
    """
    data = payload.model_dump(exclude={"account_id", "business_address"})

    # Rails: params[:related] = 'lead_ID' sets lead_id
    if related_to_lead_id and not data.get("lead_id"):
        data["lead_id"] = related_to_lead_id

    await ensure_users_exist(
        db, assigned_to=data.get("assigned_to"), reports_to=data.get("reports_to")
    )
    if data.get("lead_id") is not None:
        await require_visible(db, Lead, data["lead_id"], current_user)
    if payload.account_id is not None:
        await require_visible(db, Account, payload.account_id, current_user)

    contact = Contact(**data, user_id=current_user.user_id)
    db.add(contact)
    await db.flush()  # Get contact.id

    # Rails: create account_contact join if account_id given (+ counter_cache)
    if payload.account_id is not None:
        await set_contact_account(db, contact.id, payload.account_id)

    # Rails: accepts_nested_attributes_for :business_address
    if payload.business_address is not None:
        await replace_business_address(db, contact, payload.business_address)

    await db.commit()
    contact = await get_visible_or_404(db, Contact, contact.id, current_user)
    return ContactResponse.model_validate(contact)


# ---------------------------------------------------------------------------
# PATCH /contacts/:id
# Rails: ContactsController#update
# ---------------------------------------------------------------------------
@router.patch("/{contact_id}", response_model=ContactResponse)
async def update_contact(
    contact_id: int,
    payload: ContactUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: UserContext = Depends(get_current_user),
):
    """
    Rails: ContactsController#update
    Rails: @contact.update_with_permissions(params.permit!)
    """
    contact = await get_visible_or_404(db, Contact, contact_id, current_user)

    sent = payload.model_fields_set
    update_data = payload.model_dump(
        exclude_unset=True, exclude={"account_id", "business_address"}
    )

    await ensure_users_exist(
        db,
        assigned_to=update_data.get("assigned_to"),
        reports_to=update_data.get("reports_to"),
    )
    if update_data.get("lead_id") is not None:
        await require_visible(db, Lead, update_data["lead_id"], current_user)
    if "account_id" in sent and payload.account_id is not None:
        await require_visible(db, Account, payload.account_id, current_user)

    for field, value in update_data.items():
        setattr(contact, field, value)

    # Rails: contact.account = account. null removes the contact from its account.
    if "account_id" in sent:
        await set_contact_account(db, contact.id, payload.account_id)

    # Rails: accepts_nested_attributes_for :business_address, allow_destroy: true
    if "business_address" in sent:
        await replace_business_address(db, contact, payload.business_address)

    await db.commit()
    contact = await get_visible_or_404(db, Contact, contact_id, current_user)
    return ContactResponse.model_validate(contact)


# ---------------------------------------------------------------------------
# DELETE /contacts/:id (soft-delete)
# Rails: ContactsController#destroy
# ---------------------------------------------------------------------------
@router.delete("/{contact_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_contact(
    contact_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: UserContext = Depends(get_current_user),
):
    """
    Rails: ContactsController#destroy deletes the row. Here it sets deleted_at.
    The contact keeps its account link so that a restore puts it back; the
    account's contacts_count is recounted so it stops counting the contact.
    """
    contact = await get_visible_or_404(db, Contact, contact_id, current_user)
    contact.soft_delete()
    await recount_accounts(db, await linked_account_ids(db, contact))
    await db.commit()


# ---------------------------------------------------------------------------
# PUT /contacts/:id/restore
# No Rails equivalent: upstream deletes the row and cannot restore it.
# ---------------------------------------------------------------------------
@router.put("/{contact_id}/restore", response_model=ContactResponse)
async def restore_contact(
    contact_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: UserContext = Depends(get_current_user),
):
    """Clears deleted_at. This port's own: upstream has no restore."""
    contact = await get_deleted_or_404(db, Contact, contact_id, current_user)
    contact.restore()
    await recount_accounts(db, await linked_account_ids(db, contact))
    await db.commit()
    contact = await get_visible_or_404(db, Contact, contact_id, current_user)
    return ContactResponse.model_validate(contact)


# ---------------------------------------------------------------------------
# GET /contacts/:id/opportunities
# Rails: @contact.opportunities (ordered by id DESC, distinct)
# ---------------------------------------------------------------------------
@router.get("/{contact_id}/opportunities", response_model=ContactOpportunities)
async def get_contact_opportunities(
    contact_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: UserContext = Depends(get_current_user),
):
    """
    Rails: has_many :opportunities, -> { order("id DESC").distinct }, through: :contact_opportunities
    Returns the opportunities linked to this contact that the caller may see.

    (The first version returned raw ORM objects with no response model. That
    raised RecursionError as soon as the contact had one opportunity, and it
    applied no visibility rule to the opportunities.)
    """
    contact = await get_visible_or_404(db, Contact, contact_id, current_user)
    return ContactOpportunities(contact_id=contact.id, opportunities=contact.opportunities)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _build_vcard(contact: Contact) -> str:
    """
    Rails: helpers.vcard_for(@contact) — generates vCard 3.0 string.
    Used in format.vcf block of show action. Every value is escaped.
    """
    e = vcard_escape
    return build_vcard([
        ("FN", e(contact.full_name)),
        ("N", f"{e(contact.last_name)};{e(contact.first_name)};;;"),
        ("EMAIL;TYPE=work", contact.email and e(contact.email)),
        ("TEL;TYPE=work,voice", contact.phone and e(contact.phone)),
        ("TEL;TYPE=cell", contact.mobile and e(contact.mobile)),
        ("TITLE", contact.title and e(contact.title)),
        ("ORG", contact.department and f";{e(contact.department)}"),
        ("URL;TYPE=LinkedIn", contact.linkedin and e(contact.linkedin)),
    ])
