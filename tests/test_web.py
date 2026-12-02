import re

import pytest

import app.api
from app import create_app, db
from app.models import Item, Product, User
from config import Config


class WebConfig(Config):
    TESTING = True
    SQLALCHEMY_DATABASE_URI = "sqlite://"
    API_KEY = "secret"
    BARCODE_LOOKUP = True


@pytest.fixture
def flask_app(monkeypatch):
    monkeypatch.setattr(app.api, "lookup_barcode",
                        lambda code: {"name": "Frozen Peas", "brand": "Acme", "image_url": None}
                        if code == "0123" else None)
    a = create_app(WebConfig)
    with a.app_context():
        db.create_all()
        u = User(username="richard")
        u.set_password("hunter22")
        db.session.add(u)
        db.session.commit()
        yield a
        db.drop_all()


@pytest.fixture
def anon(flask_app):
    return flask_app.test_client()


def token(client, path="/login"):
    html = client.get(path).get_data(as_text=True)
    return re.search(r'name="csrf_token" value="([^"]+)"', html).group(1)


@pytest.fixture
def client(anon):
    t = token(anon)
    r = anon.post("/login", data={"username": "Richard", "password": "hunter22", "csrf_token": t})
    assert r.status_code == 302
    anon.csrf = token(anon, "/")  # signing in starts a fresh session
    return anon


def post(client, path, **data):
    return client.post(path, data={"csrf_token": client.csrf, **data}, follow_redirects=True)


def test_pages_need_login(anon):
    r = anon.get("/categories")
    assert r.status_code == 302 and "/login?next=/categories" in r.location


def test_wrong_password(anon):
    t = token(anon)
    r = anon.post("/login", data={"username": "richard", "password": "nope", "csrf_token": t})
    assert "Wrong username or password" in r.get_data(as_text=True)


def test_login_ignores_offsite_next(anon):
    t = token(anon)
    r = anon.post("/login?next=//evil.example", data={"username": "richard", "password": "hunter22", "csrf_token": t})
    assert r.location == "/"


def test_post_without_csrf_is_refused(client):
    r = client.post("/categories", data={"name": "Meat"})
    assert r.status_code == 400
    assert "<html" in r.get_data(as_text=True)  # HTML error page, not JSON


def test_api_errors_stay_json(client):
    assert client.get("/api/items").get_json()["error"] == "Unauthorized"


def test_add_items_grouped_by_category(client, flask_app):
    r = post(client, "/items/new", name="Chili", category_id="new", new_category="Leftovers")
    assert "Added Chili" in r.get_data(as_text=True)
    post(client, "/items/new", barcode="0123", category_id="")
    html = client.get("/").get_data(as_text=True)
    assert html.index("Leftovers") < html.index("Chili")
    assert "No category" in html and "Frozen Peas" in html
    with flask_app.app_context():
        item = db.session.scalar(db.select(Item).join(Item.product).where(Product.name == "Chili"))
        assert item.added_by.username == "richard" and item.tag is None


def test_form_error_keeps_input(client):
    r = post(client, "/items/new", name="Stew", notes="spicy", category_id="new", new_category="")
    html = r.get_data(as_text=True)
    assert "Type a name for the new category" in html and 'value="spicy"' in html


def test_add_form_has_no_tag_field(client):
    assert 'name="tag"' not in client.get("/items/new").get_data(as_text=True)


def test_attach_tag_on_edit(client, flask_app):
    post(client, "/items/new", name="Soup")
    post(client, "/items/new", name="Stew")
    with flask_app.app_context():
        soup, stew = db.session.scalars(db.select(Item.id).order_by(Item.id)).all()
    post(client, f"/items/{soup}", name="Soup", category_id="", tag="04:ab")
    r = post(client, f"/items/{stew}", name="Stew", category_id="", tag="04AB")
    assert "already on Soup" in r.get_data(as_text=True)
    # The Pi can now tap it out.
    tap = client.post("/api/taps", json={"tag": "04ab"}, headers={"X-API-Key": "secret"})
    assert tap.get_json()["action"] == "removed"


def test_edit_leftover_moves_only_that_item(client, flask_app):
    post(client, "/items/new")
    post(client, "/items/new")  # both "Unlabeled item"
    with flask_app.app_context():
        item_id = db.session.scalar(db.select(Item.id).order_by(Item.id))
    post(client, f"/items/{item_id}", name="Lasagna", category_id="", use_by="2020-01-01", notes="")
    html = client.get("/").get_data(as_text=True)
    assert "Lasagna" in html and "Unlabeled item" in html
    assert "past the use-by date" in html


def test_rename_barcode_product_renames_everywhere(client, flask_app):
    post(client, "/items/new", barcode="0123")
    post(client, "/items/new", barcode="0123")
    with flask_app.app_context():
        item_id = db.session.scalar(db.select(Item.id).order_by(Item.id))
    post(client, f"/items/{item_id}", name="Peas", category_id="")
    html = client.get("/").get_data(as_text=True)
    assert html.count(">Peas") == 2


def test_take_out_restore_and_delete(client, flask_app):
    post(client, "/items/new", name="Bread")
    with flask_app.app_context():
        item_id = db.session.scalar(db.select(Item.id))
    post(client, f"/items/{item_id}/remove")
    assert "Bread" not in client.get("/").get_data(as_text=True)
    assert "Bread" in client.get("/history").get_data(as_text=True)
    post(client, f"/items/{item_id}/restore")
    assert "Bread" in client.get("/").get_data(as_text=True)
    post(client, f"/items/{item_id}/delete")
    with flask_app.app_context():
        assert db.session.scalar(db.select(db.func.count(Product.id))) == 0


def test_categories_crud(client):
    post(client, "/categories", name="Meat")
    r = post(client, "/categories", name="meat")
    assert "already a category" in r.get_data(as_text=True)
    post(client, "/items/new", name="Steak", category_id="1")
    post(client, "/categories/1", name="Beef")
    html = client.get("/categories").get_data(as_text=True)
    assert 'value="Beef"' in html and "1 in freezer" in html
    post(client, "/categories/1/delete")
    assert "No category" in client.get("/").get_data(as_text=True)


def test_logout(client):
    post(client, "/logout")
    assert client.get("/").status_code == 302


def test_create_user_cli(flask_app):
    r = flask_app.test_cli_runner().invoke(args=["create-user", "jenny"], input="pw12345\npw12345\n")
    assert "Saved jenny" in r.output
    with flask_app.app_context():
        assert db.session.scalar(db.select(User).where(User.username == "jenny")).check_password("pw12345")


def test_dish_cards_page(client, flask_app):
    r = post(client, "/cards", name="Beef stew")
    assert "Card ready for Beef stew" in r.get_data(as_text=True)
    with flask_app.app_context():
        p = db.session.scalar(db.select(Product).where(Product.name == "Beef stew"))
        pid, code = p.id, p.barcode
    assert code == f"FT{pid:06d}"
    svg = client.get(f"/cards/{pid}.svg")
    assert svg.status_code == 200 and svg.mimetype == "image/svg+xml" and b"<svg" in svg.data

    # Unlabeled can't get a card.
    assert "real name" in post(client, "/cards", name="unlabeled item").get_data(as_text=True)

    # Renaming one stew from its edit page moves just that item and keeps the card's dish.
    post(client, "/items/new", barcode=code)
    post(client, "/items/new", barcode=code)
    with flask_app.app_context():
        item_id = db.session.scalar(db.select(Item.id).order_by(Item.id))
    post(client, f"/items/{item_id}", name="Lamb stew", category_id="")
    with flask_app.app_context():
        assert db.session.get(Item, item_id).product.name == "Lamb stew"
        assert db.session.get(Product, pid).name == "Beef stew"

    # Removing the card keeps the dish (it still has an item) but the code stops working.
    post(client, f"/cards/{pid}/delete")
    with flask_app.app_context():
        assert db.session.get(Product, pid).barcode is None
    assert client.get(f"/cards/{pid}.svg").status_code == 404


def test_import_dish_cards_from_csv(client, flask_app):
    from io import BytesIO
    post(client, "/cards", name="Chili")  # already carded: kept, not duplicated
    csv_bytes = ("﻿Name,Category\n"
                 "Beef stew,Leftovers\n"
                 "chili,Leftovers\n"
                 "Chicken stock,Soups\n"
                 ",\n"
                 "Unlabeled item,\n").encode()
    r = client.post("/cards/import", data={"csrf_token": client.csrf,
                                           "file": (BytesIO(csv_bytes), "dishes.csv")},
                    content_type="multipart/form-data", follow_redirects=True)
    html = r.get_data(as_text=True)
    assert "Made or kept cards for 3 dishes" in html and "Skipped: Unlabeled item" in html
    with flask_app.app_context():
        products = db.session.scalars(db.select(Product).order_by(Product.name)).all()
        assert [(p.name, p.category.name if p.category else None, p.is_card) for p in products] == [
            ("Beef stew", "Leftovers", True),
            ("Chicken stock", "Soups", True),
            ("Chili", "Leftovers", True),
        ]
    # They're offered on the Pi straight away, before any are in the freezer.
    picks = client.get("/api/quick-picks", headers={"X-API-Key": "secret"}).get_json()
    assert {p["name"] for p in picks} == {"Beef stew", "Chicken stock", "Chili"}


def test_import_needs_name_column(client):
    from io import BytesIO
    r = client.post("/cards/import", data={"csrf_token": client.csrf,
                                           "file": (BytesIO(b"dish\nStew\n"), "x.csv")},
                    content_type="multipart/form-data", follow_redirects=True)
    assert "needs a &#39;name&#39; heading" in r.get_data(as_text=True)
