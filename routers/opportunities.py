# routers/opportunities.py
# ---------------------------------------------------------------------------
# FastAPI router for Opportunity CRUD.
# Rails source: app/controllers/entities/opportunities_controller.rb
#
# Rails → FastAPI endpoint mapping:
#   GET    /opportunities                 → index  (paginated + stage/state filter)
#   GET    /opportunities/dashboard       → visible_on_dashboard scope
#   GET    /opportunities/settings/stages → stage list for dropdowns
#   GET    /opportunities/:id             → show
#   POST   /opportunities                 → create (with account/contact links)
#   PATCH  /opportunities/:id             → update
#   DELETE /opportunities/:id             → destroy (soft-delete)
#   PUT    /opportunities/:id/restore     → restore
#
# Rails patterns preserved:
#   before_action :load_settings       → GET /opportunities/settings/stages
#   scope :state (stage IN or NULL)    → state= param
#   scope :won / :lost / :pipeline     → stage= filter shortcuts
#   scope :visible_on_dashboard        → dashboard endpoint
#   Opportunity#weighted_amount        → weighted_amount in response
#   scope :text_search (name LIKE|id=) → q= param, numeric ID match
#   params[:related] = 'contact_X'    → contact_id / account_id in the body
#
# Not ported: OpportunityObserver (probability set to 100 or 0 and campaign
# revenue adjusted on won/lost), the assignment notification email, comments,
# the activity timeline.
# ---------------------------------------------------------------------------

import math
from decimal import Decimal
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from database import get_db
from models.account import Account, AccountOpportunity
from models.contact import Contact, ContactOpportunity
from models.opportunity import Opportunity, OpportunityStage
from schemas.opportunity import (
    OpportunityCreate,
    OpportunityDashboard,
    OpportunityList,
    OpportunityResponse,
    OpportunityUpdate,
)
from .common import (
    DEFAULT_PER_PAGE,
    MAX_PER_PAGE,
    MAX_SEARCH_LENGTH,
    count_rows,
    ensure_users_exist,
    get_deleted_or_404,
    get_visible_or_404,
    link_opportunity_contact,
    linked_account_ids,
    live_and_visible,
    load_options,
    recount_accounts,
    require_visible,
    set_opportunity_account,
)
from .dependencies import get_current_user, UserContext

router = APIRouter(prefix="/opportunities", tags=["opportunities"])

# The dashboard is a widget, not a report: it shows the next few deals.
DASHBOARD_LIMIT = 50


# ---------------------------------------------------------------------------
# GET /opportunities/dashboard
# Rails: scope :visible_on_dashboard (must be before /:id route)
# ---------------------------------------------------------------------------
@router.get("/dashboard", response_model=OpportunityDashboard)
async def get_dashboard(
    db: AsyncSession = Depends(get_db),
    current_user: UserContext = Depends(get_current_user),
):
    """
    Rails: @opportunities = Opportunity.visible_on_dashboard(current_user)
    Open opportunities assigned to the current user, or created by them and
    assigned to nobody.

    The two totals cover the user's whole pipeline and are summed by the
    database. The `pipeline` list is capped at the first 50 by close date.
    (The first version loaded every row and added them up in Python.)
    """
    mine = Opportunity.scope_visible_on_dashboard(current_user.user_id)

    # Same formula as Opportunity.weighted_amount, summed by the database.
    net = Opportunity.amount - func.coalesce(Opportunity.discount, 0)
    weighted = net * Opportunity.probability / 100
    totals = (
        await db.execute(
            select(
                func.coalesce(func.sum(Opportunity.amount), 0),
                func.coalesce(func.sum(weighted), 0),
            ).where(mine.whereclause)
        )
    ).one()

    stmt = (
        mine.order_by(Opportunity.closes_on.is_(None), Opportunity.closes_on, Opportunity.id)
        .limit(DASHBOARD_LIMIT)
        .options(*load_options(Opportunity, current_user.user_id))
    )
    pipeline = (await db.execute(stmt)).scalars().all()

    return OpportunityDashboard(
        pipeline=[OpportunityResponse.model_validate(o) for o in pipeline],
        total_pipeline_value=_money(totals[0]),
        total_weighted_value=_money(totals[1]),
    )


# ---------------------------------------------------------------------------
# GET /opportunities/settings/stages (helper for UI dropdowns)
# Rails: before_action :load_settings → @stage = Setting.unroll(:opportunity_stage)
# Declared before /{opportunity_id} so "settings" is never read as an id.
# ---------------------------------------------------------------------------
@router.get("/settings/stages")
async def get_opportunity_stages(
    current_user: UserContext = Depends(get_current_user),
):
    """
    Rails: before_action :load_settings in OpportunitiesController.
    Returns available stage values for dropdowns.
    """
    return {"stages": [s.value for s in OpportunityStage]}


# ---------------------------------------------------------------------------
# GET /opportunities
# Rails: OpportunitiesController#index
# ---------------------------------------------------------------------------
@router.get("", response_model=OpportunityList)
async def list_opportunities(
    page: int = Query(default=1, ge=1),
    per_page: int = Query(default=DEFAULT_PER_PAGE, ge=1, le=MAX_PER_PAGE),
    q: Optional[str] = Query(default=None, max_length=MAX_SEARCH_LENGTH, description="Text search (name or numeric ID)"),
    # Rails: scope :state → stage filters; 'other' = NULL stage
    state: Optional[List[str]] = Query(
        default=None,
        description="Stage filter values; 'other' = NULL stage (Rails: scope :state)"
    ),
    stage: Optional[str] = Query(
        default=None,
        pattern="^(won|lost|pipeline)$",
        description="Shortcut: won | lost | pipeline (Rails: scope :won/:lost/:pipeline)"
    ),
    assigned_to: Optional[int] = Query(default=None),
    created_by: Optional[int] = Query(default=None),
    account_id: Optional[int] = Query(default=None),
    contact_id: Optional[int] = Query(default=None),
    db: AsyncSession = Depends(get_db),
    current_user: UserContext = Depends(get_current_user),
):
    """
    Rails: OpportunitiesController#index
    Rails: @opportunities = get_opportunities(page: page_param, per_page: per_page_param)
    Supports the Rails scopes :state, :won, :lost, :pipeline, :text_search.

    Every filter narrows the same query. (The first version rebuilt the
    query for `state` and again for `stage`, so `q` was dropped whenever
    either was used.)
    """
    stmt = select(Opportunity).where(live_and_visible(Opportunity, current_user.user_id))

    # Rails: scope :text_search (LIKE name OR id=N)
    if q:
        stmt = stmt.where(Opportunity.text_search_clause(q))

    # Rails: scope :state (stage IN or NULL)
    if state:
        include_null = "other" in state
        stage_filters = [s for s in state if s != "other"]
        stmt = stmt.where(Opportunity.state_clause(stage_filters, include_null=include_null))

    # Rails: shortcut scopes
    if stage == "won":
        stmt = stmt.where(Opportunity.stage == OpportunityStage.WON)
    elif stage == "lost":
        stmt = stmt.where(Opportunity.stage == OpportunityStage.LOST)
    elif stage == "pipeline":
        stmt = stmt.where(Opportunity.pipeline_clause())

    if assigned_to:
        stmt = stmt.where(Opportunity.assigned_to == assigned_to)
    if created_by:
        stmt = stmt.where(Opportunity.user_id == created_by)

    # Opportunities of one account, only if the caller may see that account.
    if account_id:
        stmt = stmt.where(
            Opportunity.id.in_(
                select(AccountOpportunity.opportunity_id)
                .join(Account, Account.id == AccountOpportunity.account_id)
                .where(
                    AccountOpportunity.account_id == account_id,
                    AccountOpportunity.deleted_at.is_(None),
                    live_and_visible(Account, current_user.user_id),
                )
            )
        )

    # Opportunities of one contact, only if the caller may see that contact.
    if contact_id:
        stmt = stmt.where(
            Opportunity.id.in_(
                select(ContactOpportunity.opportunity_id)
                .join(Contact, Contact.id == ContactOpportunity.contact_id)
                .where(
                    ContactOpportunity.contact_id == contact_id,
                    ContactOpportunity.deleted_at.is_(None),
                    live_and_visible(Contact, current_user.user_id),
                )
            )
        )

    total = await count_rows(db, stmt)

    # Paginate (Rails: order by id DESC by default for opportunities)
    stmt = (
        stmt.order_by(Opportunity.id.desc())
        .offset((page - 1) * per_page)
        .limit(per_page)
        .options(*load_options(Opportunity, current_user.user_id))
    )
    opportunities = (await db.execute(stmt)).scalars().all()

    return OpportunityList(
        items=[OpportunityResponse.model_validate(o) for o in opportunities],
        total=total,
        page=page,
        per_page=per_page,
        pages=math.ceil(total / per_page) if total else 0,
    )


# ---------------------------------------------------------------------------
# GET /opportunities/:id
# Rails: OpportunitiesController#show
# ---------------------------------------------------------------------------
@router.get("/{opportunity_id}", response_model=OpportunityResponse)
async def get_opportunity(
    opportunity_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: UserContext = Depends(get_current_user),
):
    """Rails: OpportunitiesController#show"""
    opp = await get_visible_or_404(db, Opportunity, opportunity_id, current_user)
    return OpportunityResponse.model_validate(opp)


# ---------------------------------------------------------------------------
# POST /opportunities
# Rails: OpportunitiesController#create
# ---------------------------------------------------------------------------
@router.post(
    "", response_model=OpportunityResponse, status_code=status.HTTP_201_CREATED
)
async def create_opportunity(
    payload: OpportunityCreate,
    db: AsyncSession = Depends(get_db),
    current_user: UserContext = Depends(get_current_user),
):
    """
    Rails: OpportunitiesController#create
    Rails: @opportunity.attributes = {
      user: current_user,
      stage: Opportunity.default_stage,
      access: Setting.default_access
    }
    Rails: params[:related] → pre-links to a contact or account. Here the
    links are the body fields account_id and contact_id.

    Handles:
      - Auto-sets user_id from JWT
      - Default stage "prospecting" when stage is left out (schema default)
      - Links to account via AccountOpportunity join
      - Links to contact via ContactOpportunity join
      - Recounts account.opportunities_count

    The account, contact and assignee are checked before anything is written.
    """
    await ensure_users_exist(db, assigned_to=payload.assigned_to)
    if payload.account_id is not None:
        await require_visible(db, Account, payload.account_id, current_user)
    if payload.contact_id is not None:
        await require_visible(db, Contact, payload.contact_id, current_user)

    data = payload.model_dump(exclude={"account_id", "contact_id"})
    opportunity = Opportunity(**data, user_id=current_user.user_id)
    db.add(opportunity)
    await db.flush()

    # Rails: has_one :account_opportunity → create join on save (+ counter_cache)
    if payload.account_id is not None:
        await set_opportunity_account(db, opportunity.id, payload.account_id)

    # Rails: params[:related] = 'contact_ID' → links contact
    if payload.contact_id is not None:
        await link_opportunity_contact(db, opportunity.id, payload.contact_id)

    await db.commit()
    opportunity = await get_visible_or_404(db, Opportunity, opportunity.id, current_user)
    return OpportunityResponse.model_validate(opportunity)


# ---------------------------------------------------------------------------
# PATCH /opportunities/:id
# Rails: OpportunitiesController#update
# ---------------------------------------------------------------------------
@router.patch("/{opportunity_id}", response_model=OpportunityResponse)
async def update_opportunity(
    opportunity_id: int,
    payload: OpportunityUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: UserContext = Depends(get_current_user),
):
    """
    Rails: OpportunitiesController#update

    Rails also sets probability to 100 on won and 0 on lost, and adjusts the
    campaign's revenue (OpportunityObserver#after_update). Neither is ported.
    """
    opp = await get_visible_or_404(db, Opportunity, opportunity_id, current_user)

    sent = payload.model_fields_set
    update_data = payload.model_dump(
        exclude_unset=True, exclude={"account_id", "contact_id"}
    )

    await ensure_users_exist(db, assigned_to=update_data.get("assigned_to"))
    if "account_id" in sent and payload.account_id is not None:
        await require_visible(db, Account, payload.account_id, current_user)
    if payload.contact_id is not None:
        await require_visible(db, Contact, payload.contact_id, current_user)

    for field, value in update_data.items():
        setattr(opp, field, value)

    # Rails: validate { errors.add(:discount, ...) if discount > amount }
    # Checked on the record as it will be saved. Checking only the request
    # body let `{"discount": 600}` through against a stored amount of 500.
    if opp.discount is not None and opp.amount is not None and opp.discount > opp.amount:
        raise HTTPException(
            status_code=422,
            detail={"errors": {"discount": ["cannot exceed the opportunity amount"]}},
        )

    # Rails: opportunity.account = account. null removes it from its account.
    if "account_id" in sent:
        await set_opportunity_account(db, opp.id, payload.account_id)

    # Rails: opportunity.contacts << contact
    if payload.contact_id is not None:
        await link_opportunity_contact(db, opp.id, payload.contact_id)

    await db.commit()
    opp = await get_visible_or_404(db, Opportunity, opportunity_id, current_user)
    return OpportunityResponse.model_validate(opp)


# ---------------------------------------------------------------------------
# DELETE /opportunities/:id (soft-delete)
# Rails: OpportunitiesController#destroy
# ---------------------------------------------------------------------------
@router.delete("/{opportunity_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_opportunity(
    opportunity_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: UserContext = Depends(get_current_user),
):
    """
    Rails: OpportunitiesController#destroy deletes the row. Here it sets deleted_at.
    The account link is kept so that a restore puts the opportunity back;
    the account's opportunities_count is recounted.
    """
    opp = await get_visible_or_404(db, Opportunity, opportunity_id, current_user)
    opp.soft_delete()
    await recount_accounts(db, await linked_account_ids(db, opp))
    await db.commit()


# ---------------------------------------------------------------------------
# PUT /opportunities/:id/restore
# ---------------------------------------------------------------------------
@router.put("/{opportunity_id}/restore", response_model=OpportunityResponse)
async def restore_opportunity(
    opportunity_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: UserContext = Depends(get_current_user),
):
    """This port's own. Upstream has no restore."""
    opp = await get_deleted_or_404(db, Opportunity, opportunity_id, current_user)
    opp.restore()
    await recount_accounts(db, await linked_account_ids(db, opp))
    await db.commit()
    opp = await get_visible_or_404(db, Opportunity, opportunity_id, current_user)
    return OpportunityResponse.model_validate(opp)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _money(value) -> Decimal:
    """Database sums come back as Decimal, int or float depending on the driver."""
    return Decimal(str(value)).quantize(Decimal("0.01"))
