import base64
import json
from datetime import datetime, timezone
from urllib.parse import urlencode

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey


def test_telegram_sign_in_without_a_trusted_bot_token(client, telegram, monkeypatch):
    import identity
    import main

    key = Ed25519PrivateKey.generate()
    monkeypatch.setattr(identity, "TELEGRAM_WEBAPP_PUBLIC_KEY", key.public_key())
    monkeypatch.setattr(main, "TELEGRAM_ENABLED", False)
    monkeypatch.setattr(main, "BOT_WEBAPP_ID", 12345)

    def telegram_signature(user_id, bot_id=12345, seconds_ago=0):
        auth_date = int(datetime.now(timezone.utc).timestamp()) - seconds_ago
        user = json.dumps({"id": user_id, "first_name": "Player"}, separators=(",", ":"))
        canonical = f"{bot_id}:WebAppData\nauth_date={auth_date}\nuser={user}"
        signature = base64.urlsafe_b64encode(key.sign(canonical.encode())).decode().rstrip("=")
        return {"X-Telegram-Init-Data": urlencode({
            "auth_date": auth_date, "user": user, "signature": signature, "hash": "0" * 64,
        })}

    player = telegram_signature(7)
    assert client.get("/api/me", headers=player).json["id"] == 7
    assert client.get("/api/rewards", headers=player).status_code == 200
    assert client.get("/api/admin/store/catalog", headers=player).status_code == 403
    admin = telegram_signature(99)
    assert client.get("/api/me", headers=admin).json["is_admin"]
    assert client.get("/api/admin/store/catalog", headers=admin).status_code == 200
    assert client.post("/api/admin/broadcast", headers=admin, json={"message": "Test", "action": "send"}).status_code == 503
    assert client.get("/api/me", headers=telegram_signature(7, bot_id=12346)).status_code == 401
    assert client.get("/api/me", headers=telegram_signature(7, seconds_ago=3601)).status_code == 401
    assert client.get("/api/me", headers=telegram()).status_code == 401
    assert client.post(main.WEBHOOK_PATH, json={"update_id": 10}).status_code == 503
    assert client.get("/health").json["telegram_auth"] == "enabled"
    assert client.get("/health").json["telegram_bot"] == "paused"


def test_community_has_a_direct_entry_and_in_app_navigation(client):
    assert 'href="/app/community" data-go="community"' in client.get("/app").text
    community = client.get("/app/community")
    assert community.status_code == 200
    assert 'data-start-view="community"' in community.text and "<h1>Community</h1>" in community.text
    assert client.get("/app/community/management").status_code == 200
