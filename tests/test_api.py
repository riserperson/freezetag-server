import pytest

import app.api
from app import create_app, db
from config import Config


class TestConfig(Config):
    TESTING = True
    SQLALCHEMY_DATABASE_URI = "sqlite://"
    API_KEY = "secret"
    BARCODE_LOOKUP = True


@pytest.fixture
def client(monkeypatch):
    lookups = {"0123456789012": {"name": "Frozen Peas", "brand": "Acme", "image_url": None}}
    monkeypatch.setattr(app.api, "lookup_barcode", lambda code: lookups.get(code))
    flask_app = create_app(TestConfig)
    with flask_app.app_context():
        db.create_all()
        c = flask_app.test_client()
        c.environ_base["HTTP_X_API_KEY"] = "secret"
        yield c
        db.drop_all()


def test_requires_api_key(client):
    r = client.get("/api/items", headers={"X-API-Key": "wrong"})
    assert r.status_code == 401
    assert r.get_json()["error"] == "Unauthorized"


def test_health_is_open(client):
    assert client.get("/health", headers={"X-API-Key": ""}).status_code == 200


def test_full_cycle_tap_in_and_out(client):
    # Unknown tag: the Pi should ask for a barcode.
    r = client.post("/api/taps", json={"tag": "04:a1:b2:c3"})
    assert r.get_json() == {"action": "unknown_tag", "tag": "04A1B2C3"}

    # Check in with a barcode Open Food Facts knows.
    r = client.post("/api/items", json={"tag": "04A1B2C3", "barcode": "0123456789012"})
    assert r.status_code == 201
    j = r.get_json()
    assert j["product_created"] is True
    assert j["item"]["product"]["name"] == "Frozen Peas"
    assert j["item"]["in_freezer"] is True

    # Second bag, same barcode: product is reused.
    r = client.post("/api/items", json={"tag": "04FFFF", "barcode": "0123456789012"})
    assert r.get_json()["product_created"] is False

    inv = client.get("/api/inventory").get_json()
    assert len(inv) == 1 and inv[0]["count"] == 2

    # Tap again: checked out.
    r = client.post("/api/taps", json={"tag": "04a1b2c3"})
    j = r.get_json()
    assert j["action"] == "removed"
    assert j["item"]["removed_at"] is not None
    assert client.get("/api/inventory").get_json()[0]["count"] == 1

    # Undo it.
    item_id = j["item"]["id"]
    r = client.post(f"/api/items/{item_id}/restore")
    assert r.get_json()["in_freezer"] is True
    assert client.get("/api/inventory").get_json()[0]["count"] == 2


def test_tag_cannot_be_on_two_items_at_once(client):
    client.post("/api/items", json={"tag": "AA", "name": "Chili"})
    r = client.post("/api/items", json={"tag": "AA", "name": "Soup"})
    assert r.status_code == 409
    # Once out, the sticker can be reused.
    client.post("/api/taps", json={"tag": "AA"})
    assert client.post("/api/items", json={"tag": "AA", "name": "Soup"}).status_code == 201


def test_unknown_barcode_gets_placeholder_name(client):
    r = client.post("/api/items", json={"tag": "BB", "barcode": "999"})
    assert r.get_json()["item"]["product"]["name"] == "Unknown item (999)"


def test_no_barcode_and_named_products_are_reused(client):
    r = client.post("/api/items", json={"tag": "C1"})
    assert r.get_json()["item"]["product"]["name"] == "Unlabeled item"
    a = client.post("/api/items", json={"tag": "C2", "name": "Chili"}).get_json()
    b = client.post("/api/items", json={"tag": "C3", "name": "chili"}).get_json()
    assert a["item"]["product"]["id"] == b["item"]["product"]["id"]


def test_rename_product_and_categories(client):
    item = client.post("/api/items", json={"tag": "D1", "barcode": "999"}).get_json()["item"]
    cat = client.post("/api/categories", json={"name": "Vegetables"})
    assert cat.status_code == 201
    cat_id = cat.get_json()["id"]
    # Creating the same name again returns the existing one.
    assert client.post("/api/categories", json={"name": "vegetables"}).get_json()["id"] == cat_id

    r = client.patch(f"/api/products/{item['product']['id']}",
                     json={"name": "Green beans", "category_id": cat_id})
    assert r.get_json()["category"]["name"] == "Vegetables"

    client.delete(f"/api/categories/{cat_id}")
    p = client.get(f"/api/products/{item['product']['id']}").get_json()
    assert p["category"] is None and p["name"] == "Green beans"


def test_item_status_filters_and_patch(client):
    client.post("/api/items", json={"tag": "E1", "name": "Bread"})
    client.post("/api/items", json={"tag": "E2", "name": "Bread"})
    client.post("/api/taps", json={"tag": "E1"})
    assert len(client.get("/api/items").get_json()) == 1
    assert len(client.get("/api/items?status=out").get_json()) == 1
    assert len(client.get("/api/items?status=all").get_json()) == 2

    item_id = client.get("/api/items").get_json()[0]["id"]
    r = client.patch(f"/api/items/{item_id}", json={"use_by": "2027-03-01", "notes": "sourdough"})
    assert r.get_json()["use_by"] == "2027-03-01"
    assert client.patch(f"/api/items/{item_id}", json={"use_by": "soon"}).status_code == 400


def test_bad_input(client):
    assert client.post("/api/taps", json={"tag": "zz"}).status_code == 400
    assert client.post("/api/taps", data="nope").status_code == 400
    assert client.get("/api/items/999").status_code == 404
    assert client.post("/api/items", json={"name": "Soup"}).status_code == 400  # the Pi must send a tag


def test_quick_picks_are_recent_homemade_names(client):
    client.post("/api/items", json={"tag": "A1", "name": "Chili"})
    client.post("/api/items", json={"tag": "A2"})                       # Unlabeled: not offered
    client.post("/api/items", json={"tag": "A3", "barcode": "0123456789012"})  # retail: not offered
    client.post("/api/items", json={"tag": "A4", "name": "Beef stew"})
    client.post("/api/items", json={"tag": "A5", "name": "Chili"})       # Chili used most recently
    picks = client.get("/api/quick-picks").get_json()
    assert [p["name"] for p in picks] == ["Chili", "Beef stew"]
    assert len(client.get("/api/quick-picks?limit=1").get_json()) == 1

    # The Pi checks in with the picked product's id.
    r = client.post("/api/items", json={"tag": "A6", "product_id": picks[1]["id"]})
    assert r.get_json()["item"]["product"]["name"] == "Beef stew"


def test_dish_card_barcode_checks_in_its_dish(client):
    from app.api import make_card
    client.post("/api/items", json={"tag": "B1", "name": "Beef stew"})
    product = make_card("beef stew")  # reuses the existing homemade product
    assert product.name == "Beef stew" and product.barcode == f"FT{product.id:06d}"

    # Scanning the card (scanner may send lowercase) files under the same dish.
    r = client.post("/api/items", json={"tag": "B2", "barcode": product.barcode.lower()})
    assert r.status_code == 201
    j = r.get_json()
    assert j["product_created"] is False and j["item"]["product"]["id"] == product.id

    # Typing the name still finds the carded dish, not a duplicate.
    r = client.post("/api/items", json={"tag": "B3", "name": "Beef Stew"})
    assert r.get_json()["item"]["product"]["id"] == product.id

    # Carded dishes show up in quick picks.
    assert client.get("/api/quick-picks").get_json()[0]["id"] == product.id


def test_unknown_dish_card_is_refused(client):
    r = client.post("/api/items", json={"tag": "B9", "barcode": "FT000999"})
    assert r.status_code == 404 and "card" in r.get_json()["message"]
