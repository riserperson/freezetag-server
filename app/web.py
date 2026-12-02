"""Browser pages: sign in, see what's in the freezer, add and edit items,
manage categories, print dish cards. The Pi and the mobile app use /api instead."""
import csv
import functools
import hmac
import io
import secrets
from collections import defaultdict

from barcode import Code128
from barcode.writer import SVGWriter
from flask import (Blueprint, Response, abort, flash, g, redirect, render_template, request,
                   session, url_for)
from sqlalchemy import func, select
from werkzeug.exceptions import HTTPException

from app import db
from app.api import (active_item_for_tag, add_item, get_or_404, make_card, named_product,
                     normalize_tag, parse_date)
from app.models import Category, Item, Product, User, utcnow

bp = Blueprint("web", __name__)


# --- sign-in and CSRF ----------------------------------------------------------

@bp.before_app_request
def load_user():
    uid = session.get("user_id")
    g.user = db.session.get(User, uid) if uid else None


def login_required(view):
    @functools.wraps(view)
    def wrapped(*args, **kwargs):
        if g.user is None:
            return redirect(url_for("web.login", next=request.full_path.rstrip("?")))
        return view(*args, **kwargs)
    return wrapped


def csrf_token():
    if "csrf" not in session:
        session["csrf"] = secrets.token_urlsafe(32)
    return session["csrf"]


@bp.app_context_processor
def template_globals():
    return {"csrf_token": csrf_token}


@bp.before_request
def check_csrf():
    if request.method == "POST":
        sent = request.form.get("csrf_token", "")
        expected = session.get("csrf", "")
        if not expected or not hmac.compare_digest(sent.encode(), expected.encode()):
            abort(400, "The form expired. Go back, reload the page and try again.")


def safe_next(target):
    # Only redirect within this site.
    if target and target.startswith("/") and not target.startswith("//"):
        return target
    return url_for("web.index")


@bp.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        user = db.session.scalar(select(User).where(func.lower(User.username) == username.lower()))
        if user and user.check_password(request.form.get("password", "")):
            session.clear()
            session["user_id"] = user.id
            session.permanent = True
            return redirect(safe_next(request.args.get("next")))
        flash("Wrong username or password.", "danger")
    return render_template("login.html")


@bp.post("/logout")
def logout():
    session.clear()
    return redirect(url_for("web.login"))


# --- helpers ---------------------------------------------------------------------

def all_categories():
    return db.session.scalars(select(Category).order_by(Category.name)).all()


def category_from_form(form):
    """Return a category id from the select, creating one if 'new' was picked."""
    choice = form.get("category_id", "")
    if choice == "new":
        name = form.get("new_category", "").strip()
        if not name:
            abort(400, "Type a name for the new category.")
        return category_by_name(name)
    return int(choice) if choice.isdigit() else None


def category_by_name(name):
    """Id of the category with this name (case-insensitive), creating it if needed."""
    cat = db.session.scalar(select(Category).where(func.lower(Category.name) == name.lower()))
    if cat is None:
        cat = Category(name=name)
        db.session.add(cat)
        db.session.flush()
    return cat.id


def drop_if_orphan(product):
    """Remove a no-barcode product nothing points at any more."""
    if product.barcode is None and not product.items:
        db.session.delete(product)


# --- the freezer -----------------------------------------------------------------

@bp.get("/")
@login_required
def index():
    q = request.args.get("q", "").strip()
    stmt = (
        select(Item).join(Item.product)
        .where(Item.removed_at.is_(None))
        .order_by(func.lower(Product.name), Item.added_at)
    )
    if q:
        stmt = stmt.where(Product.name.ilike(f"%{q}%") | Item.notes.ilike(f"%{q}%"))
    items = db.session.scalars(stmt).all()

    groups = defaultdict(list)
    for item in items:
        groups[item.product.category].append(item)
    named = sorted((c for c in groups if c), key=lambda c: c.name.lower())
    sections = [(c.name, c.id, groups[c]) for c in named]
    if None in groups:
        sections.append(("No category", None, groups[None]))
    overdue = sum(1 for i in items if i.overdue)
    return render_template("index.html", sections=sections, total=len(items),
                           overdue=overdue, q=q)


@bp.get("/history")
@login_required
def history():
    stmt = (select(Item).where(Item.removed_at.is_not(None))
            .order_by(Item.removed_at.desc()).limit(100))
    return render_template("history.html", items=db.session.scalars(stmt).all())


# --- items -----------------------------------------------------------------------

@bp.route("/items/new", methods=["GET", "POST"])
@login_required
def new_item():
    form = request.form if request.method == "POST" else request.args
    if request.method == "POST":
        try:
            data = {
                "name": form.get("name"),
                "barcode": form.get("barcode"),
                "category_id": category_from_form(form),
                "use_by": form.get("use_by"),
                "notes": form.get("notes", "").strip(),
            }
            item, _ = add_item(data, user=g.user, require_tag=False)
        except HTTPException as e:
            db.session.rollback()
            flash(e.description, "danger")
        else:
            flash(f"Added {item.product.name}.", "success")
            if form.get("another"):
                return redirect(url_for("web.new_item", category_id=item.product.category_id or ""))
            return redirect(url_for("web.index"))
    products = db.session.scalars(select(Product).order_by(Product.name)).all()
    return render_template("item_form.html", item=None, form=form,
                           categories=all_categories(), products=products)


@bp.route("/items/<int:item_id>", methods=["GET", "POST"])
@login_required
def edit_item(item_id):
    item = get_or_404(Item, item_id)
    form = request.form
    if request.method == "POST":
        try:
            name = form.get("name", "").strip()
            if not name:
                abort(400, "Name can't be empty.")
            category_id = category_from_form(form)
            old = item.product
            if name != old.name:
                if old.barcode and not old.is_card:
                    old.name = name  # rename the retail product everywhere
                else:
                    # Leftovers etc.: move just this item to a product with the new name.
                    item.product, _ = named_product(name)
                    db.session.flush()
                    drop_if_orphan(old)
            item.product.category_id = category_id
            raw_tag = form.get("tag", "").strip()
            tag = normalize_tag(raw_tag) if raw_tag else None
            if tag and tag != item.tag and item.in_freezer:
                clash = active_item_for_tag(tag)
                if clash and clash.id != item.id:
                    abort(409, f"Tag {tag} is already on {clash.product.name}.")
            item.tag = tag
            item.use_by = parse_date(form.get("use_by"), "Use by")
            item.notes = form.get("notes", "").strip() or None
            db.session.commit()
        except HTTPException as e:
            db.session.rollback()
            flash(e.description, "danger")
        else:
            flash("Saved.", "success")
            return redirect(url_for("web.index"))
    return render_template("item_form.html", item=item, form=form,
                           categories=all_categories(), products=[])


@bp.post("/items/<int:item_id>/remove")
@login_required
def remove_item(item_id):
    item = get_or_404(Item, item_id)
    if item.removed_at is None:
        item.removed_at = utcnow()
        db.session.commit()
    flash(f"Took out {item.product.name}.", "success")
    return redirect(safe_next(request.form.get("next")))


@bp.post("/items/<int:item_id>/restore")
@login_required
def restore_item(item_id):
    item = get_or_404(Item, item_id)
    clash = item.tag and db.session.scalar(
        select(Item).where(Item.tag == item.tag, Item.removed_at.is_(None), Item.id != item.id))
    if clash:
        flash(f"Tag {item.tag} is on {clash.product.name} now, so this can't go back in.", "danger")
    else:
        item.removed_at = None
        db.session.commit()
        flash(f"Put {item.product.name} back in.", "success")
    return redirect(safe_next(request.form.get("next")))


@bp.post("/items/<int:item_id>/delete")
@login_required
def delete_item(item_id):
    item = get_or_404(Item, item_id)
    product = item.product
    db.session.delete(item)
    db.session.flush()
    drop_if_orphan(product)
    db.session.commit()
    flash("Deleted.", "success")
    return redirect(url_for("web.index"))


# --- dish cards ------------------------------------------------------------------
# A printed card per homemade dish. Scan it at the freezer instead of a package
# barcode. The card's code points at the product, so renaming keeps it working.

@bp.route("/cards", methods=["GET", "POST"])
@login_required
def cards():
    if request.method == "POST":
        try:
            product = make_card(request.form.get("name"))
        except HTTPException as e:
            db.session.rollback()
            flash(e.description, "danger")
        else:
            flash(f"Card ready for {product.name}.", "success")
        return redirect(url_for("web.cards"))
    products = db.session.scalars(
        select(Product).where(Product.barcode.like("FT%")).order_by(func.lower(Product.name))
    ).all()
    return render_template("cards.html", products=[p for p in products if p.is_card])


@bp.post("/cards/import")
@login_required
def import_cards():
    """Make cards from a CSV with a `name` column and an optional `category` column."""
    upload = request.files.get("file")
    try:
        text = upload.read().decode("utf-8-sig") if upload else ""
    except UnicodeDecodeError:
        text = None
    if not text:
        flash("Choose a CSV file saved as UTF-8 (in Excel: CSV UTF-8).", "danger")
        return redirect(url_for("web.cards"))
    reader = csv.DictReader(io.StringIO(text))
    columns = {(h or "").strip().lower(): h for h in reader.fieldnames or []}
    if "name" not in columns:
        flash("The first row of the CSV needs a 'name' heading (and optionally 'category').", "danger")
        return redirect(url_for("web.cards"))
    made, skipped = [], []
    try:
        for row in reader:
            name = (row.get(columns["name"]) or "").strip()
            category = (row.get(columns["category"]) or "").strip() if "category" in columns else ""
            if not name:
                continue
            if name.lower() == "unlabeled item":
                skipped.append(name)
                continue
            make_card(name, category_by_name(category) if category else None, commit=False)
            made.append(name)
        db.session.commit()
    except HTTPException as e:
        db.session.rollback()
        flash(e.description, "danger")
        return redirect(url_for("web.cards"))
    msg = f"Made or kept cards for {len(made)} dish{'es' if len(made) != 1 else ''}."
    if skipped:
        msg += f" Skipped: {', '.join(skipped)}."
    flash(msg, "success" if made else "warning")
    return redirect(url_for("web.cards"))


@bp.get("/cards/<int:product_id>.svg")
@login_required
def card_barcode(product_id):
    product = get_or_404(Product, product_id)
    if not product.is_card:
        abort(404, "That product has no dish card.")
    svg = Code128(product.barcode, writer=SVGWriter()).render(
        {"module_width": 0.3, "module_height": 7, "font_size": 7, "text_distance": 3, "quiet_zone": 3})
    return Response(svg, mimetype="image/svg+xml")


@bp.post("/cards/<int:product_id>/delete")
@login_required
def delete_card(product_id):
    product = get_or_404(Product, product_id)
    if product.is_card:
        product.barcode = None
        db.session.flush()
        drop_if_orphan(product)
        db.session.commit()
        flash(f"Removed the card for {product.name}. Throw the printed one away.", "success")
    return redirect(url_for("web.cards"))


# --- categories ------------------------------------------------------------------

@bp.get("/categories")
@login_required
def categories():
    counts = dict(db.session.execute(
        select(Product.category_id, func.count(Item.id))
        .join(Item.product).where(Item.removed_at.is_(None))
        .group_by(Product.category_id)
    ).all())
    return render_template("categories.html", categories=all_categories(), counts=counts)


def unique_category_name(name, exclude_id=None):
    name = (name or "").strip()
    if not name:
        abort(400, "Category name can't be empty.")
    clash = db.session.scalar(select(Category).where(func.lower(Category.name) == name.lower()))
    if clash and clash.id != exclude_id:
        abort(409, f"There's already a category called {clash.name}.")
    return name


@bp.post("/categories")
@login_required
def create_category():
    try:
        db.session.add(Category(name=unique_category_name(request.form.get("name"))))
        db.session.commit()
    except HTTPException as e:
        flash(e.description, "danger")
    return redirect(url_for("web.categories"))


@bp.post("/categories/<int:category_id>")
@login_required
def rename_category(category_id):
    cat = get_or_404(Category, category_id)
    try:
        cat.name = unique_category_name(request.form.get("name"), exclude_id=cat.id)
        db.session.commit()
    except HTTPException as e:
        db.session.rollback()
        flash(e.description, "danger")
    return redirect(url_for("web.categories"))


@bp.post("/categories/<int:category_id>/delete")
@login_required
def delete_category(category_id):
    cat = get_or_404(Category, category_id)
    for p in cat.products:
        p.category_id = None
    db.session.delete(cat)
    db.session.commit()
    flash(f"Deleted {cat.name}. Its items now have no category.", "success")
    return redirect(url_for("web.categories"))
