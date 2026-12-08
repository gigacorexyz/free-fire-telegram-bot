
import io
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from types import SimpleNamespace
from uuid import uuid4

from PIL import Image


def provider(monkeypatch):
    monkeypatch.setenv("AUTHORIZED_MANUAL_SUPPLIER", "Authorized provider fixture")
    monkeypatch.setenv("SUPPORT_TELEGRAM_USERNAME", "ArenaSupportFixture")


def product(client, telegram, category="likes", quantity=100):
    response = client.post("/api/admin/store/products", headers=telegram(99), json={
        "category": category, "name": "Approved package fixture", "quantity": quantity, "price_minor": 2000,
        "stars": 25, "sku": "test-package", "regions": ["BD"], "enabled": True, "position": 0,
    })
    assert response.status_code == 200, response.get_json()
    return response.json["id"]


def make_order(client, telegram, item, user=7, stars=25, key=None):
    return client.post("/api/store/orders", headers=telegram(user), json={
        "product_id": item, "uid": "123456789", "region": "BD", "stars": stars, "amount_minor": 2000,
        "request_id": key or str(uuid4()), "accept_terms": True,
    })


def payment_message(order, user=7, amount=25, charge=None, currency="XTR"):
    return {
        "update_id": 15,
        "message": {
            "message_id": 56, "date": 1700000000, "chat": {"id": user, "type": "private"},
            "from": {"id": user, "is_bot": False, "first_name": "Fixture"},
            "successful_payment": {
                "invoice_payload": order, "currency": currency, "total_amount": amount,
                "telegram_payment_charge_id": charge or "test-charge", "provider_payment_charge_id": "",
            },
        },
    }


def image_bytes():
    file = io.BytesIO()
    Image.new("RGB", (120, 60), (30, 55, 95)).save(file, "PNG")
    file.seek(0)
    return file


def test_catalog_is_fail_closed_and_existing_schema_is_preserved(client, app, telegram):
    from main import initialize
    from dbtools import db
    from legacy_models import LikeRequest, RewardWallet, User

    products = client.get("/api/store/catalog").json["products"]
    assert [item["price_minor"] for item in products] == [2000, 5000, 9000]
    assert not any(item["available"] for item in products)
    assert make_order(client, telegram, products[0]["id"]).status_code == 409
    with app.app_context():
        db.session.add(User(id=8, first_name="Existing"))
        db.session.commit()
        db.session.add(RewardWallet(user_id=8, coins=40))
        db.session.add(LikeRequest(user_id=8, region="BD", game_uid="123456789", status="MOCK"))
        db.session.commit()
    # The same additive startup upgrade can run over existing rows.
    initialize()
    assert client.get("/api/store/catalog").json["products"] == products
    with app.app_context():
        assert db.session.get(RewardWallet, 8).coins == 40
    assert client.get("/api/history", headers=telegram(8)).json["items"][0]["status"] == "MOCK"


def test_payment_verification_duplicates_ownership_fulfillment_and_refund(client, app, telegram, monkeypatch):
    import main
    from commerce import pre_checkout
    from conftest import SECRET
    from dbtools import db
    from store_models import Payment, PaymentEvent

    provider(monkeypatch)
    monkeypatch.setattr(main, "BOT_MODE", "webhook")
    item = product(client, telegram)
    assert make_order(client, telegram, item, stars=1).status_code == 409
    key = str(uuid4())
    response = make_order(client, telegram, item, key=key)
    assert response.status_code == 201
    order = response.json["id"]
    assert make_order(client, telegram, item, key=key).json["id"] == order
    assert client.get(f"/api/store/orders/{order}", headers=telegram(8)).status_code == 404
    assert client.post(f"/api/store/orders/{order}/invoice", headers=telegram(8)).status_code == 404
    path = f"/api/admin/store/orders/{order}"
    assert client.post(path, headers=telegram(99), json={"action": "processing", "reason": "Supplier queue"}).status_code == 409
    invoice_args = {}
    monkeypatch.setattr(main.bot, "create_invoice_link", lambda **kw: invoice_args.update(kw) or "https://t.me/$invoice")
    assert client.post(f"/api/store/orders/{order}/invoice", headers=telegram()).status_code == 200
    assert invoice_args["prices"][0].amount == 25 and invoice_args["currency"] == "XTR"
    token = {"X-Telegram-Bot-Api-Secret-Token": SECRET}
    assert client.post(main.WEBHOOK_PATH, json=payment_message(order)).status_code == 403
    assert client.post(main.WEBHOOK_PATH, json=payment_message(order), headers=token).status_code == 200
    assert client.get(f"/api/store/orders/{order}", headers=telegram()).json["payment_status"] == "awaiting_payment"
    checks = []
    monkeypatch.setattr(main.bot, "answer_pre_checkout_query", lambda ident, ok, **kw: checks.append((ident, ok)))
    with app.app_context():
        for user, amount, key in ((8, 25, "bad-user"), (7, 5, "bad-amount"), (7, 25, "checkout"), (7, 25, "new-checkout")):
            pre_checkout(SimpleNamespace(id=key, invoice_payload=order, from_user=SimpleNamespace(id=user),
                                         total_amount=amount, currency="XTR"))
    assert checks == [("bad-user", False), ("bad-amount", False), ("checkout", True), ("new-checkout", False)]
    assert client.post(main.WEBHOOK_PATH, json=payment_message(order, amount=2), headers=token).status_code == 200
    assert client.get(f"/api/store/orders/{order}", headers=telegram()).json["payment_status"] == "pending"
    for _ in range(2):
        assert client.post(main.WEBHOOK_PATH, json=payment_message(order), headers=token).status_code == 200
    assert client.get(f"/api/store/orders/{order}", headers=telegram()).json["payment_status"] == "paid"
    with app.app_context():
        assert db.session.query(Payment).filter_by(charge_id="test-charge").count() == 1
        assert db.session.query(PaymentEvent).filter_by(event="payment_confirmed").count() == 1
    assert client.post(path, headers=telegram(99), json={"action": "processing", "reason": "Submitted"}).status_code == 200
    assert client.post(path, headers=telegram(99), json={
        "action": "delivered", "reason": "Missing receipt", "supplier_reference": "confirmed-1",
    }).status_code == 400
    proof = client.post("/api/admin/store/image", headers=telegram(99),
                        data={"image": (image_bytes(), "proof.png"), "visibility": "private"}).json["id"]
    assert client.get("/media/" + proof).status_code == 404
    assert client.post(path, headers=telegram(99), json={
        "action": "failed", "reason": "Supplier declined", "supplier_reference": "failed-1", "evidence_id": proof,
    }).status_code == 200
    refunds = []
    monkeypatch.setattr(main.bot, "refund_star_payment", lambda *args: refunds.append(args) or True)
    for code in (200, 409):
        assert client.post(path, headers=telegram(99), json={"action": "refund", "reason": "Failed delivery"}).status_code == code
    assert refunds == [(7, "test-charge")]
    assert client.get(f"/api/store/orders/{order}", headers=telegram()).json["payment_status"] == "refunded"


def test_redemption_deduction_is_atomic_under_concurrency(app, client, telegram, monkeypatch):
    from commerce import change_points, save_setting
    from dbtools import db, lock
    from legacy_models import User

    provider(monkeypatch)
    item = product(client, telegram, category="diamonds", quantity=10)
    client.get("/api/me", headers=telegram())
    with app.app_context():
        save_setting("store_redemptions", True)
        lock(User, 7)
        change_points(7, 30, "admin", "test-initial", "Fixture balance")
        db.session.commit()

    def redeem(index):
        with app.test_client() as session:
            return session.post("/api/store/redeem", headers=telegram(), json={
                "product_id": item, "region": "BD", "uid": "123456789",
                "request_id": str(uuid4()), "point_cost": 30,
            }).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(redeem, range(2))) == [201, 409]
    data = client.get("/api/store/rewards", headers=telegram()).json
    assert data["balance"] == 0 and data["spent"] == 30
    assert len(data["redemptions"]) == 1


def test_new_user_only_referral_and_idempotent_rewards(client, app, telegram):
    from commerce import reward_referral, save_setting
    from dbtools import db
    from legacy_models import Referral

    for identifier, ref in ((7, None), (8, "ref_7"), (8, "ref_10"), (7, "ref_8"), (9, "ref_9")):
        assert client.get("/api/me", headers=telegram(identifier, start=ref)).status_code == 200
    with app.app_context():
        assert [(row.referrer_user_id, row.referred_user_id) for row in db.session.query(Referral)] == [(7, 8)]
        assert not reward_referral(8)
        save_setting("store_referral_requires_delivery", False)
        assert reward_referral(8)
        assert not reward_referral(8)
        db.session.commit()
    data = client.get("/api/store/rewards", headers=telegram()).json
    assert data["balance"] == 15 and data["eligible_referrals"] == 1


def test_ad_reward_is_server_verified_and_capped(client, telegram, monkeypatch):
    monkeypatch.setenv("MONETAG_APPROVED_FOR_DIAMOND_REWARDS", "1")
    monkeypatch.setenv("MONETAG_ZONE_ID", "123456")
    monkeypatch.setenv("MONETAG_POSTBACK_SECRET", "a" * 40)
    monkeypatch.setenv("MONETAG_SDK_URL", "https://ads.example.invalid/sdk.js")
    for _ in range(3):
        view = client.post("/api/store/ads/session", headers=telegram(), json={})
        assert view.status_code == 201
        args = {"ymid": view.json["ymid"], "request_var": "daily_points", "zone_id": "123456",
                "event_type": "impression", "reward_event_type": "valued", "telegram_id": "7"}
        assert client.get("/callbacks/monetag", query_string=args).status_code == 403
        for __ in range(2):
            assert client.get("/callbacks/monetag", query_string={**args, "secret": "a" * 40}).status_code == 204
    data = client.get("/api/store/rewards", headers=telegram()).json
    assert data["balance"] == 3 and data["ads"]["remaining_today"] == 0
    assert client.post("/api/store/ads/session", headers=telegram(), json={}).status_code == 429


def test_task_proof_access_membership_and_duplicate_claim(client, telegram, monkeypatch):
    from types import SimpleNamespace
    from main import bot

    payload = {"title": "Community task", "description": "Join Community", "kind": "channel",
               "channel": "@testchannel", "points": 3, "max_claims": 1, "enabled": True}
    task = client.post("/api/admin/store/tasks", headers=telegram(99), json=payload)
    assert task.status_code == 200
    route = "/api/store/tasks/" + task.json["id"] + "/claim"
    monkeypatch.setattr(bot, "get_chat_member", lambda *args: SimpleNamespace(status="left"))
    assert client.post(route, headers=telegram(), json={}).status_code == 409
    monkeypatch.setattr(bot, "get_chat_member", lambda *args: SimpleNamespace(status="member"))
    assert client.post(route, headers=telegram(), json={}).status_code == 201
    assert client.post(route, headers=telegram(), json={}).status_code == 409
    assert client.post(route, headers=telegram(8), json={}).status_code == 409
    assert client.get("/api/store/rewards", headers=telegram()).json["balance"] == 3
    proof = client.post("/api/store/proof", headers=telegram(), data={"image": (image_bytes(), "proof.png")})
    assert proof.status_code == 201
    receipt = "/api/admin/store/proof/" + proof.json["id"]
    assert client.get(receipt, headers=telegram(8)).status_code == 403
    assert client.get(receipt, headers=telegram(99)).content_type == "image/webp"
    assert client.post("/api/store/proof", headers=telegram(), data={
        "image": (io.BytesIO(b"<html>not an image</html>"), "fake.webp")
    }).status_code == 400


def test_dashboard_csrf_and_splash_markup(client):
    got = client.get("/dashboard/login")
    assert got.status_code == 200 and "csrf_token" in got.text
    assert client.post("/dashboard/login", data={"username": "admin"}).status_code == 403
    page = client.get("/app")
    assert page.status_code == 200 and page.headers["Cache-Control"] == "no-store"
    assert 'id="splash"' in page.text and "65443.png?v=" in page.text
    assert page.text.index('id="splash"') < page.text.index('id="site"')
