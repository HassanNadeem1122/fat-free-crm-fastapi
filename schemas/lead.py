# schemas/lead.py
# ---------------------------------------------------------------------------
# Pydantic v2 schemas for Lead module.
#
# Rails validations → Pydantic v2:
#   validates :first_name, presence: true, length: { max: 64 }
#   validates :last_name,  presence: true, length: { max: 64 }
#   validates :access, inclusion: %w[Public Private Shared]
#   validates :rating, numericality: { only_integer: true, gte: 0 }
#   validates :status, inclusion: %w[new assigned in_process converted recycled dead], allow_nil: true
#   validates :do_not_call, inclusion: [true, false]
#   validates :email, format: /.../
#
# Key business logic:
#   LeadsController#convert → LeadConvert schema handles the conversion payload
#   save_with_permissions   → permission handling in router
#   add_comment_by_user     → comment_body in LeadCreate
# ---------------------------------------------------------------------------

from datetime import date, datetime
from typing import Annotated, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .common import Email, Money, PatchModel
from .contact import AddressCreate, AddressResponse
from .opportunity import OPPORTUNITY_STAGE_VALUES


# ---------------------------------------------------------------------------
# Status and Source literals
# Rails: Setting.unroll(:lead_status), Setting.unroll(:lead_source)
# ---------------------------------------------------------------------------
LEAD_STATUS_VALUES = Literal[
    "new", "assigned", "in_process", "converted", "recycled", "dead"
]
LEAD_SOURCE_VALUES = Literal[
    "cold_call", "existing_customer", "self_generated", "employee",
    "partner", "public_relations", "direct_mail", "conference",
    "trade_show", "web_site", "word_of_mouth", "other",
]


# ---------------------------------------------------------------------------
# Shared base
# ---------------------------------------------------------------------------
class LeadBase(BaseModel):
    """
    Shared fields for Lead Create/Update.
    Rails: attr_accessible whitelist.
    """

    # Rails: validates :first_name, presence: true, length: { max: 64 }
    first_name: str = Field(..., min_length=1, max_length=64)

    # Rails: validates :last_name, presence: true, length: { max: 64 }
    last_name: str = Field(..., min_length=1, max_length=64)

    # Rails: validates :access, inclusion: { in: %w[Public Private Shared] }
    access: Literal["Public", "Private", "Shared"] = "Public"

    title: Optional[str] = Field(None, max_length=64)
    company: Optional[str] = Field(None, max_length=64)

    # Rails: status nil means "other" in the :state scope
    status: Optional[LEAD_STATUS_VALUES] = None  # type: ignore[valid-type]

    source: Optional[LEAD_SOURCE_VALUES] = None  # type: ignore[valid-type]
    referred_by: Optional[str] = Field(None, max_length=64)

    email: Optional[Email] = None
    alt_email: Optional[Email] = None
    phone: Optional[str] = Field(None, max_length=32)
    mobile: Optional[str] = Field(None, max_length=32)

    blog: Optional[str] = Field(None, max_length=128)
    linkedin: Optional[str] = Field(None, max_length=128)
    facebook: Optional[str] = Field(None, max_length=128)
    twitter: Optional[str] = Field(None, max_length=128)

    # Rails: validates :rating, numericality: { only_integer: true, gte: 0 }
    rating: Annotated[int, Field(ge=0, le=5)] = 0

    # Rails: validates :do_not_call, inclusion: [true, false]
    do_not_call: bool = False

    background_info: Optional[str] = Field(None, max_length=255)

    assigned_to: Optional[int] = None
    campaign_id: Optional[int] = None

    # Rails: accepts_nested_attributes_for :business_address
    business_address: Optional[AddressCreate] = None


# ---------------------------------------------------------------------------
# Create schema
# ---------------------------------------------------------------------------
class LeadCreate(LeadBase):
    """
    Schema for POST /leads.
    Rails: LeadsController#create with save_with_permissions.
    The owner (user_id) is taken from the login token, never from the body.
    """

    # Rails: params[:comment_body] → @lead.add_comment_by_user(...)
    # Comments are not ported. The first version accepted this text and threw
    # it away; refusing it is the honest answer until there is somewhere to
    # store it.
    comment_body: Optional[str] = Field(
        None, description="Not supported: comments are not part of this port"
    )

    @field_validator("comment_body")
    @classmethod
    def comments_not_supported(cls, v: Optional[str]) -> Optional[str]:
        if v is not None and v.strip():
            raise ValueError("Comments are not supported by this API; the text would be lost")
        return None


# ---------------------------------------------------------------------------
# Update schema — all fields optional
# ---------------------------------------------------------------------------
class LeadUpdate(PatchModel):
    """Schema for PATCH /leads/{id}. Send null to clear a field."""

    not_nullable = frozenset({"first_name", "last_name", "access", "rating", "do_not_call"})

    first_name: Optional[str] = Field(None, min_length=1, max_length=64)
    last_name: Optional[str] = Field(None, min_length=1, max_length=64)
    access: Optional[Literal["Public", "Private", "Shared"]] = None
    title: Optional[str] = Field(None, max_length=64)
    company: Optional[str] = Field(None, max_length=64)
    status: Optional[LEAD_STATUS_VALUES] = None  # type: ignore[valid-type]
    source: Optional[LEAD_SOURCE_VALUES] = None  # type: ignore[valid-type]
    referred_by: Optional[str] = Field(None, max_length=64)
    email: Optional[Email] = None
    alt_email: Optional[Email] = None
    phone: Optional[str] = Field(None, max_length=32)
    mobile: Optional[str] = Field(None, max_length=32)
    blog: Optional[str] = Field(None, max_length=128)
    linkedin: Optional[str] = Field(None, max_length=128)
    facebook: Optional[str] = Field(None, max_length=128)
    twitter: Optional[str] = Field(None, max_length=128)
    rating: Optional[Annotated[int, Field(ge=0, le=5)]] = None
    do_not_call: Optional[bool] = None
    background_info: Optional[str] = Field(None, max_length=255)
    assigned_to: Optional[int] = None
    campaign_id: Optional[int] = None
    business_address: Optional[AddressCreate] = None


# ---------------------------------------------------------------------------
# Convert schema
# Rails: LeadsController#convert
# The convert action creates a Contact (required), and optionally
# creates/links an Account and Opportunity from the lead data.
# ---------------------------------------------------------------------------
class LeadConvertAccount(BaseModel):
    """
    Rails: params[:account] in convert action.
    Can link to an existing account (by id) or create a new one.
    """
    id: Optional[int] = Field(None, description="Existing account ID to link to")
    name: Optional[str] = Field(None, min_length=1, max_length=64, description="New account name")
    access: Literal["Public", "Private", "Shared"] = "Public"

    @model_validator(mode="after")
    def id_or_name_required(self) -> "LeadConvertAccount":
        """Exactly one of id (link) or name (create) must be given."""
        if (self.id is None) == (self.name is None):
            raise ValueError("Give either an existing account id or a new account name")
        return self


class LeadConvertOpportunity(BaseModel):
    """
    Rails: params[:opportunity] in convert action.
    Creates a new Opportunity linked to the contact + account.
    Validated like any other opportunity: the first version took stage and
    closes_on as free text, so a bad date crashed the request.
    """
    name: str = Field(..., min_length=1, max_length=64)
    stage: Optional[OPPORTUNITY_STAGE_VALUES] = "prospecting"  # type: ignore[valid-type]
    amount: Optional[Money] = None
    probability: Optional[Annotated[int, Field(ge=0, le=100)]] = None
    closes_on: Optional[date] = None


class LeadConvert(BaseModel):
    """
    Rails: LeadsController#convert endpoint payload.
    Converts a Lead into a Contact with optional Account + Opportunity.

    Rails actions preserved:
      1. lead.status = :converted
      2. Create Contact from lead fields
      3. Optionally create/link Account
      4. Optionally create linked Opportunity
    """
    # Rails: lead is identified by URL param, but we allow overrides
    contact_access: Literal["Public", "Private", "Shared"] = "Public"
    contact_assigned_to: Optional[int] = None

    # Rails: params[:account] — optional account creation/linking
    account: Optional[LeadConvertAccount] = Field(
        None, description="Account to create or link during conversion"
    )

    # Rails: params[:opportunity] — optional opportunity creation
    opportunity: Optional[LeadConvertOpportunity] = Field(
        None, description="Opportunity to create during conversion"
    )


# ---------------------------------------------------------------------------
# Nested helpers
# ---------------------------------------------------------------------------
class LeadContactSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    first_name: str
    last_name: str
    email: Optional[str] = None


# ---------------------------------------------------------------------------
# Response schema
# ---------------------------------------------------------------------------
class LeadResponse(BaseModel):
    """
    Full Lead representation.
    Rails: respond_with(@lead) / lead.as_json.
    """

    model_config = ConfigDict(from_attributes=True)

    id: int
    user_id: Optional[int] = None
    campaign_id: Optional[int] = None
    assigned_to: Optional[int] = None
    first_name: str
    last_name: str
    access: str
    title: Optional[str] = None
    company: Optional[str] = None
    source: Optional[str] = None
    status: Optional[str] = None
    referred_by: Optional[str] = None
    email: Optional[str] = None
    alt_email: Optional[str] = None
    phone: Optional[str] = None
    mobile: Optional[str] = None
    blog: Optional[str] = None
    linkedin: Optional[str] = None
    facebook: Optional[str] = None
    twitter: Optional[str] = None
    rating: int
    do_not_call: bool
    background_info: Optional[str] = None
    deleted_at: Optional[datetime] = None
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None

    # Computed
    full_name: Optional[str] = None

    # Relationships
    contact: Optional[LeadContactSummary] = None
    business_address: Optional[AddressResponse] = None

    def model_post_init(self, __context) -> None:
        """Rails: def full_name; '#{first_name} #{last_name}'.strip; end"""
        if self.full_name is None:
            self.full_name = f"{self.first_name or ''} {self.last_name or ''}".strip()


# ---------------------------------------------------------------------------
# List / paginated response
# ---------------------------------------------------------------------------
class LeadList(BaseModel):
    """Rails: @leads = Lead.page(n).per(m)"""
    items: List[LeadResponse]
    total: int
    page: int
    per_page: int
    pages: int
