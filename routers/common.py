# routers/common.py
# ---------------------------------------------------------------------------
# Rules every router shares: who may see a record, how related records are
# loaded, how records are linked to an account, and how a vCard is written.
#
# Rails equivalent: EntitiesController + the CanCan Ability class.
#
# These used to be written out four times, once per router, and the copies
# disagreed: `GET` checked visibility and `PUT .../restore` did not, one
# router validated a linked account and the next did not. Keeping one copy
# is what makes the access rules in tests/test_authorization.py hold for
# every entity at once.
# ---------------------------------------------------------------------------

from typing import Iterable, Optional, Type, TypeVar
from urllib.parse import quote

from fastapi import HTTPException, status
from sqlalchemy import and_, delete, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload, with_loader_criteria

from models.account import Account, AccountContact, AccountOpportunity
from models.address import Address
from models.contact import Contact, ContactOpportunity
from models.lead import Lead
from models.opportunity import Opportunity
from models.task import Task
from models.user import User
from schemas.contact import AddressCreate

from .dependencies import UserContext

Entity = TypeVar("Entity", Account, Contact, Lead, Opportunity, Task)

ENTITIES = (Account, Contact, Lead, Opportunity)

# Rails: the model's per_page or the user's saved preference (entities_controller.rb)
DEFAULT_PER_PAGE = 20
MAX_PER_PAGE = 100

# Longest accepted q= search term. Each word in it becomes one more LIKE
# pattern, so it needs a bound.
MAX_SEARCH_LENGTH = 100


# ---------------------------------------------------------------------------
# Visibility
# Rails (CanCan Ability): can :manage, entity, access: "Public"
#                         can :manage, entity, user_id: user.id
#                         can :manage, entity, assigned_to: user.id
# "Shared" records in Rails are also visible through the permissions table
# (per user and per group). That table is not ported, so a Shared record is
# visible to its owner and assignee only, the same as Private.
#
# Tasks have no access column, upstream or here, so they follow the last two
# lines only (Rails: scope :tracked_by).
# ---------------------------------------------------------------------------
def visible_to(model: Type[Entity], user_id: int):
    """SQL condition: this user may see (and so change) rows of `model`."""
    mine = or_(model.user_id == user_id, model.assigned_to == user_id)
    if model is Task:
        return mine
    return or_(model.access == "Public", mine)


def live_and_visible(model: Type[Entity], user_id: int):
    """Not soft-deleted, and visible to this user."""
    return and_(model.deleted_at.is_(None), visible_to(model, user_id))


# What each response embeds. Rails: the associations rendered by respond_with.
_EMBEDDED = {
    Account: (Account.contacts, Account.opportunities),
    Contact: (Contact.account, Contact.opportunities, Contact.business_address),
    Lead: (Lead.contact, Lead.business_address),
    Opportunity: (Opportunity.account, Opportunity.contacts),
    Task: (),
}


def load_options(model: Type[Entity], user_id: int) -> list:
    """
    Loader options for a query that will be serialized for `user_id`.

    Two jobs:
      1. Load exactly the relationships the response embeds, one extra query
         per relationship for the whole page (selectinload). Every
         relationship is lazy="raise", so nothing else can load by accident.
      2. Apply the visibility rule to every entity those loads return
         (with_loader_criteria). A Public account therefore never lists a
         Private contact to someone who could not open that contact directly,
         and soft-deleted records drop out of every embedded list.
    """
    options = [selectinload(relationship) for relationship in _EMBEDDED[model]]
    options += [
        with_loader_criteria(entity, live_and_visible(entity, user_id), include_aliases=True)
        for entity in ENTITIES
    ]
    return options


async def get_visible_or_404(
    db: AsyncSession, model: Type[Entity], record_id: int, user: UserContext
) -> Entity:
    """
    Rails: @contact = Contact.my(current_user).find(params[:id])

    Load one record with everything its response needs. A record the user
    may not see gives the same 404 as a record that does not exist, so ids
    cannot be probed.
    """
    stmt = (
        select(model)
        .where(model.id == record_id, live_and_visible(model, user.user_id))
        .options(*load_options(model, user.user_id))
        # Re-read rows already held by this session. After a commit this
        # picks up server-side values (updated_at) and re-runs the embedded
        # loads, which a plain refresh() would do without the access filter.
        .execution_options(populate_existing=True)
    )
    record = (await db.execute(stmt)).scalar_one_or_none()
    if record is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=f"{model.__name__} not found"
        )
    return record


async def get_deleted_or_404(
    db: AsyncSession, model: Type[Entity], record_id: int, user: UserContext
) -> Entity:
    """
    Rails: Contact.only_deleted.my(current_user).find(params[:id])

    Used by the restore endpoints. The first version looked the record up by
    id alone, so any logged-in user could restore, and read, a Private record
    that belonged to someone else.
    """
    stmt = select(model).where(
        model.id == record_id,
        model.deleted_at.is_not(None),
        visible_to(model, user.user_id),
    )
    record = (await db.execute(stmt)).scalar_one_or_none()
    if record is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=f"{model.__name__} not found"
        )
    return record


async def require_visible(
    db: AsyncSession, model: Type[Entity], record_id: int, user: UserContext
) -> None:
    """
    Check that `record_id` names a live record this user may see, before
    linking something to it. Without this check a user could attach their
    own contact to someone else's Private account and read the account's
    name back in the response.
    """
    stmt = select(model.id).where(
        model.id == record_id, live_and_visible(model, user.user_id)
    )
    if (await db.execute(stmt)).scalar_one_or_none() is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=f"{model.__name__} not found"
        )


async def ensure_users_exist(db: AsyncSession, **user_ids: Optional[int]) -> None:
    """
    Rails: belongs_to :assignee (validated by the association).

    `assigned_to` and `reports_to` are foreign keys to users. An id that
    matches no user used to reach the database and fail there (a 500 on
    PostgreSQL). Now it is a 422 that names the field.
    """
    wanted = {value for value in user_ids.values() if value is not None}
    if not wanted:
        return
    found = set(
        (
            await db.execute(
                select(User.id).where(User.id.in_(wanted), User.deleted_at.is_(None))
            )
        ).scalars()
    )
    unknown = {
        field: ["is not a known user"]
        for field, value in user_ids.items()
        if value is not None and value not in found
    }
    if unknown:
        raise HTTPException(
            status_code=422, detail={"errors": unknown}
        )


# ---------------------------------------------------------------------------
# Account links and counter caches
# ---------------------------------------------------------------------------
async def recount_accounts(db: AsyncSession, account_ids: Iterable[Optional[int]]) -> None:
    """
    Rails: counter_cache: true (contacts_count, opportunities_count).

    Set both counters from the join tables. The first version adjusted them
    by hand (+1 here, -1 there) and missed several paths: deleting a contact,
    restoring an opportunity, converting a lead into an existing account.
    Counting is one UPDATE per account and cannot drift.
    """
    ids = {account_id for account_id in account_ids if account_id is not None}
    if not ids:
        return
    await db.flush()

    contacts = (
        select(func.count())
        .select_from(AccountContact)
        .join(Contact, Contact.id == AccountContact.contact_id)
        .where(
            AccountContact.account_id == Account.id,
            AccountContact.deleted_at.is_(None),
            Contact.deleted_at.is_(None),
        )
        .scalar_subquery()
    )
    opportunities = (
        select(func.count())
        .select_from(AccountOpportunity)
        .join(Opportunity, Opportunity.id == AccountOpportunity.opportunity_id)
        .where(
            AccountOpportunity.account_id == Account.id,
            AccountOpportunity.deleted_at.is_(None),
            Opportunity.deleted_at.is_(None),
        )
        .scalar_subquery()
    )
    await db.execute(
        update(Account)
        .where(Account.id.in_(ids))
        .values(
            contacts_count=contacts,
            opportunities_count=opportunities,
            # A counter change is not an edit; keep updated_at as it was
            # (Rails counter caches do not touch it either).
            updated_at=Account.updated_at,
        )
        .execution_options(synchronize_session=False)
    )


async def linked_account_ids(db: AsyncSession, record: Entity) -> list[int]:
    """Accounts a contact or opportunity is currently linked to."""
    if isinstance(record, Contact):
        stmt = select(AccountContact.account_id).where(
            AccountContact.contact_id == record.id, AccountContact.deleted_at.is_(None)
        )
    else:
        stmt = select(AccountOpportunity.account_id).where(
            AccountOpportunity.opportunity_id == record.id,
            AccountOpportunity.deleted_at.is_(None),
        )
    return list((await db.execute(stmt)).scalars())


async def _set_account(db: AsyncSession, link_model, owner_column, owner_id: int,
                       account_id: Optional[int]) -> None:
    rows = (await db.execute(select(link_model).where(owner_column == owner_id))).scalars().all()
    touched = {account_id}
    target = None
    for row in rows:
        if account_id is not None and row.account_id == account_id:
            target = row
        elif row.deleted_at is None:
            touched.add(row.account_id)
            await db.delete(row)

    if account_id is not None:
        if target is None:
            db.add(link_model(account_id=account_id, **{owner_column.key: owner_id}))
        else:
            # A soft-deleted link to this account already exists (data
            # imported from Rails can contain them). Revive it: inserting a
            # second row would break the unique (account, record) constraint.
            target.deleted_at = None

    await recount_accounts(db, touched)


async def set_contact_account(
    db: AsyncSession, contact_id: int, account_id: Optional[int]
) -> None:
    """
    Rails: contact.account = account  (Contact has_one :account)

    Make `account_id` the contact's only account, or remove the contact from
    its account when `account_id` is None. Links are deleted outright, not
    soft-deleted: soft-deleting them is what made moving a contact back to a
    previous account crash on the unique constraint.
    """
    await _set_account(db, AccountContact, AccountContact.contact_id, contact_id, account_id)


async def set_opportunity_account(
    db: AsyncSession, opportunity_id: int, account_id: Optional[int]
) -> None:
    """Rails: opportunity.account = account  (Opportunity has_one :account)"""
    await _set_account(
        db, AccountOpportunity, AccountOpportunity.opportunity_id, opportunity_id, account_id
    )


async def link_opportunity_contact(
    db: AsyncSession, opportunity_id: int, contact_id: int
) -> None:
    """Rails: opportunity.contacts << contact (shovel operator)"""
    row = (
        await db.execute(
            select(ContactOpportunity).where(
                ContactOpportunity.opportunity_id == opportunity_id,
                ContactOpportunity.contact_id == contact_id,
            )
        )
    ).scalar_one_or_none()
    if row is None:
        db.add(ContactOpportunity(contact_id=contact_id, opportunity_id=opportunity_id))
    else:
        row.deleted_at = None


# ---------------------------------------------------------------------------
# Business address
# Rails: accepts_nested_attributes_for :business_address, allow_destroy: true
# ---------------------------------------------------------------------------
async def replace_business_address(
    db: AsyncSession, owner: Entity, address: Optional[AddressCreate]
) -> None:
    """Replace the owner's business address, or remove it when `address` is None."""
    owner_type = type(owner).__name__
    await db.execute(
        delete(Address).where(
            Address.addressable_type == owner_type,
            Address.addressable_id == owner.id,
            Address.address_type == "Business",
        )
    )
    if address is not None:
        db.add(
            Address(
                addressable_type=owner_type,
                addressable_id=owner.id,
                **address.model_dump(),
            )
        )


async def copy_business_address(db: AsyncSession, source: Entity, target: Entity) -> None:
    """Rails: Contact.create_for(lead) copies the lead's business address."""
    address = (
        await db.execute(
            select(Address).where(
                Address.addressable_type == type(source).__name__,
                Address.addressable_id == source.id,
                Address.address_type == "Business",
                Address.deleted_at.is_(None),
            )
        )
    ).scalars().first()
    if address is None:
        return
    db.add(
        Address(
            addressable_type=type(target).__name__,
            addressable_id=target.id,
            address_type="Business",
            street1=address.street1,
            street2=address.street2,
            city=address.city,
            state=address.state,
            zipcode=address.zipcode,
            country=address.country,
            full_address=address.full_address,
        )
    )


# ---------------------------------------------------------------------------
# Pagination
# ---------------------------------------------------------------------------
async def count_rows(db: AsyncSession, stmt) -> int:
    """Rails: @records.total_entries (will_paginate)"""
    return (await db.execute(select(func.count()).select_from(stmt.subquery()))).scalar_one()


# ---------------------------------------------------------------------------
# vCard export
# Rails: helpers.vcard_for(record)
# ---------------------------------------------------------------------------
def vcard_escape(value: object) -> str:
    """
    Escape a value for a vCard 3.0 property (RFC 2426 section 4).

    Without this, a name or title containing a line break could add its own
    properties to the card (a planted EMAIL line, for example), and a comma
    or semicolon would split a field in two.
    """
    text = str(value)
    return (
        text.replace("\\", "\\\\")
        .replace("\r\n", "\\n")
        .replace("\n", "\\n")
        .replace("\r", "\\n")
        .replace(";", "\\;")
        .replace(",", "\\,")
    )


def vcard_filename_header(name: str) -> str:
    """
    Content-Disposition for a download named after a person.

    HTTP headers carry Latin-1 only. The first version put the raw name in
    the header, so "Łukasz" or "王伟" crashed the request, and a double quote
    in a name could end the filename early. This sends a plain ASCII
    fallback plus the real name percent-encoded (RFC 6266 / RFC 5987), which
    browsers prefer when present.
    """
    full = f"{name or 'contact'}.vcf"
    ascii_name = "".join(
        ch if ch.isascii() and (ch.isalnum() or ch in " ._-") else "_" for ch in full
    ).strip() or "contact.vcf"
    return f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(full, safe='')}"


def build_vcard(lines: Iterable[tuple[str, object]]) -> str:
    """Join (property, value) pairs into a vCard, skipping empty values."""
    body = [f"{prop}:{value}" for prop, value in lines if value]
    return "\r\n".join(["BEGIN:VCARD", "VERSION:3.0", *body, "END:VCARD"])
