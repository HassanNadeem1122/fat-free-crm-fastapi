# models/lead.py
# ---------------------------------------------------------------------------
# Rails source: app/models/entities/lead.rb
# Schema source: db/schema.rb (create_table "leads")
#
# Rails → SQLAlchemy pattern map:
#   belongs_to :user, optional: true          → nullable FK to users
#   belongs_to :campaign, optional: true      → plain integer (campaigns are not ported)
#   belongs_to :assignee, FK: assigned_to     → nullable FK to users
#   has_one :contact, dependent: :nullify     → on destroy, nullify lead_id in contacts
#   has_one :business_address               → filtered relationship
#   serialize :subscribed_users             → JSON Text
#   accepts_nested_attributes_for :business_address → router/schema handles
#   scope :state (filters w/ "other" NULL)  → classmethod with optional NULL
#   scope :created_by                       → classmethod
#   scope :assigned_to                      → classmethod
#   scope :text_search                      → ILIKE search
#   subscribed_users (serialized Array)     → after_insert hook stores the creator (this port's own)
#   LeadsController#promote (lead → contact) → routers/leads.py:convert_lead
#   Lead status values from Settings        → LeadStatus enum
#   deleted_at (column unused upstream)    → soft delete, this port's own
#
# Not ported: campaigns (campaign_id is kept as a plain integer), tasks,
# emails, comments (comment_body on create is rejected, not stored), and the
# upstream columns zoom, teams, signal, instagram, mastodon, bluesky.
#
# Loading: every relationship is lazy="raise"; see models/account.py.
# ---------------------------------------------------------------------------

from __future__ import annotations

import json
from datetime import datetime
from enum import Enum
from typing import TYPE_CHECKING, Optional

from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
    and_,
    event,
    func,
    or_,
    select,
)
from sqlalchemy.orm import Mapped, foreign, mapped_column, relationship

from database import LIKE_ESCAPE, Base, BigIntPK, like_contains, utcnow

from .address import Address

if TYPE_CHECKING:
    from .contact import Contact


# ---------------------------------------------------------------------------
# Rails: Setting.unroll(:lead_status)
# Typical Fat Free CRM lead status values:
# ---------------------------------------------------------------------------
class LeadStatus(str, Enum):
    """
    Rails: Setting.unroll(:lead_status).
    The values are the defaults in upstream's config/settings.default.yml
    (checked against commit 6ac8d4f; tests/test_regressions.py pins them).
    Stored as a String(32) in the DB, validated at the Pydantic layer.
    """
    NEW = "new"
    CONTACTED = "contacted"
    CONVERTED = "converted"
    REJECTED = "rejected"


# ---------------------------------------------------------------------------
# Rails: Setting.unroll(:lead_source) — same values shared with contacts
# ---------------------------------------------------------------------------
class LeadSource(str, Enum):
    """Defaults from upstream's config/settings.default.yml (lead_source)."""
    CAMPAIGN = "campaign"
    COLD_CALL = "cold_call"
    CONFERENCE = "conference"
    ONLINE = "online"
    REFERRAL = "referral"
    SELF = "self"
    WEB = "web"
    WORD_OF_MOUTH = "word_of_mouth"
    OTHER = "other"


# ---------------------------------------------------------------------------
# Lead model
# Rails: class Lead < ActiveRecord::Base
# ---------------------------------------------------------------------------
class Lead(Base):
    """
    Mirrors the Rails Lead entity.

    Key business rules:
      - A lead can be "converted" to a Contact (with optional Account + Opportunity).
        Rails: LeadsController#promote creates the linked contact and sets status="converted".
        Python: routers/leads.py:convert_lead.
      - rating: integer 0-5 (star rating)
      - do_not_call: boolean flag to prevent phone outreach
      - status can be NULL ("other" in filter scope)
      - subscribed_users: list of user IDs to notify on changes
    """

    __tablename__ = "leads"

    # -------------------------------------------------------------------------
    # Primary key
    # -------------------------------------------------------------------------
    id: Mapped[int] = mapped_column(BigIntPK, primary_key=True, autoincrement=True)

    # -------------------------------------------------------------------------
    # Foreign keys
    # Rails: belongs_to :user, optional: true
    # Rails: belongs_to :campaign, optional: true
    # Rails: belongs_to :assignee, class_name: "User", FK: assigned_to
    # -------------------------------------------------------------------------
    user_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"), index=True
    )
    # No foreign key: the campaigns table is outside the ported modules.
    campaign_id: Mapped[Optional[int]] = mapped_column(Integer, index=True)
    assigned_to: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"), index=True
    )

    # -------------------------------------------------------------------------
    # Name fields
    # Rails: validates :first_name, presence: true, length: { max: 64 }
    # Rails: validates :last_name, presence: true, length: { max: 64 }
    # -------------------------------------------------------------------------
    first_name: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    last_name: Mapped[str] = mapped_column(String(64), nullable=False, default="")

    # -------------------------------------------------------------------------
    # Access / visibility
    # Rails: validates :access, inclusion: %w[Public Private Shared]
    # -------------------------------------------------------------------------
    access: Mapped[str] = mapped_column(String(8), default="Public")

    # -------------------------------------------------------------------------
    # Lead qualification fields
    # -------------------------------------------------------------------------
    title: Mapped[Optional[str]] = mapped_column(String(64))
    company: Mapped[Optional[str]] = mapped_column(String(64))
    source: Mapped[Optional[str]] = mapped_column(String(32))  # LeadSource
    status: Mapped[Optional[str]] = mapped_column(String(32))  # LeadStatus; NULL = "other"
    referred_by: Mapped[Optional[str]] = mapped_column(String(64))

    # -------------------------------------------------------------------------
    # Contact details
    # -------------------------------------------------------------------------
    email: Mapped[Optional[str]] = mapped_column(String(254))
    alt_email: Mapped[Optional[str]] = mapped_column(String(254))
    phone: Mapped[Optional[str]] = mapped_column(String(32))
    mobile: Mapped[Optional[str]] = mapped_column(String(32))

    # -------------------------------------------------------------------------
    # Social / web presence
    # -------------------------------------------------------------------------
    blog: Mapped[Optional[str]] = mapped_column(String(128))
    linkedin: Mapped[Optional[str]] = mapped_column(String(128))
    facebook: Mapped[Optional[str]] = mapped_column(String(128))
    twitter: Mapped[Optional[str]] = mapped_column(String(128))

    # -------------------------------------------------------------------------
    # Lead scoring
    # Rails: validates :rating, numericality: { only_integer: true, gte: 0 }
    # -------------------------------------------------------------------------
    rating: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    # -------------------------------------------------------------------------
    # Outreach control
    # Rails: validates :do_not_call, inclusion: [true, false]
    # -------------------------------------------------------------------------
    do_not_call: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)

    # -------------------------------------------------------------------------
    # Notes
    # -------------------------------------------------------------------------
    background_info: Mapped[Optional[str]] = mapped_column(String(255))

    # -------------------------------------------------------------------------
    # serialize :subscribed_users, type: Array
    # -------------------------------------------------------------------------
    subscribed_users: Mapped[Optional[str]] = mapped_column(Text)

    # -------------------------------------------------------------------------
    # Soft delete (this port's own; upstream deletes the row)
    # -------------------------------------------------------------------------
    deleted_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))

    # -------------------------------------------------------------------------
    # Timestamps
    # -------------------------------------------------------------------------
    created_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    # =========================================================================
    # Relationships
    # =========================================================================

    # Rails: has_one :contact, dependent: :nullify
    # On lead destroy, contact.lead_id is set to NULL (not cascaded).
    contact: Mapped[Optional["Contact"]] = relationship(
        "Contact",
        foreign_keys="[Contact.lead_id]",
        back_populates="lead",
        uselist=False,
        lazy="raise",
    )

    # Rails: has_one :business_address, -> { where(address_type: "Business") },
    #        as: :addressable, class_name: "Address"
    business_address: Mapped[Optional["Address"]] = relationship(
        Address,
        primaryjoin=lambda: and_(
            foreign(Address.addressable_id) == Lead.id,
            Address.addressable_type == "Lead",
            Address.address_type == "Business",
            Address.deleted_at.is_(None),
        ),
        viewonly=True,
        uselist=False,
        lazy="raise",
    )

    # =========================================================================
    # Business logic
    # =========================================================================

    @property
    def full_name(self) -> str:
        """Rails: def full_name; "#{first_name} #{last_name}".strip; end"""
        return f"{self.first_name or ''} {self.last_name or ''}".strip()

    @property
    def is_converted(self) -> bool:
        """Rails: lead.converted? → status == 'converted'"""
        return self.status == LeadStatus.CONVERTED

    @property
    def is_deleted(self) -> bool:
        return self.deleted_at is not None

    def soft_delete(self) -> None:
        """
        Rails: lead.destroy removes the row. Here it sets deleted_at.
        IMPORTANT: Rails also nullifies lead_id on the associated contact.
        Router must handle: contact.lead_id = None after this call.
        """
        self.deleted_at = utcnow()

    def restore(self) -> None:
        """Clears deleted_at. This port's own: upstream has no restore."""
        self.deleted_at = None

    def get_subscribed_users(self) -> list:
        """Rails: serialize :subscribed_users, type: Array"""
        if not self.subscribed_users:
            return []
        try:
            return json.loads(self.subscribed_users)
        except (json.JSONDecodeError, TypeError):
            return []

    def set_subscribed_users(self, users: list) -> None:
        self.subscribed_users = json.dumps(users)

    def mark_as_converted(self) -> None:
        """
        Rails: LeadsController#promote calls lead.convert, which sets status to "converted".
        Called after creating a Contact from this lead.
        """
        self.status = LeadStatus.CONVERTED

    # =========================================================================
    # Scope equivalents
    # =========================================================================

    @classmethod
    def scope_active(cls):
        """Excludes soft-deleted records (soft delete is this port's own)."""
        return select(cls).where(cls.deleted_at.is_(None))

    @classmethod
    def state_clause(cls, filters: list, include_null: bool = False):
        """
        Rails: scope :state, lambda { |filters|
          where(['status IN (?)' + (filters.delete('other') ?
            ' OR status IS NULL' : ''), filters])
        }
        The 'other' filter maps to NULL status values.
        include_null=True when the caller passes 'other' in filters.
        Returned as a bare condition so it combines with other filters.
        """
        if include_null:
            return or_(cls.status.in_(filters), cls.status.is_(None))
        return cls.status.in_(filters)

    @classmethod
    def scope_state(cls, filters: list, include_null: bool = False):
        """Rails: Lead.state(filters)"""
        return cls.scope_active().where(cls.state_clause(filters, include_null))

    @classmethod
    def scope_created_by(cls, user_id: int):
        """Rails: scope :created_by, ->(user) { where(user_id: user.id) }"""
        return cls.scope_active().where(cls.user_id == user_id)

    @classmethod
    def scope_assigned_to(cls, user_id: int):
        """Rails: scope :assigned_to, ->(user) { where(assigned_to: user.id) }"""
        return cls.scope_active().where(cls.assigned_to == user_id)

    @classmethod
    def scope_converted(cls):
        """Rails: where(status: 'converted') — used in reporting."""
        return cls.scope_active().where(cls.status == LeadStatus.CONVERTED)

    @classmethod
    def scope_unassigned(cls):
        """Rails: where(assigned_to: nil)"""
        return cls.scope_active().where(cls.assigned_to.is_(None))

    @classmethod
    def text_search_clause(cls, query: str):
        """
        Rails: scope :text_search — searches first_name, last_name, company, email.
        ILIKE across those columns; % and _ in the query are taken literally.
        Returned as a bare condition so it combines with other filters.
        """
        name = "%".join(like_contains(part)[1:-1] for part in query.split())
        name = f"%{name}%"
        whole = like_contains(query)
        return or_(
            cls.first_name.ilike(name, escape=LIKE_ESCAPE),
            cls.last_name.ilike(name, escape=LIKE_ESCAPE),
            (cls.first_name + " " + cls.last_name).ilike(name, escape=LIKE_ESCAPE),
            (cls.last_name + " " + cls.first_name).ilike(name, escape=LIKE_ESCAPE),
            cls.company.ilike(whole, escape=LIKE_ESCAPE),
            cls.email.ilike(whole, escape=LIKE_ESCAPE),
        )

    @classmethod
    def scope_text_search(cls, query: str):
        """Rails: Lead.text_search(query)"""
        return cls.scope_active().where(cls.text_search_clause(query))

    def __repr__(self) -> str:
        return f"<Lead id={self.id} name={self.full_name!r} status={self.status!r}>"


# ---------------------------------------------------------------------------
# SQLAlchemy event hooks (Rails ActiveRecord callbacks)
# ---------------------------------------------------------------------------

@event.listens_for(Lead, "after_insert")
def lead_after_insert(mapper, connection, target: Lead):
    """
    Not a Rails callback. Upstream adds subscribers through
    EntitiesController#subscribe; this hook is this port's own.
    Initialize subscribed_users with the creator.
    """
    if target.subscribed_users is None and target.user_id:
        connection.execute(
            Lead.__table__.update()
            .where(Lead.__table__.c.id == target.id)
            .values(subscribed_users=json.dumps([target.user_id]))
        )
