# routers/leads.py
# ---------------------------------------------------------------------------
# FastAPI router for Lead CRUD + Convert.
# Rails source: app/controllers/entities/leads_controller.rb
#
# Rails → FastAPI endpoint mapping:
#   GET    /leads              → index  (paginated + state filter)
#   GET    /leads/:id          → show
#   GET    /leads/:id/vcard    → show, format.vcf
#   POST   /leads              → create
#   PATCH  /leads/:id          → update
#   DELETE /leads/:id          → destroy (soft-delete + nullify contact.lead_id)
#   PUT    /leads/:id/restore  → restore
#   POST   /leads/:id/convert  → convert (Rails: #promote; #convert only shows the form)
#
# Rails patterns preserved:
#   save_with_permissions(params.permit!) → access + user_id from JWT
#   @lead.status = :converted           → Lead.mark_as_converted()
#   has_one :contact, dependent: :nullify → nullify on delete
#   scope :state (filters + 'other'=NULL) → state= query param
#   autocomplete :account, :name         → GET /accounts?q= endpoint serves this
#
# Not ported: @lead.add_comment_by_user (comments), the activity timeline.
# ---------------------------------------------------------------------------

import math
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from database import get_db
from models.account import Account
from models.contact import Contact
from models.lead import Lead
from models.opportunity import Opportunity
from schemas.contact import ContactResponse
from schemas.lead import (
    LeadConvert,
    LeadCreate,
    LeadList,
    LeadResponse,
    LeadUpdate,
)
from .common import (
    DEFAULT_PER_PAGE,
    MAX_PER_PAGE,
    MAX_SEARCH_LENGTH,
    build_vcard,
    copy_business_address,
    count_rows,
    ensure_users_exist,
    get_deleted_or_404,
    get_visible_or_404,
    link_opportunity_contact,
    live_and_visible,
    load_options,
    replace_business_address,
    require_visible,
    set_contact_account,
    set_opportunity_account,
    vcard_escape,
    vcard_filename_header,
)
from .dependencies import get_current_user, UserContext

router = APIRouter(prefix="/leads", tags=["leads"])


# ---------------------------------------------------------------------------
# GET /leads
# Rails: LeadsController#index
# ---------------------------------------------------------------------------
@router.get("", response_model=LeadList)
async def list_leads(
    page: int = Query(default=1, ge=1),
    per_page: int = Query(default=DEFAULT_PER_PAGE, ge=1, le=MAX_PER_PAGE),
    q: Optional[str] = Query(default=None, max_length=MAX_SEARCH_LENGTH, description="Text search (name, company, email)"),
    # Rails: scope :state → status filter
    state: Optional[List[str]] = Query(
        default=None,
        description="Status filter values; use 'other' for NULL status (Rails: scope :state)"
    ),
    assigned_to: Optional[int] = Query(default=None),
    created_by: Optional[int] = Query(default=None),
    campaign_id: Optional[int] = Query(default=None),
    db: AsyncSession = Depends(get_db),
    current_user: UserContext = Depends(get_current_user),
):
    """
    Rails: LeadsController#index
    Rails: @leads = get_leads(page: page_param)
    Supports:
      - Text search across first_name, last_name, company, email
      - State filter (maps Rails scope :state with 'other' = NULL)
      - Pagination

    Every filter narrows the same query. (The first version rebuilt the
    query when `state` was given, which silently dropped `q`.)
    """
    stmt = select(Lead).where(live_and_visible(Lead, current_user.user_id))

    if q:
        stmt = stmt.where(Lead.text_search_clause(q))

    if state:
        # Rails: scope :state — 'other' maps to NULL status
        include_null = "other" in state
        status_filters = [s for s in state if s != "other"]
        stmt = stmt.where(Lead.state_clause(status_filters, include_null=include_null))

    if assigned_to:
        stmt = stmt.where(Lead.assigned_to == assigned_to)
    if created_by:
        stmt = stmt.where(Lead.user_id == created_by)
    if campaign_id:
        stmt = stmt.where(Lead.campaign_id == campaign_id)

    total = await count_rows(db, stmt)

    stmt = (
        stmt.order_by(Lead.last_name, Lead.first_name, Lead.id)
        .offset((page - 1) * per_page)
        .limit(per_page)
        .options(*load_options(Lead, current_user.user_id))
    )
    leads = (await db.execute(stmt)).scalars().all()

    return LeadList(
        items=[LeadResponse.model_validate(lead) for lead in leads],
        total=total,
        page=page,
        per_page=per_page,
        pages=math.ceil(total / per_page) if total else 0,
    )


# ---------------------------------------------------------------------------
# GET /leads/:id
# Rails: LeadsController#show
# ---------------------------------------------------------------------------
@router.get("/{lead_id}", response_model=LeadResponse)
async def get_lead(
    lead_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: UserContext = Depends(get_current_user),
):
    """Rails: LeadsController#show"""
    lead = await get_visible_or_404(db, Lead, lead_id, current_user)
    return LeadResponse.model_validate(lead)


# ---------------------------------------------------------------------------
# GET /leads/:id/vcard
# Rails: format.vcf { send_data helpers.vcard_for(@lead) }
# ---------------------------------------------------------------------------
@router.get("/{lead_id}/vcard")
async def export_lead_vcard(
    lead_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: UserContext = Depends(get_current_user),
):
    """Rails: LeadsController#show format.vcf block."""
    lead = await get_visible_or_404(db, Lead, lead_id, current_user)
    return Response(
        content=_build_lead_vcard(lead),
        media_type="text/x-vcard",
        headers={"Content-Disposition": vcard_filename_header(lead.full_name)},
    )


# ---------------------------------------------------------------------------
# POST /leads
# Rails: LeadsController#create
# ---------------------------------------------------------------------------
@router.post("", response_model=LeadResponse, status_code=status.HTTP_201_CREATED)
async def create_lead(
    payload: LeadCreate,
    db: AsyncSession = Depends(get_db),
    current_user: UserContext = Depends(get_current_user),
):
    """
    Rails: LeadsController#create
    Rails: @lead.save_with_permissions(params.permit!)

    Rails also stores params[:comment_body] as a comment. Comments are not
    ported, so a request that carries one is rejected by the schema.
    """
    await ensure_users_exist(db, assigned_to=payload.assigned_to)

    data = payload.model_dump(exclude={"business_address", "comment_body"})
    lead = Lead(**data, user_id=current_user.user_id)
    db.add(lead)
    await db.flush()

    # Rails: accepts_nested_attributes_for :business_address
    if payload.business_address is not None:
        await replace_business_address(db, lead, payload.business_address)

    await db.commit()
    lead = await get_visible_or_404(db, Lead, lead.id, current_user)
    return LeadResponse.model_validate(lead)


# ---------------------------------------------------------------------------
# PATCH /leads/:id
# Rails: LeadsController#update
# ---------------------------------------------------------------------------
@router.patch("/{lead_id}", response_model=LeadResponse)
async def update_lead(
    lead_id: int,
    payload: LeadUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: UserContext = Depends(get_current_user),
):
    """Rails: LeadsController#update"""
    lead = await get_visible_or_404(db, Lead, lead_id, current_user)

    update_data = payload.model_dump(exclude_unset=True, exclude={"business_address"})
    await ensure_users_exist(db, assigned_to=update_data.get("assigned_to"))
    for field, value in update_data.items():
        setattr(lead, field, value)

    if "business_address" in payload.model_fields_set:
        await replace_business_address(db, lead, payload.business_address)

    await db.commit()
    lead = await get_visible_or_404(db, Lead, lead_id, current_user)
    return LeadResponse.model_validate(lead)


# ---------------------------------------------------------------------------
# DELETE /leads/:id (soft-delete)
# Rails: LeadsController#destroy
# ---------------------------------------------------------------------------
@router.delete("/{lead_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_lead(
    lead_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: UserContext = Depends(get_current_user),
):
    """
    Rails: LeadsController#destroy
    Rails: has_one :contact, dependent: :nullify
      → sets contact.lead_id = NULL on lead deletion (not cascade delete!)
    Sets deleted_at. Upstream's destroy deletes the row.
    """
    lead = await get_visible_or_404(db, Lead, lead_id, current_user)

    # Rails: dependent: :nullify — the contact keeps its data and loses only
    # the reference. Done as one UPDATE so it also reaches a contact the
    # caller cannot see.
    await db.execute(
        update(Contact)
        .where(Contact.lead_id == lead.id)
        .values(lead_id=None, updated_at=Contact.updated_at)
        .execution_options(synchronize_session=False)
    )

    lead.soft_delete()
    await db.commit()


# ---------------------------------------------------------------------------
# PUT /leads/:id/restore
# ---------------------------------------------------------------------------
@router.put("/{lead_id}/restore", response_model=LeadResponse)
async def restore_lead(
    lead_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: UserContext = Depends(get_current_user),
):
    """This port's own. Upstream has no restore."""
    lead = await get_deleted_or_404(db, Lead, lead_id, current_user)
    lead.restore()
    await db.commit()
    lead = await get_visible_or_404(db, Lead, lead_id, current_user)
    return LeadResponse.model_validate(lead)


# ---------------------------------------------------------------------------
# POST /leads/:id/convert
# Rails: LeadsController#promote (#convert is the GET action that shows the form)
# ---------------------------------------------------------------------------
@router.post("/{lead_id}/convert", response_model=ContactResponse)
async def convert_lead(
    lead_id: int,
    payload: LeadConvert,
    db: AsyncSession = Depends(get_db),
    current_user: UserContext = Depends(get_current_user),
):
    """
    Rails: LeadsController#promote
    The most involved Lead action.

    Rails flow:
      1. Load lead (must not be already converted)
      2. Build Contact from lead fields
      3. Optionally create or link Account
      4. Optionally create Opportunity linked to Contact + Account
      5. Set lead.status = :converted
      6. Save all with permissions

    Everything is checked first and written in one transaction, so a
    rejected request leaves no half-made contact behind.

    Returns: the newly created Contact.
    """
    lead = await get_visible_or_404(db, Lead, lead_id, current_user)

    # Rails: guard — cannot convert an already-converted lead
    if lead.is_converted:
        raise HTTPException(
            status_code=422,
            detail="Lead is already converted",
        )

    # Checks before any write.
    assigned_to = payload.contact_assigned_to or lead.assigned_to
    await ensure_users_exist(db, contact_assigned_to=payload.contact_assigned_to)
    if payload.account and payload.account.id is not None:
        await require_visible(db, Account, payload.account.id, current_user)

    # -------------------------------------------------------------------------
    # Step 1: Create Contact from Lead fields
    # Rails: @contact = Contact.new(lead_attrs)
    # -------------------------------------------------------------------------
    contact = Contact(
        user_id=current_user.user_id,
        lead_id=lead.id,
        first_name=lead.first_name,
        last_name=lead.last_name,
        access=payload.contact_access,
        assigned_to=assigned_to,
        title=lead.title,
        source=lead.source,
        email=lead.email,
        alt_email=lead.alt_email,
        phone=lead.phone,
        mobile=lead.mobile,
        blog=lead.blog,
        linkedin=lead.linkedin,
        facebook=lead.facebook,
        twitter=lead.twitter,
        do_not_call=lead.do_not_call,
        background_info=lead.background_info,
    )
    db.add(contact)
    await db.flush()  # Get contact.id

    # Rails: the lead's business address moves to the contact
    await copy_business_address(db, lead, contact)

    # -------------------------------------------------------------------------
    # Step 2: Handle Account (create new or link existing)
    # Rails: params[:account] in the promote action
    # -------------------------------------------------------------------------
    account_id: Optional[int] = None

    if payload.account:
        if payload.account.id is not None:
            # Rails: link to existing account (checked above)
            account_id = payload.account.id
        else:
            # Rails: create new account, inheriting the lead's phone
            new_account = Account(
                name=payload.account.name,
                access=payload.account.access,
                user_id=current_user.user_id,
                phone=lead.phone,
            )
            db.add(new_account)
            await db.flush()
            account_id = new_account.id

        # Link contact to account via join table (+ counter_cache)
        await set_contact_account(db, contact.id, account_id)

    # -------------------------------------------------------------------------
    # Step 3: Create Opportunity (optional)
    # Rails: params[:opportunity] in the promote action
    # -------------------------------------------------------------------------
    if payload.opportunity:
        opportunity = Opportunity(
            user_id=current_user.user_id,
            name=payload.opportunity.name,
            stage=payload.opportunity.stage,
            probability=payload.opportunity.probability,
            amount=payload.opportunity.amount,
            closes_on=payload.opportunity.closes_on,
            access=payload.contact_access,
            campaign_id=lead.campaign_id,
        )
        db.add(opportunity)
        await db.flush()

        # Link opportunity → contact, and → account (+ counter_cache)
        await link_opportunity_contact(db, opportunity.id, contact.id)
        if account_id is not None:
            await set_opportunity_account(db, opportunity.id, account_id)

    # -------------------------------------------------------------------------
    # Step 4: Mark lead as converted
    # Rails: @lead.update!(status: :converted)
    # -------------------------------------------------------------------------
    lead.mark_as_converted()

    await db.commit()
    contact = await get_visible_or_404(db, Contact, contact.id, current_user)
    return ContactResponse.model_validate(contact)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _build_lead_vcard(lead: Lead) -> str:
    """Rails: helpers.vcard_for(@lead) — vCard 3.0 for lead export."""
    e = vcard_escape
    return build_vcard([
        ("FN", e(lead.full_name)),
        ("N", f"{e(lead.last_name)};{e(lead.first_name)};;;"),
        ("EMAIL", lead.email and e(lead.email)),
        ("TEL;TYPE=work", lead.phone and e(lead.phone)),
        ("TEL;TYPE=cell", lead.mobile and e(lead.mobile)),
        ("TITLE", lead.title and e(lead.title)),
        ("ORG", lead.company and e(lead.company)),
    ])
