# schemas/common.py
# ---------------------------------------------------------------------------
# Pieces shared by the four entity schemas.
# ---------------------------------------------------------------------------

from decimal import Decimal
from typing import Annotated, ClassVar, FrozenSet, Optional

from pydantic import BaseModel, EmailStr, Field, model_validator

# ---------------------------------------------------------------------------
# Column-sized types
# Each matches the column it is stored in, so a value that would overflow the
# column is a 422 from the API instead of a database error (a 500) later.
# SQLite does not enforce lengths; PostgreSQL does.
# ---------------------------------------------------------------------------

# Rails schema: t.string "email", limit: 254 (accounts, contacts, leads)
Email = Annotated[EmailStr, Field(max_length=254)]

# Rails schema: t.decimal "amount" / "discount", precision: 12, scale: 2
Money = Annotated[Decimal, Field(ge=0, max_digits=12, decimal_places=2)]

# Rails schema: t.decimal "latitude" / "longitude", precision: 10, scale: 6
Latitude = Annotated[Decimal, Field(ge=-90, le=90, max_digits=10, decimal_places=6)]
Longitude = Annotated[Decimal, Field(ge=-180, le=180, max_digits=10, decimal_places=6)]


class PatchModel(BaseModel):
    """
    Base for PATCH bodies.

    Three cases have to stay distinct:
      - field left out        → leave the stored value alone
      - field sent as null    → clear the stored value
      - field sent with value → replace the stored value

    Routers therefore apply `model_dump(exclude_unset=True)`. (The first
    version used exclude_none, which treated "null" as "left out", so nothing
    could ever be cleared.) Fields whose column is NOT NULL are listed in
    `not_nullable`; sending null for one of those is a validation error.
    """

    not_nullable: ClassVar[FrozenSet[str]] = frozenset()

    @model_validator(mode="after")
    def _reject_null_for_required_columns(self):
        nulled = sorted(
            name
            for name in self.model_fields_set
            if name in self.not_nullable and getattr(self, name) is None
        )
        if nulled:
            raise ValueError(f"{', '.join(nulled)} cannot be null")
        return self


def normalize_website(value: Optional[str]) -> Optional[str]:
    """
    Rails: validates :website, format: { with: URI_REGEXP }, allow_blank: true
    Prefix with https:// when no scheme is given, then check the result still
    fits the 64-character column. (The length used to be checked before the
    prefix was added, so a 60-character host name overflowed the column.)
    """
    if not value:
        return value
    if not value.startswith(("http://", "https://", "ftp://")):
        value = f"https://{value}"
    if len(value) > 64:
        raise ValueError("Website must be at most 64 characters including the scheme")
    return value
