import os

basedir = os.path.abspath(os.path.dirname(__file__))


class Config:
    SQLALCHEMY_DATABASE_URI = os.environ.get("DATABASE_URL") or \
        "sqlite:///" + os.path.join(basedir, "app.db")
    SQLALCHEMY_TRACK_MODIFICATIONS = False
    # Signs the web login cookie. Set it in production, or logins break on restart.
    SECRET_KEY = os.environ.get("FREEZETAG_SECRET_KEY") or "dev-only-not-secret"
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"
    SESSION_COOKIE_SECURE = os.environ.get("FREEZETAG_SECURE_COOKIES", "0") == "1"
    # Shared secret the Pi and the apps send in the X-API-Key header.
    # If unset, the API is open (fine for local development only).
    API_KEY = os.environ.get("FREEZETAG_API_KEY")
    # Look up unknown barcodes on Open Food Facts.
    BARCODE_LOOKUP = os.environ.get("FREEZETAG_BARCODE_LOOKUP", "1") == "1"
    # Comma-separated origins allowed to call the API from a browser.
    CORS_ORIGINS = [o for o in os.environ.get("FREEZETAG_CORS_ORIGINS", "").split(",") if o]
