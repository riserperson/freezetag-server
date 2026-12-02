import hmac
import re
from datetime import date

from flask import Blueprint, abort, current_app, jsonify, request
from sqlalchemy import func, or_, select

from app import db
from app.lookup import lookup_barcode
from app.models import (CARD_PREFIX, Category, Item, Product, card_code, is_card_code,
                        iso, utcnow)

UNLABELED = "Unlabeled item"

bp = Blueprint("api", __name__)


# --- helpers -----------------------------------------------------------------

@bp.before_request
def require_api_key():
    if request.method == "OPTIONS":
        return ("", 204)
    key = current_app.config.get("API_KEY")
    if not key:
        return None
    sent = request.headers.get("X-API-Key", "")
    if not hmac.compare_digest(sent.encode(), key.encode()):
        abort(401, "Missing or wrong X-API-Key header.")


def body():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        abort(400, "Expected a JSON object body.")
    return data


def normalize_tag(raw):
    tag = re.sub(r"[^0-9A-Fa-f]", "", str(raw or "")).upper()
    if not tag:
        abort(400, "tag is required (hex RFID UID).")
    return tag


def normalize_barcode(raw):
    code = re.sub(r"\s", "", str(raw or ""))
    if is_card_code(code):
        code = code.upper()
    return code or None


def parse_date(raw, field):
    if raw in (None, ""):
        return None
    try:
        return date.fromisoformat(raw)
    except (TypeError, ValueError):
        abort(400, f"{field} must be an ISO date (YYYY-MM-DD).")


def get_or_404(model, id_):
    try:
        id_ = int(id_)
    except (TypeError, ValueError):
        abort(400, f"{model.__name__} id must be a number.")
    obj = db.session.get(model, id_)
    if obj is None:
        abort(404, f"{model.__name__} {id_} not found.")
    return obj


def check_category(category_id):
    if category_id is not None:
        get_or_404(Category, category_id)
    return category_id


def active_item_for_tag(tag):
    return db.session.scalar(
        select(Item).where(Item.tag == tag, Item.removed_at.is_(None))
    )


# --- the Pi's two calls ------------------------------------------------------

@bp.post("/taps")
def tap():
    """An RFID tag was tapped. If it's in the freezer, check it out."""
    tag = normalize_tag(body().get("tag"))
    item = active_item_for_tag(tag)
    if item is None:
        return {"action": "unknown_tag", "tag": tag}
    item.removed_at = utcnow()
    db.session.commit()
    return {"action": "removed", "item": item.to_dict()}


@bp.post("/items")
def create_item():
    """Put a tagged item in the freezer.

    Identify the product by `barcode` (looked up or created), `product_id`,
    or `name` (for things without a barcode). With none of these, the item
    is filed under a placeholder to be named later from the app.
    """
    item, created = add_item(body())
    return {"item": item.to_dict(), "product_created": created}, 201


def add_item(data, user=None, require_tag=True):
    """Shared by the API and the web form. Aborts with 400/404/409 on bad input.

    The Pi always sends a tag. Items added by hand on the web have none.
    """
    tag = None
    if require_tag or data.get("tag"):
        tag = normalize_tag(data.get("tag"))
        if active_item_for_tag(tag):
            abort(409, f"Tag {tag} is already on an item in the freezer.")

    product, created = resolve_product(data)
    item = Item(
        tag=tag,
        product=product,
        use_by=parse_date(data.get("use_by"), "use_by"),
        notes=(data.get("notes") or None),
        added_by=user,
    )
    db.session.add(item)
    db.session.commit()
    return item, created


def resolve_product(data):
    category_id = check_category(data.get("category_id"))
    name = (data.get("name") or "").strip()
    if data.get("product_id") is not None:
        return get_or_404(Product, data["product_id"]), False

    barcode = normalize_barcode(data.get("barcode"))
    if barcode:
        product = db.session.scalar(select(Product).where(Product.barcode == barcode))
        if product:
            if product.category_id is None and category_id is not None:
                product.category_id = category_id
            return product, False
        if is_card_code(barcode):
            abort(404, "That dish card isn't in use any more. Print a new one from the Cards page.")
        info = None
        if current_app.config.get("BARCODE_LOOKUP"):
            info = lookup_barcode(barcode)
        info = info or {"name": f"Unknown item ({barcode})"}
        if name:  # a name typed by a person beats the lookup
            info["name"] = name
        product = Product(barcode=barcode, category_id=category_id, **info)
        db.session.add(product)
        return product, True

    return named_product(name or UNLABELED, category_id)


def homemade_filter():
    return or_(Product.barcode.is_(None), Product.barcode.like(CARD_PREFIX + "%"))


def named_product(name, category_id=None):
    """Find or create the homemade (no retail barcode) product with this name,
    case-insensitively."""
    product = db.session.scalar(
        select(Product).where(homemade_filter(), func.lower(Product.name) == name.lower())
        .order_by(Product.barcode.is_(None))  # prefer the one with a card
    )
    if product:
        if product.category_id is None and category_id is not None:
            product.category_id = category_id
        return product, False
    product = Product(name=name, category_id=category_id)
    db.session.add(product)
    return product, True


def make_card(name, category_id=None, commit=True):
    """Give the homemade product with this name a dish-card barcode."""
    name = (name or "").strip()
    if not name:
        abort(400, "Type the dish's name.")
    if name.lower() == UNLABELED.lower():
        abort(400, f"Pick a real name, not {UNLABELED}.")
    product, _ = named_product(name, category_id)
    if product.barcode is None:
        db.session.flush()  # get an id
        product.barcode = card_code(product.id)
    if commit:
        db.session.commit()
    return product


@bp.get("/quick-picks")
def quick_picks():
    """Homemade things to offer as one-tap buttons on the Pi, most recently
    used first. Dishes with cards but no items yet come last."""
    limit = min(request.args.get("limit", 6, type=int), 20)
    last_used = func.max(Item.added_at)
    q = (
        select(Product)
        .outerjoin(Item, Item.product_id == Product.id)
        .where(homemade_filter(), func.lower(Product.name) != UNLABELED.lower())
        .group_by(Product.id)
        .order_by(last_used.is_(None), last_used.desc(), Product.name)
        .limit(limit)
    )
    return jsonify([{"id": p.id, "name": p.name} for p in db.session.scalars(q)])


# --- items -------------------------------------------------------------------

@bp.get("/items")
def list_items():
    status = request.args.get("status", "in")
    q = select(Item).join(Item.product)
    if status == "in":
        q = q.where(Item.removed_at.is_(None)).order_by(Item.added_at.desc())
    elif status == "out":
        q = q.where(Item.removed_at.is_not(None)).order_by(Item.removed_at.desc())
    elif status == "all":
        q = q.order_by(Item.added_at.desc())
    else:
        abort(400, "status must be in, out or all.")
    return jsonify([i.to_dict() for i in db.session.scalars(q)])


@bp.get("/items/<int:item_id>")
def get_item(item_id):
    return get_or_404(Item, item_id).to_dict()


@bp.patch("/items/<int:item_id>")
def update_item(item_id):
    item = get_or_404(Item, item_id)
    data = body()
    if "product_id" in data:
        item.product = get_or_404(Product, data["product_id"])
    if "use_by" in data:
        item.use_by = parse_date(data["use_by"], "use_by")
    if "notes" in data:
        item.notes = data["notes"]
    db.session.commit()
    return item.to_dict()


@bp.post("/items/<int:item_id>/restore")
def restore_item(item_id):
    """Undo a check-out (e.g. tapped by accident)."""
    item = get_or_404(Item, item_id)
    if item.removed_at is None:
        return item.to_dict()
    other = item.tag and active_item_for_tag(item.tag)
    if other:
        abort(409, f"Tag {item.tag} is now on another item in the freezer.")
    item.removed_at = None
    db.session.commit()
    return item.to_dict()


@bp.delete("/items/<int:item_id>")
def delete_item(item_id):
    """Delete outright (a mistake), as opposed to taking it out."""
    db.session.delete(get_or_404(Item, item_id))
    db.session.commit()
    return "", 204


@bp.get("/inventory")
def inventory():
    """What's in the freezer, one row per product with a count."""
    q = (
        select(Product, func.count(Item.id), func.min(Item.added_at))
        .join(Item.product)
        .where(Item.removed_at.is_(None))
        .group_by(Product.id)
        .order_by(Product.name)
    )
    return jsonify([
        {"product": p.to_dict(), "count": n, "oldest_added_at": iso(oldest)}
        for p, n, oldest in db.session.execute(q)
    ])


# --- products ----------------------------------------------------------------

@bp.get("/products")
def list_products():
    q = select(Product).order_by(Product.name)
    return jsonify([p.to_dict() for p in db.session.scalars(q)])


@bp.get("/products/<int:product_id>")
def get_product(product_id):
    return get_or_404(Product, product_id).to_dict()


@bp.patch("/products/<int:product_id>")
def update_product(product_id):
    product = get_or_404(Product, product_id)
    data = body()
    if "name" in data:
        name = (data["name"] or "").strip()
        if not name:
            abort(400, "name can't be empty.")
        product.name = name
    if "brand" in data:
        product.brand = data["brand"]
    if "category_id" in data:
        product.category_id = check_category(data["category_id"])
    db.session.commit()
    return product.to_dict()


# --- categories --------------------------------------------------------------

@bp.get("/categories")
def list_categories():
    q = select(Category).order_by(Category.name)
    return jsonify([c.to_dict() for c in db.session.scalars(q)])


def category_name(data):
    name = (data.get("name") or "").strip()
    if not name:
        abort(400, "name is required.")
    clash = db.session.scalar(select(Category).where(func.lower(Category.name) == name.lower()))
    return name, clash


@bp.post("/categories")
def create_category():
    name, clash = category_name(body())
    if clash:
        return clash.to_dict(), 200
    cat = Category(name=name)
    db.session.add(cat)
    db.session.commit()
    return cat.to_dict(), 201


@bp.patch("/categories/<int:category_id>")
def update_category(category_id):
    cat = get_or_404(Category, category_id)
    name, clash = category_name(body())
    if clash and clash.id != cat.id:
        abort(409, f"A category called {clash.name} already exists.")
    cat.name = name
    db.session.commit()
    return cat.to_dict()


@bp.delete("/categories/<int:category_id>")
def delete_category(category_id):
    cat = get_or_404(Category, category_id)
    for p in cat.products:
        p.category_id = None
    db.session.delete(cat)
    db.session.commit()
    return "", 204
