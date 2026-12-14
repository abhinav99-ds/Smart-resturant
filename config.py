"""Application configuration.

Settings are grouped into classes so Development, Testing and Production
can behave differently. Secrets come from environment variables (.env).
"""
import os
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent

# Read variables from the .env file into the environment.
load_dotenv(BASE_DIR / ".env")


def _flag(name, default=False):
    """Read a true/false setting from the environment."""
    value = os.environ.get(name)
    if value is None:
        return default
    return value.strip().lower() in ("1", "true", "yes", "on")


def _int(name, default=0):
    """Read a whole number from the environment (never crashes on bad text)."""
    try:
        return max(0, int(os.environ.get(name, default)))
    except ValueError:
        return default


class BaseConfig:
    SECRET_KEY = os.environ.get("SECRET_KEY")

    # If DATABASE_URL is not set, use a SQLite file in the instance folder.
    SQLALCHEMY_DATABASE_URI = os.environ.get("DATABASE_URL") or (
        "sqlite:///" + (BASE_DIR / "instance" / "restaurant.db").as_posix()
    )
    SQLALCHEMY_TRACK_MODIFICATIONS = False

    # Public address printed inside table QR codes (no trailing slash).
    BASE_URL = (os.environ.get("BASE_URL") or "http://localhost:5000").rstrip("/")

    # False = anyone with the table link can order (no Wi-Fi / GPS / PIN check).
    # True = the Wi-Fi OR GPS check (and optional daily PIN) is required to order.
    
    # How many reverse proxies (nginx, a hosting platform) sit in front of the app.
    # 0 = none (local testing). Production must set this to the real number.
    TRUSTED_PROXIES = _int("TRUSTED_PROXIES", 0)

    # Cookie safety: JavaScript cannot read the session cookie,
    # and it is not sent on cross-site requests.
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"

    # Reject uploads larger than 5 MB.
    MAX_CONTENT_LENGTH = 5 * 1024 * 1024

    UPLOAD_FOLDER = str(BASE_DIR / "app" / "static" / "uploads")
    EXPORT_FOLDER = str(BASE_DIR / "exports")


class DevelopmentConfig(BaseConfig):
    DEBUG = True
    SESSION_COOKIE_SECURE = False  # we test on http://localhost


class TestingConfig(BaseConfig):
    TESTING = True
    SQLALCHEMY_DATABASE_URI = "sqlite:///:memory:"
    WTF_CSRF_ENABLED = False
    SESSION_COOKIE_SECURE = False
    BASE_URL = "https://menu.example.com"  # fixed, so tests ignore your .env
    REQUIRE_LOCATION_CHECK = True   # existing tests cover the full check
    TRUSTED_PROXIES = 0      


class ProductionConfig(BaseConfig):
    DEBUG = False
    SESSION_COOKIE_SECURE = True  # cookies only over HTTPS


config_by_name = {
    "development": DevelopmentConfig,
    "testing": TestingConfig,
    "production": ProductionConfig,
}