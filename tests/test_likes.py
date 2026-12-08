
import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest
import requests


def message(text, user=7, message_id=10):
    return SimpleNamespace(
        from_user=SimpleNamespace(id=user, first_name="Player", username=None),
        chat=SimpleNamespace(id=user, type="private"), message_id=message_id, text=text,
    )


def setup_provider(monkeypatch):
    from main import LIKES_PROVIDER
    from likes import LikeResult, REGIONS

    monkeypatch.setattr(LIKES_PROVIDER, "name", "Authorized provider test fixture")
    monkeypatch.setattr(LIKES_PROVIDER, "token", "test-only")
    monkeypatch.setattr(LIKES_PROVIDER, "url", "https://provider.invalid/likes")
    monkeypatch.setattr(LIKES_PROVIDER, "regions", set(REGIONS))
    monkeypatch.setattr(LIKES_PROVIDER, "submit", lambda _region, _uid: LikeResult("successful", "Player", 20, 30, 10))
    return LIKES_PROVIDER


def test_initdata_and_admin_authorization(client, telegram):
    from time import time

    assert client.get("/api/me").status_code == 401
    expired = telegram(7, issued=int(time()) - 3601)
    assert client.get("/api/me", headers=expired).status_code == 401
    invalid = telegram()
    invalid["X-Telegram-Init-Data"] += "&hash=" + "0" * 64
    assert client.get("/api/me", headers=invalid).status_code == 401
    assert client.get("/api/admin/likes-settings", headers=telegram()).status_code == 403
    assert client.get("/api/admin/store/catalog", headers=telegram()).status_code == 403
    assert client.get("/api/admin/store/catalog", headers=telegram(99)).status_code == 200


def test_shared_limit_and_bot_result(client, telegram, monkeypatch):
    from main import bot, like_cmd

    setup_provider(monkeypatch)
    notices = []
    monkeypatch.setattr(bot, "reply_to", lambda _msg, text, **kwargs: notices.append(text))
    key = {"request_id": str(uuid4()), "uid": "123456789", "region": "BD"}
    result = client.post("/api/like", headers=telegram(), json=key)
    assert result.status_code == 200
    assert result.json["likes_added"] == 10
    assert client.post("/api/like", headers=telegram(), json=key).json["id"] == result.json["id"]
    like_cmd(message("/like BD 123456789"))
    assert "Daily limit" in notices[-1]
    like_cmd(message("/like IND 123456789", user=8))
    assert "Likes added: 10" in notices[-1]
    new = client.post("/api/like", headers=telegram(8), json=key)
    assert new.status_code == 429
    assert client.get("/api/history", headers=telegram(8)).json["items"][0]["status"] == "successful"


def test_parallel_requests_and_utc_reset(app, client, telegram, monkeypatch):
    import likes
    from dbtools import db
    from legacy_models import Usage

    setup_provider(monkeypatch)
    client.get("/api/me", headers=telegram())
    first_day = datetime(2030, 1, 1, 23, 59, 59, tzinfo=timezone.utc)
    monkeypatch.setattr(likes, "now", lambda: first_day)

    def request(_):
        with app.test_client() as session:
            return session.post("/api/like", headers=telegram(), json={
                "request_id": str(uuid4()), "uid": "123456789", "region": "BD",
            }).status_code

    with ThreadPoolExecutor(max_workers=6) as pool:
        assert sorted(pool.map(request, range(6))) == [200, 429, 429, 429, 429, 429]
    monkeypatch.setattr(likes, "now", lambda: first_day + timedelta(seconds=1))
    assert request(0) == 200
    with app.app_context():
        assert {row.usage_date: row.count for row in db.session.query(Usage)} == {
            date(2030, 1, 1): 1, date(2030, 1, 2): 1,
        }


def test_invalid_uid_regions_and_zero_limit(client, telegram, monkeypatch):
    from likes import REGIONS, valid_player

    assert len(REGIONS) == 10
    for region in REGIONS:
        assert valid_player(region.lower(), "0123456789") == (region, "0123456789")
    setup_provider(monkeypatch)
    headers = telegram()
    payload = {"request_id": str(uuid4()), "uid": "bad", "region": "BD"}
    assert client.post("/api/like", headers=headers, json=payload).json["code"] == "invalid_uid"
    payload.update(uid="123456789", region="XX")
    assert client.post("/api/like", headers=headers, json=payload).status_code == 400
    payload["region"] = "BD"
    assert client.post("/api/admin/likes-settings", headers=telegram(99),
                       json={"daily_limit": 0, "channels": []}).status_code == 200
    assert client.post("/api/like", headers=headers, json=payload).status_code == 429
    assert client.get("/api/history", headers=headers).json["items"] == []


def test_channel_gate_and_admin_remain(client, telegram, monkeypatch):
    from main import bot, remain_cmd

    notices = []
    monkeypatch.setattr(bot, "reply_to", lambda _m, text, **kw: notices.append(text))
    statuses = {"@channelone": "member", "@channeltwo": "left"}
    monkeypatch.setattr(bot, "get_chat_member", lambda channel, _uid: SimpleNamespace(status=statuses[channel]))
    assert client.post("/api/admin/likes-settings", headers=telegram(99), json={
        "daily_limit": 2, "channels": ["@ChannelOne", "@ChannelTwo"],
    }).status_code == 200
    result = client.get("/api/me", headers=telegram())
    assert result.status_code == 403 and result.json["channels"] == ["@channelone", "@channeltwo"]
    statuses["@channeltwo"] = "administrator"
    assert client.get("/api/me", headers=telegram()).status_code == 200
    remain_cmd(message("/remain"))
    assert "registered" not in notices[-1].lower()
    remain_cmd(message("/remain", user=99))
    assert "Registered users" in notices[-1] and "Requests by region" in notices[-1]


@pytest.mark.parametrize(("status", "data", "verdict"), [
    (200, {"status": 1, "UID": "123456789", "Region": "BD", "LikesGivenByAPI": 3}, "successful"),
    (200, {"status": 1, "LikesGivenByAPI": 0}, "failed"),
    (200, {"status": 0}, "failed"),
    (200, {"status": 1, "UID": "987654321"}, "unverified"),
    (200, {"status": 1, "error": "Unconfirmed"}, "unverified"),
    (200, ["unexpected"], "unverified"),
    (422, {}, "invalid_uid"),
    (429, {}, "provider_limit"),
    (503, {}, "unverified"),
])
def test_provider_response_mapping(monkeypatch, status, data, verdict):
    from likes import AuthorizedLikesAPI

    adapter = AuthorizedLikesAPI()
    adapter.url, adapter.token = "https://provider.invalid/likes", "unit-test-only"
    response = SimpleNamespace(
        status_code=status,
        iter_content=lambda **kwargs: [json.dumps(data).encode()],
    )
    monkeypatch.setattr(requests, "get", lambda *a, **kw: nullcontext(response))
    assert adapter.submit("BD", "123456789").status == verdict


def test_oversized_provider_response_cannot_confirm_likes(monkeypatch):
    from likes import AuthorizedLikesAPI

    response = SimpleNamespace(
        status_code=200,
        iter_content=lambda **kwargs: [b'{"status":1,"ignored":"' + b"x" * 65_536 + b'"}'],
    )
    monkeypatch.setattr(requests, "get", lambda *a, **kw: nullcontext(response))
    result = AuthorizedLikesAPI().submit("BD", "123456789")
    assert result.status == "unverified" and result.provider_state == "invalid_response"


def test_timeout_has_no_confirmation(monkeypatch):
    from likes import AuthorizedLikesAPI

    def unavailable(*args, **kwargs):
        raise requests.Timeout()

    monkeypatch.setattr(requests, "get", unavailable)
    assert AuthorizedLikesAPI().submit("BD", "123456789").status == "unverified"


def test_webhook_verification_and_polling(client, monkeypatch):
    import main
    from conftest import SECRET

    monkeypatch.setattr(main, "BOT_MODE", "webhook")
    seen = []
    monkeypatch.setattr(main.bot, "process_new_updates", lambda updates: seen.extend(updates))
    assert client.post(main.WEBHOOK_PATH, json={"update_id": 10}).status_code == 403
    assert client.post(main.WEBHOOK_PATH, json={"update_id": 10},
                       headers={"X-Telegram-Bot-Api-Secret-Token": SECRET}).status_code == 200
    assert len(seen) == 1
    monkeypatch.setattr(main.bot, "get_webhook_info", lambda: SimpleNamespace(url="https://existing.invalid/webhook"))
    with pytest.raises(RuntimeError, match="no webhook"):
        main.run_polling()
    monkeypatch.setattr(main.bot, "get_webhook_info", lambda: SimpleNamespace(url=""))
    monkeypatch.setattr(main.bot, "get_me", lambda: SimpleNamespace(username="LocalTestBot"))
    monkeypatch.setattr(main, "bot_user_name", None)
    monkeypatch.setattr(main.bot, "infinity_polling", lambda **options: seen.append(options))
    monkeypatch.setattr(main.bot, "stop_polling", lambda: seen.append("stopped"))
    main.run_polling()
    assert seen[-2]["skip_pending"] is False
    assert seen[-1] == "stopped"
