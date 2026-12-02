# FreezeTag

Backend for FreezeTag: freezer inventory where every package gets an RFID
sticker. At the freezer, a Raspberry Pi with a PN532 reader and a USB barcode
scanner does the check-in and check-out:

- **Tap an unknown sticker, then scan the barcode** to put the item in. The
  barcode is looked up on Open Food Facts once; after that the product is known.
- **Tap a known sticker** to take the item out. It's marked removed, not
  deleted, so there's history and an undo.

Naming, categories and use-by dates are cleaned up later from the web pages
or the mobile app.

## Web pages

Sign in at `/` to see what's in the freezer, grouped by category, with
anything past its use-by date flagged. From there you can add an item by hand
(tag, name or barcode, category, use-by, notes), edit or take one out, put back
something taken out by mistake (**Taken out**), and add, rename or delete
categories.

Accounts are created on the server, there's no sign-up page:

```bash
flask create-user richard     # asks for a password; run again to reset it
```

Renaming an item that has a barcode renames that product everywhere. Renaming
one without a barcode (leftovers, unlabeled items) only renames that item.

## Model

- **User**: someone who can sign in to the web pages.
- **Category**: e.g. Vegetables, Meat.
- **Product**: a kind of thing. One per barcode, or one per name for
  homemade things with no barcode (stews, leftovers).
- **Dish card**: a printed card with our own barcode (`FT` + product id, e.g.
  `FT000012`) for a homemade product. Make and print them on the **Dish cards**
  page; scan one at the freezer instead of a package barcode.
- **Item**: one physical package, usually with one RFID tag (items added by
  hand on the web have none until you attach one). `removed_at` is null while
  it's in the freezer.

## API

For the Pi and the mobile app. Every `/api` call needs the header `X-API-Key: <FREEZETAG_API_KEY>`. Bodies are JSON.

| Method | Path | What it does |
|---|---|---|
| POST | `/api/taps` `{tag}` | Tag tapped. Returns `{"action":"removed","item":…}` if it was in the freezer, or `{"action":"unknown_tag","tag":…}` |
| POST | `/api/items` `{tag, barcode?, product_id?, name?, category_id?, use_by?, notes?}` | Put an item in. 409 if the tag is already in use. |
| GET | `/api/items?status=in\|out\|all` | List items (default `in`) |
| GET/PATCH/DELETE | `/api/items/<id>` | PATCH takes `product_id`, `use_by`, `notes`. DELETE is for mistakes. |
| POST | `/api/items/<id>/restore` | Undo a check-out |
| GET | `/api/inventory` | In-freezer counts, grouped by product |
| GET | `/api/quick-picks?limit=6` | Homemade product names, most recently used first, for one-tap buttons on the Pi. `[{id, name}]` |
| GET | `/api/products`, `/api/products/<id>` | |
| PATCH | `/api/products/<id>` `{name?, brand?, category_id?}` | |
| GET/POST | `/api/categories` `{name}` | POST returns the existing category if the name already exists |
| PATCH/DELETE | `/api/categories/<id>` | |
| GET | `/health` | No key needed |

Tags are hex RFID UIDs. Separators and case are ignored: `04:a1:b2` = `04A1B2`.

## Development

```bash
python3 -m venv venv && . venv/bin/activate
pip install -r requirements-dev.txt
flask db upgrade          # creates app.db (SQLite)
flask create-user richard
flask run --port 7777     # http://localhost:7777
python -m pytest
```

## Deploying

Run it behind any WSGI server, for example `gunicorn wsgi:app` behind nginx.
Set the variables in `deploy/freezetag.env.example`, then run `flask db upgrade`.
