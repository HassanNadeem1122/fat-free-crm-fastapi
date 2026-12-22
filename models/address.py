# models/address.py
# ---------------------------------------------------------------------------
# Rails source: app/models/polymorphic/address.rb
# Schema source: db/schema.rb  (create_table "addresses")
#
# Rails → SQLAlchemy pattern map:
#   belongs_to :addressable, polymorphic: true → addressable_type + addressable_id
#   has_one :business_address, as: :addressable,
#           -> { where(address_type: "Business") }
#                                               → relationship(primaryjoin=...) on
#                                                 Contact and Lead
#   acts_as_paranoid                            → nullable deleted_at
#
# A polymorphic reference cannot be a real foreign key (it points at a
# different table depending on addressable_type), so, as in Rails, the
# database does not enforce it. The application only ever writes it through
# routers/common.py:replace_business_address.
#
# The first version of this port imported "models.polymorphic_address" from
# the contacts router without the file existing, so any contact created with
# an address returned a 500.
# ---------------------------------------------------------------------------

from __future__ import annotations

from datetime import datetime
from typing import Optional

from sqlalchemy import DateTime, Index, Integer, String, func
from sqlalchemy.orm import Mapped, mapped_column

from database import Base, BigIntPK


class Address(Base):
    """Rails: class Address < ActiveRecord::Base (polymorphic)."""

    __tablename__ = "addresses"

    id: Mapped[int] = mapped_column(BigIntPK, primary_key=True, autoincrement=True)

    street1: Mapped[Optional[str]] = mapped_column(String(255))
    street2: Mapped[Optional[str]] = mapped_column(String(255))
    city: Mapped[Optional[str]] = mapped_column(String(64))
    state: Mapped[Optional[str]] = mapped_column(String(64))
    zipcode: Mapped[Optional[str]] = mapped_column(String(16))
    country: Mapped[Optional[str]] = mapped_column(String(64))
    full_address: Mapped[Optional[str]] = mapped_column(String(255))

    # Rails: "Business" | "Billing" | "Shipping"
    address_type: Mapped[Optional[str]] = mapped_column(String(16))

    # Rails: belongs_to :addressable, polymorphic: true
    addressable_type: Mapped[Optional[str]] = mapped_column(String(255))
    addressable_id: Mapped[Optional[int]] = mapped_column(Integer)

    created_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
    deleted_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        Index(
            "index_addresses_on_addressable_id_and_addressable_type",
            "addressable_id",
            "addressable_type",
        ),
    )

    def __repr__(self) -> str:
        return (
            f"<Address id={self.id} {self.addressable_type}#{self.addressable_id} "
            f"type={self.address_type!r}>"
        )
