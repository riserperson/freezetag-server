"""Data model.

A Product is a kind of thing (one per barcode, or a named thing with no
barcode, like leftovers). An Item is one physical package in the freezer,
identified by the RFID sticker on it. Taking an item out sets removed_at
rather than deleting it, so there is a history.
"""
from datetime import date, datetime, timezone
from typing import Optional

import sqlalchemy as sa
import sqlalchemy.orm as so
from werkzeug.security import check_password_hash, generate_password_hash

from app import db


# Printed "dish cards" for homemade food carry a Code 128 barcode of this
# prefix plus the product id, e.g. FT000012. Real retail barcodes are digits.
CARD_PREFIX = "FT"


def card_code(product_id):
    return f"{CARD_PREFIX}{product_id:06d}"


def is_card_code(code):
    return bool(code) and code.upper().startswith(CARD_PREFIX) and code[len(CARD_PREFIX):].isdigit()


def utcnow():
    return datetime.now(timezone.utc)


def iso(dt):
    if dt is None:
        return None
    if dt.tzinfo is None:  # SQLite drops tz info; values are stored as UTC
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.isoformat()


class User(db.Model):
    """Someone who can sign in to the web pages. Created with `flask create-user`."""
    id: so.Mapped[int] = so.mapped_column(primary_key=True)
    username: so.Mapped[str] = so.mapped_column(sa.String(64), unique=True)
    password_hash: so.Mapped[str] = so.mapped_column(sa.String(256))

    def set_password(self, password):
        self.password_hash = generate_password_hash(password)

    def check_password(self, password):
        return check_password_hash(self.password_hash, password)


class Category(db.Model):
    id: so.Mapped[int] = so.mapped_column(primary_key=True)
    name: so.Mapped[str] = so.mapped_column(sa.String(64), unique=True)

    products: so.Mapped[list["Product"]] = so.relationship(back_populates="category")

    def to_dict(self):
        return {"id": self.id, "name": self.name}


class Product(db.Model):
    id: so.Mapped[int] = so.mapped_column(primary_key=True)
    barcode: so.Mapped[Optional[str]] = so.mapped_column(sa.String(32), unique=True)
    name: so.Mapped[str] = so.mapped_column(sa.String(200))
    brand: so.Mapped[Optional[str]] = so.mapped_column(sa.String(200))
    image_url: so.Mapped[Optional[str]] = so.mapped_column(sa.String(500))
    category_id: so.Mapped[Optional[int]] = so.mapped_column(
        sa.ForeignKey("category.id", ondelete="SET NULL"), index=True
    )
    created_at: so.Mapped[datetime] = so.mapped_column(sa.DateTime(timezone=True), default=utcnow)

    category: so.Mapped[Optional[Category]] = so.relationship(back_populates="products")
    items: so.Mapped[list["Item"]] = so.relationship(back_populates="product")

    @property
    def is_card(self):
        """A homemade dish with a printed card (its barcode is our own code)."""
        return is_card_code(self.barcode)

    @property
    def homemade(self):
        """No retail barcode: leftovers, stews, things named by hand."""
        return self.barcode is None or self.is_card

    def to_dict(self):
        return {
            "id": self.id,
            "barcode": self.barcode,
            "name": self.name,
            "brand": self.brand,
            "image_url": self.image_url,
            "category": self.category.to_dict() if self.category else None,
        }


class Item(db.Model):
    id: so.Mapped[int] = so.mapped_column(primary_key=True)
    # RFID UID as uppercase hex. Not unique: a sticker could be reused once
    # its item is out. At most one *active* item per tag is enforced in code.
    # Null for items added by hand on the web pages, which have no sticker.
    tag: so.Mapped[Optional[str]] = so.mapped_column(sa.String(32), index=True)
    product_id: so.Mapped[int] = so.mapped_column(sa.ForeignKey("product.id"), index=True)
    added_at: so.Mapped[datetime] = so.mapped_column(sa.DateTime(timezone=True), default=utcnow)
    removed_at: so.Mapped[Optional[datetime]] = so.mapped_column(sa.DateTime(timezone=True), index=True)
    use_by: so.Mapped[Optional[date]] = so.mapped_column(sa.Date)
    notes: so.Mapped[Optional[str]] = so.mapped_column(sa.Text)
    # Who put it in from the web pages. Null for items added by the Pi.
    added_by_id: so.Mapped[Optional[int]] = so.mapped_column(
        sa.ForeignKey("user.id", ondelete="SET NULL")
    )

    product: so.Mapped[Product] = so.relationship(back_populates="items")
    added_by: so.Mapped[Optional[User]] = so.relationship()

    @property
    def overdue(self):
        return self.use_by is not None and self.use_by < date.today()

    @property
    def in_freezer(self):
        return self.removed_at is None

    def to_dict(self):
        return {
            "id": self.id,
            "tag": self.tag,
            "product": self.product.to_dict(),
            "added_at": iso(self.added_at),
            "removed_at": iso(self.removed_at),
            "in_freezer": self.in_freezer,
            "use_by": self.use_by.isoformat() if self.use_by else None,
            "notes": self.notes,
            "added_by": self.added_by.username if self.added_by else None,
        }
