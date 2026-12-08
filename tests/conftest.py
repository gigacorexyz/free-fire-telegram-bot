
import hashlib
import hmac
import json
import os
from datetime import datetime, timezone
from urllib.parse import urlencode

import pytest

TOKEN = "12345:local-test-only"
SECRET = "local-webhook-test-only"


@pytest.fixture(scope="session")
def app(tmp_path_factory):
    directory = tmp_path_factory.mktemp("data")
    os.environ.update(
        BOT_TOKEN=TOKEN,
        SECRET_KEY="local-secret-for-tests-only",
        DASHBOARD_PASSWORD="local-password-for-tests-only",
        ADMIN_IDS="99",
        BOT_MODE="disabled",
        APP_URL="",
        WEBHOOK_SECRET=SECRET,
        TELEGRAM_TOKEN_ROTATED="1",
        REQUIRED_CHANNELS="",
        LIKES_PROVIDER_MODE="live",
        LIKES_API_PROVIDER="",
        LIKES_API_URL="",
        LIKES_API_HEALTH_URL="",
        LIKES_API_TOKEN="",
        LIKES_API_REGIONS="",
        LIKES_API_AUTH_HEADER="Authorization",
        LIKES_API_AUTH_PREFIX="Bearer",
        VEYRA_LIKES_CLIENTS="{}",
        DATABASE_URL=os.environ.get("TEST_DATABASE_URL", "sqlite:///" + (directory / "app.db").as_posix()),
    )
    import main
    main.app.config.update(TESTING=True)
    return main.app


@pytest.fixture
def client(app):
    from dbtools import db
    from store_models import install_catalog

    with app.app_context():
        db.drop_all()
        db.create_all()
        install_catalog()
    return app.test_client()


def signed(user=7, issued=None, start=None):
    data = {
        "auth_date": str(issued if issued is not None else int(datetime.now(timezone.utc).timestamp())),
        "user": json.dumps({"id": user, "first_name": f"Player {user}"}, separators=(",", ":")),
    }
    if start is not None:
        data["start_param"] = start
    canonical = "\n".join(f"{key}={value}" for key, value in sorted(data.items()))
    key = hmac.new(b"WebAppData", TOKEN.encode(), hashlib.sha256).digest()
    data["hash"] = hmac.new(key, canonical.encode(), hashlib.sha256).hexdigest()
    return {"X-Telegram-Init-Data": urlencode(data)}


@pytest.fixture
def telegram():
    return signed
