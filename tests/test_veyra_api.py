import hashlib
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from secrets import token_urlsafe
from threading import Event
from types import SimpleNamespace
from uuid import uuid4

import requests

from test_likes import setup_provider


def payload(**changes):
    return {"request_id": str(uuid4()), "uid": "012345678", "region": "BD", **changes}


def test_rest_credentials_scope_and_persistent_history(app, client, telegram, monkeypatch):
    setup_provider(monkeypatch)
    assert client.get("/api/me", headers=telegram(7)).status_code == 200
    token = token_urlsafe(32)
    monkeypatch.setitem(app.extensions, "likes_clients", {hashlib.sha256(token.encode()).hexdigest(): 7})
    credentials = {"Authorization": "Bearer " + token}
    body = payload()
    key = body.pop("request_id")
    assert client.post("/api/like", json=body).json["code"] == "unauthorized"
    assert client.post("/api/like", headers={"Authorization": "Bearer " + token_urlsafe(32)},
                       json=body).status_code == 401
    assert client.post("/api/like", headers={**credentials, **telegram(8)},
                       json=body).json["code"] == "ambiguous_auth"
    assert client.get("/api/me", headers=credentials).status_code == 401
    assert client.get("/api/admin/likes-settings", headers=credentials).status_code == 401
    assert client.post("/api/like", headers=credentials, json=body).json["code"] == "invalid_idempotency_key"

    headers = {**credentials, "Idempotency-Key": key}
    response = client.post("/api/like", headers=headers, json=body)
    assert response.status_code == 200
    result = response.json
    assert result["confirmed"] and not result["test_only"] and not result["replayed"]
    replay = client.post("/api/like", headers=telegram(7), json={**body, "request_id": key})
    assert replay.json["id"] == result["id"] and replay.json["replayed"]
    assert client.post("/api/like", headers=headers,
                       json={**body, "uid": "789012345"}).json["code"] == "idempotency_conflict"
    assert client.post("/api/like", headers=headers,
                       json={**body, "request_id": str(uuid4())}).json["code"] == "idempotency_mismatch"
    repeated = client.post("/api/like", headers=telegram(7), json=payload())
    assert repeated.status_code == 429 and repeated.json["code"] == "daily_limit"
    assert int(repeated.headers["Retry-After"]) > 0 and repeated.json["resets_at"].endswith("+00:00")

    location = response.headers["Location"]
    with app.test_client() as fresh_client:
        assert fresh_client.get(location, headers=credentials).json["uid"] == "012345678"
        assert fresh_client.get(location, headers=telegram(8)).status_code == 404
        history = fresh_client.get("/api/like/requests", headers=credentials).json["items"]
        assert [item["id"] for item in history] == [result["id"]]
        assert fresh_client.get("/api/me", headers=telegram(7)).json["remaining_today"] == 0


def test_concurrent_same_key_observes_pending_and_never_resends(app, client, telegram, monkeypatch):
    from likes import LikeResult

    provider = setup_provider(monkeypatch)
    entered, release = Event(), Event()
    calls = []

    def dispatch(region, uid):
        calls.append((region, uid))
        entered.set()
        if not release.wait(10):
            raise RuntimeError("Test did not release the provider")
        return LikeResult("successful", likes_added=5)

    monkeypatch.setattr(provider, "submit", dispatch)
    client.get("/api/me", headers=telegram())
    body = payload()

    def send():
        with app.test_client() as request_client:
            return request_client.post("/api/like", headers=telegram(), json=body)

    with ThreadPoolExecutor(max_workers=2) as pool:
        pending = pool.submit(send)
        try:
            assert entered.wait(5)
            duplicate = send()
            assert duplicate.status_code == 202
            assert duplicate.json["status"] == "processing" and duplicate.json["replayed"]
        finally:
            release.set()
        result = pending.result(timeout=8)
    assert result.status_code == 200 and result.json["confirmed"]
    assert result.json["id"] == duplicate.json["id"] and calls == [("BD", "012345678")]


def test_timeout_is_observed_without_retry_or_confirmation(client, telegram, monkeypatch):
    from likes import LikeResult

    provider = setup_provider(monkeypatch)
    attempts = []
    monkeypatch.setattr(provider, "submit", lambda *args: attempts.append(args) or LikeResult(
        "unverified", provider_state="timeout"
    ))
    body = payload()
    response = client.post("/api/like", json=body, headers=telegram())
    assert response.json["status"] == "unverified" and not response.json["confirmed"]
    assert response.json["remaining_today"] == 0
    assert client.post("/api/like", json=body, headers=telegram()).json["replayed"]
    assert len(attempts) == 1
    state = client.get("/health/likes").json["provider"]
    assert state["state"] == "timeout" and state["last_source"] == "request"
    assert state["last_checked_at"] and "url" not in state and "token" not in state


def test_validation_and_minute_rate_limit(client, telegram, monkeypatch):
    import dbtools

    monkeypatch.setattr(dbtools, "time", lambda: 60 * 1000)
    setup_provider(monkeypatch)
    assert client.post("/api/like", headers=telegram(), json=payload(region="XX")).json["code"] == "invalid_region"
    bad = payload(uid="bad")
    for _ in range(9):
        assert client.post("/api/like", headers=telegram(), json=bad).json["code"] == "invalid_uid"
    result = client.post("/api/like", headers=telegram(), json=bad)
    assert result.status_code == 429 and result.json["code"] == "rate_limit"
    assert result.headers["Retry-After"] == "60"
    assert client.get("/api/like/requests", headers=telegram()).json["items"] == []


def test_provider_probe_and_admin_pause(client, telegram, monkeypatch):
    provider = setup_provider(monkeypatch)
    admin = telegram(99)
    path = "/api/admin/likes-provider/check"
    monkeypatch.setattr(provider, "health_url", "https://other.invalid/health")
    assert client.post(path, headers=admin).status_code == 409
    assert client.post(path, headers=telegram()).status_code == 403
    monkeypatch.setattr(provider, "health_url", "https://provider.invalid/health")
    observed = []

    def check(url, **kwargs):
        observed.append(url)
        assert not kwargs["allow_redirects"] and not kwargs.get("params")
        return nullcontext(SimpleNamespace(status_code=204))

    monkeypatch.setattr(requests, "get", check)
    state = client.post(path, headers=admin).json["provider"]
    assert state["last_source"] == "probe" and state["state"] == "responding"
    assert observed == ["https://provider.invalid/health"]
    assert client.post(path, headers=admin).status_code == 429

    response = client.post("/api/admin/likes-settings", headers=admin,
                           json={"daily_limit": 1, "channels": [], "paused": True})
    assert response.status_code == 200 and response.json["provider"]["paused"]
    assert not client.get("/health/likes").json["provider"]["available"]
    denied = client.post("/api/like", headers=telegram(), json=payload())
    assert denied.status_code == 503 and denied.json["code"] == "likes_paused"


def test_development_provider_cannot_run_on_render_or_confirm_likes(app, client, telegram, monkeypatch):
    from likes import load_likes_provider

    monkeypatch.setenv("LIKES_PROVIDER_MODE", "mock")
    monkeypatch.delenv("VEYRA_ENV", raising=False)
    assert not load_likes_provider().configured
    monkeypatch.setenv("VEYRA_ENV", "development")
    monkeypatch.setenv("RENDER", "true")
    assert not load_likes_provider().configured
    monkeypatch.delenv("RENDER")
    monkeypatch.setenv("APP_URL", "https://public.example.invalid")
    assert not load_likes_provider().configured
    monkeypatch.delenv("APP_URL")
    monkeypatch.setitem(app.extensions["store_auth"], "likes", load_likes_provider())
    result = client.post("/api/like", headers=telegram(), json=payload()).json
    assert result["status"] == "development_mock" and result["test_only"] and not result["confirmed"]
    assert result["likes_added"] is None
    assert client.get("/api/like/requests", headers=telegram()).json["items"][0]["test_only"]


def test_default_adapter_is_disabled_without_supplier(client, telegram):
    response = client.get("/health/likes")
    assert response.status_code == 200 and not response.json["provider"]["available"]
    assert not response.json["provider"]["player_lookup"]
    result = client.post("/api/like", headers=telegram(), json=payload())
    assert result.status_code == 503 and result.json["code"] == "provider_unavailable"
    assert client.get("/api/like/requests", headers=telegram()).json["items"] == []


def test_oversized_request_has_structured_error(client, telegram):
    result = client.post("/api/like", headers=telegram(), json=payload(extra="x" * 4096))
    assert result.status_code == 413 and result.json["code"] == "body_too_large"
