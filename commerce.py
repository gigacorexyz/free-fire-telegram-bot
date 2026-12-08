
import hashlib
import io
import os
import re
from datetime import datetime, timedelta
from uuid import UUID, uuid4
from urllib.parse import urlsplit

from flask import Blueprint, current_app, g, jsonify, request, send_file
from PIL import Image, ImageOps, UnidentifiedImageError
from sqlalchemy import func, or_, select

from dbtools import RuleError, allowed, as_api, db, insert, lock, now, utc
from legacy_models import Referral, SystemSetting, User
from likes import REGIONS, valid_player
from store_models import (
    AuditLog, Banner, CATEGORIES, Media, Payment, PaymentEvent, PointEntry, PointWallet,
    Product, StoreOrder, Task, TaskClaim,
)

store = Blueprint("store", __name__)
ORDER_SELECT = select(StoreOrder)
DEFAULT_SETTINGS = {
    "points_per_diamond": 3, "daily_ads": 3, "referral_points": 15,
    "daily_diamonds": 100, "account_diamonds": 10000, "redemptions": False,
    "refund_points": True, "referral_requires_delivery": True,
}
CURRENCY = "XTR"


def setting(key, default):
    row = db.session.get(SystemSetting, key)
    if row is None:
        return default
    if isinstance(default, bool):
        return row.value == "1"
    return int(row.value) if isinstance(default, int) else row.value


def save_setting(key, value):
    value = str(int(value)) if isinstance(value, bool) else str(value)
    stmt = insert(SystemSetting).values(key=key, value=value)
    db.session.execute(stmt.on_conflict_do_update(index_elements=["key"], set_={"value": value}))


def reward_setting(key):
    return setting(f"store_{key}", DEFAULT_SETTINGS[key])


def audit(actor, action, target, **details):
    db.session.add(AuditLog(actor=str(actor), action=action, target=str(target), details=details))


def auth():
    return current_app.extensions["store_auth"]


def bot():
    return current_app.extensions["telegram_bot"]


def supplier_name():
    # This setting is populated only after a manual fulfillment partnership is authorized.
    return os.getenv("AUTHORIZED_MANUAL_SUPPLIER", "").strip()[:100]


def body():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        raise RuleError("Expected a JSON object.")
    return data


def text_field(data, key, limit, required=False):
    value = data.get(key, "")
    if not isinstance(value, str) or len(value.strip()) > limit or (required and not value.strip()):
        raise RuleError(f"Enter a valid {key.replace('_', ' ')}.")
    return value.strip()


def number(data, key, low, high, optional=False):
    value = data.get(key)
    if value in (None, "") and optional:
        return None
    if type(value) is not int or not low <= value <= high:
        raise RuleError(f"{key.replace('_', ' ').capitalize()} must be between {low} and {high}.")
    return value


def flag(data, key, default=False):
    value = data.get(key, default)
    if type(value) is not bool:
        raise RuleError(f"{key.replace('_', ' ').capitalize()} must be true or false.")
    return value


def timestamp(data, key):
    value = text_field(data, key, 35)
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        raise RuleError(f"Enter a valid {key.replace('_', ' ')}.") from None
    if parsed.tzinfo is None:
        raise RuleError("Date and time must include a timezone.")
    return parsed


def window(data):
    start, end = timestamp(data, "starts_at"), timestamp(data, "ends_at")
    if start and end and end <= start:
        raise RuleError("End time must follow the start time.")
    return start, end


def date_string(value):
    return utc(value).isoformat() if value else None


def request_id(data):
    try:
        value = text_field(data, "request_id", 36, required=True)
        parsed = UUID(value)
        if parsed.version != 4 or str(parsed) != value.lower():
            raise ValueError
        return str(parsed)
    except ValueError:
        raise RuleError("Invalid request identifier.") from None


def public_media(media_id):
    return f"/media/{media_id}" if media_id else None


def media_id(data, key, public=True, owner_id=None):
    value = text_field(data, key, 64)
    if not value:
        return None
    item = db.session.get(Media, value)
    if not item or item.public != public or (owner_id is not None and item.owner_id != owner_id):
        raise RuleError("Image not found.", 404)
    return value


def normalize_image(file):
    payload = file.read(2 * 1024 * 1024 + 1)
    if not payload or len(payload) > 2 * 1024 * 1024:
        raise RuleError("Use an image of 2 MB or less.", 413)
    try:
        with Image.open(io.BytesIO(payload), formats=["JPEG", "PNG", "WEBP"]) as original:
            if original.width * original.height > 6_000_000 or getattr(original, "n_frames", 1) != 1:
                raise RuleError("Use a still image of 6 megapixels or less.")
            image = ImageOps.exif_transpose(original)
            image.thumbnail((1600, 1600))
            result = io.BytesIO()
            image.convert("RGBA" if "A" in image.getbands() else "RGB").save(result, "WEBP", quality=85)
            return result.getvalue()
    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError):
        raise RuleError("Upload a valid JPEG, PNG or WebP image.") from None


@store.before_request
@as_api
def authenticate_store():
    path = request.path
    if path == "/media" or path.startswith("/media/"):
        return None
    if path == "/api/store/catalog" and request.method == "GET":
        return None
    g.store_user = auth()["user"]()
    if g.store_user is None:
        raise RuleError("Open the Mini App from Telegram to continue.", 401)
    if g.store_user.is_banned:
        raise RuleError("Your account is disabled.", 403)
    staff = path.startswith("/api/admin/store/")
    if staff and not auth()["is_admin"](g.store_user.id):
        raise RuleError("Administrator access required.", 403)
    if not staff and request.method != "GET":
        if not auth()["membership"](g.store_user.id):
            raise RuleError("Join the required Telegram channels first.", 403)
        if auth()["maintenance"]() and not auth()["is_admin"](g.store_user.id):
            raise RuleError("The service is temporarily under maintenance.", 503)
    if request.method != "GET":
        if not allowed("store-write", g.store_user.id, 50 if staff else 15, 60):
            raise RuleError("Too many requests. Try again in a minute.", 429)


@store.route("/media/<string:identifier>")
def public_image(identifier):
    item = db.session.get(Media, identifier) if len(identifier) == 64 else None
    if not item or not item.public:
        return "", 404
    response = send_file(io.BytesIO(item.image), mimetype="image/webp", max_age=86400, etag=identifier)
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


@store.post("/api/store/proof")
@store.post("/api/admin/store/image")
@as_api
def upload_image():
    staff = request.path.startswith("/api/admin/")
    public = staff and request.form.get("visibility") != "private"
    file = request.files.get("image")
    if not file:
        raise RuleError("Select an image.")
    if not allowed("image-upload", g.store_user.id, 10 if staff else 4, 3600):
        raise RuleError("Image upload limit reached.", 429)
    image = normalize_image(file)
    prefix = b"public" if public else f"private:{g.store_user.id}".encode()
    digest = hashlib.sha256(prefix + image).hexdigest()
    stmt = insert(Media).values(id=digest, image=image, owner_id=g.store_user.id, public=public)
    db.session.execute(stmt.on_conflict_do_nothing())
    db.session.commit()
    return jsonify(id=digest, url=public_media(digest) if public else None), 201


@store.get("/api/admin/store/proof/<identifier>")
@as_api
def inspect_proof(identifier):
    item = db.session.get(Media, identifier)
    if not item or item.public:
        raise RuleError("Proof not found.", 404)
    response = send_file(io.BytesIO(item.image), mimetype="image/webp", max_age=0)
    response.headers["Cache-Control"] = "private, no-store"
    return response


def sellable(product, points=False):
    allowed_to_charge = points or (product.stars and current_app.config["TELEGRAM_ENABLED"] and auth()["support"]())
    return bool(
        product.enabled and not product.archived and product.sku and product.regions
        and supplier_name() and allowed_to_charge
    )


def product_json(item, staff=False):
    result = {
        "id": item.id, "name": item.name, "category": item.category, "quantity": item.quantity,
        "price_minor": item.price_minor, "discount_minor": item.discount_minor, "stars": item.stars,
        "regions": item.regions, "benefits": item.benefits, "validity_days": item.validity_days,
        "delivery_estimate": item.delivery_estimate, "image": public_media(item.image_id),
        "available": sellable(item), "featured": item.featured,
    }
    if staff:
        result.update(cost_minor=item.cost_minor, sku=item.sku, enabled=item.enabled,
                      position=item.position, image_id=item.image_id, archived=item.archived)
    return result


def active_window(model):
    current = now()
    return (
        model.enabled.is_(True), or_(model.starts_at.is_(None), model.starts_at <= current),
        or_(model.ends_at.is_(None), model.ends_at > current),
    )


def banner_json(item):
    return {
        "id": item.id, "title": item.title, "category": item.category, "image": public_media(item.image_id),
        "image_id": item.image_id, "starts_at": date_string(item.starts_at), "ends_at": date_string(item.ends_at),
        "position": item.position, "enabled": item.enabled,
    }


@store.get("/api/store/catalog")
def catalog():
    products = db.session.scalars(
        select(Product).where(Product.archived.is_(False)).order_by(Product.position, Product.id)
    )
    banners = db.session.scalars(select(Banner).where(*active_window(Banner)).order_by(Banner.position, Banner.id))
    return jsonify(
        categories=CATEGORIES, regions=REGIONS, products=[product_json(item) for item in products],
        banners=[banner_json(item) for item in banners],
        free_likes={
            "regions": sorted(auth()["likes"].regions),
            "available": auth()["likes"].configured and current_app.config["TELEGRAM_ENABLED"],
        },
        maintenance=auth()["maintenance"](),
    )


def order_json(order, staff=False):
    payment_status = order.payment_status
    if order.expires_at and payment_status in {"awaiting_payment", "pending"}:
        grace = timedelta(minutes=20) if payment_status == "pending" else timedelta()
        if utc(order.expires_at) + grace <= now():
            payment_status = "expired"
    result = {
        "id": order.id, "category": order.category, "name": order.product_name, "quantity": order.quantity,
        "kind": order.kind, "region": order.region, "uid": order.uid, "stars": order.stars,
        "amount_minor": order.amount_minor, "point_cost": order.point_cost,
        "payment_status": payment_status, "fulfillment_status": order.fulfillment_status,
        "created_at": date_string(order.created_at), "expires_at": date_string(order.expires_at),
        "delivered_at": date_string(order.delivered_at), "activated_at": date_string(order.activated_at),
        "membership_expires_at": date_string(order.membership_expires_at),
    }
    if staff:
        notes = db.session.scalars(select(AuditLog).filter_by(target=order.id, action="order_note")
                                   .order_by(AuditLog.id.desc()).limit(10))
        pay = db.session.get(Payment, order.id)
        events = db.session.scalars(select(PaymentEvent).filter_by(order_id=order.id)
                                    .order_by(PaymentEvent.created_at.desc()).limit(20))
        result.update(
            user_id=str(order.user_id), sku=order.sku, supplier=order.supplier,
            supplier_reference=order.supplier_reference, evidence_id=order.supplier_evidence_id,
            fulfillment_note=order.fulfillment_note,
            charge_id=pay.charge_id if pay else None,
            paid_at=date_string(pay.paid_at) if pay else None,
            events=[{"event": event.event, "at": date_string(event.created_at)} for event in events],
            notes=[{"text": item.details["reason"], "by": item.actor, "at": date_string(item.created_at)}
                   for item in notes],
        )
    return result


def owned_order(identifier, user_id):
    order = db.session.scalar(ORDER_SELECT.filter_by(id=identifier, user_id=user_id))
    if not order:
        raise RuleError("Order not found.", 404)
    return order


@store.get("/api/store/orders")
def orders():
    items = db.session.scalars(
        ORDER_SELECT.filter_by(user_id=g.store_user.id).order_by(StoreOrder.created_at.desc()).limit(50)
    )
    return jsonify(items=[order_json(item) for item in items])


@store.get("/api/store/orders/<identifier>")
@as_api
def order_info(identifier):
    return jsonify(order_json(owned_order(identifier, g.store_user.id)))


def create_order(user_id, data, points=False):
    user = lock(User, user_id)
    if not user or user.is_banned:
        raise RuleError("Your account is disabled.", 403)
    product_id = text_field(data, "product_id", 36, required=True)
    key = request_id(data)
    region, uid = valid_player(data.get("region"), data.get("uid"))
    prior = db.session.scalar(ORDER_SELECT.filter_by(user_id=user_id, request_key=key))
    kind = "redemption" if points else "purchase"
    if prior:
        if (prior.product_id, prior.uid, prior.region, prior.kind) != (product_id, uid, region, kind):
            raise RuleError("This confirmation belongs to a different order.", 409)
        return prior
    product = db.session.get(Product, product_id)
    if not product or not sellable(product, points=points) or region not in product.regions:
        raise RuleError("This item is unavailable in the selected region.", 409)
    order = StoreOrder(
        id=uuid4().hex, request_key=key, user_id=user.id, product_id=product.id, kind=kind,
        product_name=product.name, category=product.category, quantity=product.quantity,
        validity_days=product.validity_days, region=region, uid=uid, sku=product.sku, supplier=supplier_name(),
        amount_minor=0 if points else (product.discount_minor or product.price_minor),
        stars=None if points else product.stars, payment_status="points" if points else "awaiting_payment",
        fulfillment_status="pending" if points else "not_started",
        expires_at=None if points else now() + timedelta(minutes=20),
    )
    if points:
        if product.category != "diamonds" or not reward_setting("redemptions"):
            raise RuleError("Diamond redemption is unavailable.", 409)
        order.point_cost = product.quantity * reward_setting("points_per_diamond")
        if data.get("point_cost") != order.point_cost:
            raise RuleError("The conversion changed. Refresh and review the new total.", 409)
        today = now().replace(hour=0, minute=0, second=0, microsecond=0)
        base = select(func.coalesce(func.sum(StoreOrder.quantity), 0)).filter_by(
            user_id=user.id, kind="redemption", payment_status="points"
        )
        for total, maximum in (
            (db.session.scalar(base.where(StoreOrder.created_at >= today)), reward_setting("daily_diamonds")),
            (db.session.scalar(base), reward_setting("account_diamonds")),
        ):
            if total + product.quantity > maximum:
                raise RuleError("This redemption exceeds your limit.", 409)
        change_points(user.id, -order.point_cost, "redemption", f"redemption:{order.id}", "Diamond redemption")
    else:
        if data.get("stars") != order.stars or data.get("amount_minor") != order.amount_minor:
            raise RuleError("The price changed. Refresh the store and review the new total.", 409)
        if data.get("accept_terms") is not True:
            raise RuleError("Accept the store terms before continuing.")
    db.session.add(order)
    db.session.flush()
    if not points:
        db.session.add(Payment(order_id=order.id))
        payment_event(order.id, f"terms-v1:{order.id}", "terms_v1_accepted")
    db.session.commit()
    return order


@store.post("/api/store/orders")
@as_api
def open_order():
    return jsonify(order_json(create_order(g.store_user.id, body()))), 201


@store.post("/api/store/redeem")
@as_api
def redeem():
    return jsonify(order_json(create_order(g.store_user.id, body(), points=True))), 201


@store.post("/api/store/orders/<identifier>/invoice")
@as_api
def invoice(identifier):
    order = owned_order(identifier, g.store_user.id)
    if order_json(order)["payment_status"] != "awaiting_payment":
        raise RuleError("This order cannot accept a new payment.", 409)
    if supplier_name() != order.supplier or not current_app.config["TELEGRAM_ENABLED"]:
        raise RuleError("Checkout is unavailable.", 503)
    from telebot.types import LabeledPrice

    try:
        link = bot().create_invoice_link(
            title=order.product_name, description=f"Free Fire UID {order.uid} • {order.region}",
            payload=order.id, provider_token="", currency=CURRENCY,
            prices=[LabeledPrice(order.product_name[:32], order.stars)],
        )
    except Exception as err:
        current_app.logger.warning("Telegram invoice unavailable (%s)", type(err).__name__)
        raise RuleError("Telegram could not open checkout. Try again from Orders.", 503) from None
    if not isinstance(link, str) or not link.startswith("https://t.me/"):
        raise RuleError("Telegram did not return a checkout link.", 503)
    return jsonify(link=link)


@store.post("/api/store/orders/<identifier>/cancel")
@as_api
def cancel_order(identifier):
    owned_order(identifier, g.store_user.id)
    order = lock(StoreOrder, identifier)
    if order_json(order)["payment_status"] != "awaiting_payment":
        raise RuleError("This order can no longer be cancelled.", 409)
    order.payment_status = "cancelled"
    db.session.commit()
    return jsonify(order_json(order))


def payment_event(order_id, key, event):
    stmt = insert(PaymentEvent).values(order_id=order_id, key=key, event=event)
    db.session.execute(stmt.on_conflict_do_nothing())


def pre_checkout(query):
    payload = query.invoice_payload
    order = lock(StoreOrder, payload) if re.fullmatch(r"[a-f0-9]{32}", payload or "") else None
    valid = False
    if (
        order and order.kind == "purchase" and order.user_id == query.from_user.id
        and order.stars == query.total_amount and query.currency == CURRENCY
    ):
        payment = db.session.get(Payment, order.id)
        valid = payment.pre_checkout_id == query.id and order.payment_status == "pending"
        payer = db.session.get(User, order.user_id)
        if (
            not valid and order_json(order)["payment_status"] == "awaiting_payment"
            and supplier_name() == order.supplier and auth()["support"]()
            and payer and not payer.is_banned and not auth()["maintenance"]()
        ):
            payment.pre_checkout_id = query.id
            order.payment_status = "pending"
            payment_event(order.id, f"pre:{query.id}", "pre_checkout_approved")
            valid = True
    db.session.commit()
    bot().answer_pre_checkout_query(
        query.id, ok=valid, error_message=None if valid else "This order cannot accept payment. Open Orders to check it."
    )


def accept_payment(user_id, data, refunded=False):
    order_id = data.invoice_payload
    if not re.fullmatch(r"[a-f0-9]{32}", order_id or ""):
        return
    order = lock(StoreOrder, order_id)
    charge = data.telegram_payment_charge_id
    if not order or not isinstance(charge, str) or not re.fullmatch(r"[A-Za-z0-9_:+/=-]{1,255}", charge):
        db.session.rollback()
        return
    payment = db.session.get(Payment, order.id)
    if (
        not payment or order.user_id != user_id or data.currency != CURRENCY or data.total_amount != order.stars
        or (payment.charge_id and payment.charge_id != charge)
    ):
        payment_event(order.id, f"mismatch:{hashlib.sha256(charge.encode()).hexdigest()}", "payment_mismatch")
        db.session.commit()
        return
    if refunded:
        if payment.charge_id == charge and payment.refunded_at is None:
            payment.refunded_at = now()
            order.payment_status = "refunded"
            if order.fulfillment_status != "delivered":
                order.fulfillment_status = "cancelled"
            payment_event(order.id, f"refund:{charge}", "refund_confirmed")
    elif not payment.charge_id and payment.pre_checkout_id and order.payment_status == "pending":
        # The order row serializes duplicates. The unique charge constraint protects across orders.
        existing = db.session.scalar(select(Payment.order_id).filter_by(charge_id=charge))
        if existing is None:
            payment.charge_id = charge
            payment.paid_at = now()
            order.payment_status = "paid"
            order.fulfillment_status = "pending"
            payment_event(order.id, f"paid:{charge}", "payment_confirmed")
        else:
            payment_event(order.id, f"duplicate:{order.id}", "charge_already_used")
    db.session.commit()


def change_points(user_id, amount, source, key, reason):
    if db.session.get(PointEntry, key):
        return False
    wallet = db.session.get(PointWallet, user_id)
    if wallet is None:
        wallet = PointWallet(user_id=user_id, balance=0)
        db.session.add(wallet)
    if wallet.balance + amount < 0:
        raise RuleError("Insufficient points.", 409)
    wallet.balance += amount
    db.session.add(PointEntry(key=key, user_id=user_id, amount=amount, source=source, reason=reason))
    return True


def reward_referral(referred_id):
    info = db.session.scalar(select(Referral).filter_by(referred_user_id=referred_id))
    if not info or info.referrer_user_id == referred_id:
        return False
    if reward_setting("referral_requires_delivery") and not db.session.scalar(
        select(StoreOrder.id).filter_by(user_id=referred_id, kind="purchase",
                                       payment_status="paid", fulfillment_status="delivered").limit(1)
    ):
        return False
    referrer = lock(User, info.referrer_user_id)
    if not referrer or referrer.is_banned:
        return False
    amount = reward_setting("referral_points")
    return bool(amount and change_points(
        referrer.id, amount, "referral", f"referral:{referred_id}", "Eligible referral"
    ))


def task_json(item, staff=False):
    result = {
        "id": item.id, "title": item.title, "description": item.description, "points": item.points,
        "kind": item.kind, "link": item.link, "channel": item.channel,
        "image": public_media(item.image_id), "ends_at": date_string(item.ends_at),
        "verified_buyer_only": item.verified_buyer_only,
    }
    if staff:
        result.update(
            enabled=item.enabled, starts_at=date_string(item.starts_at), max_claims=item.max_claims,
            image_id=item.image_id, archived=item.archived,
        )
    return result


@store.get("/api/store/rewards")
def rewards():
    user_id = g.store_user.id
    wallet = db.session.get(PointWallet, user_id)
    rows = db.session.execute(
        select(PointEntry.source, func.sum(PointEntry.amount), func.count(PointEntry.key))
        .filter_by(user_id=user_id).group_by(PointEntry.source)
    ).all()
    amounts = {source: int(amount) for source, amount, _ in rows}
    earned = db.session.scalar(select(func.coalesce(func.sum(PointEntry.amount), 0)).filter_by(user_id=user_id)
                               .where(PointEntry.amount > 0, PointEntry.source != "point_refund"))
    spent = db.session.scalar(select(func.coalesce(func.sum(PointEntry.amount), 0)).filter_by(user_id=user_id)
                              .where(PointEntry.source == "redemption"))
    entries = db.session.scalars(
        select(PointEntry).filter_by(user_id=user_id).order_by(PointEntry.created_at.desc()).limit(40)
    )
    tasks = db.session.scalars(select(Task).where(*active_window(Task), Task.archived.is_(False))
                               .order_by(Task.ends_at.desc()).limit(40))
    claims = db.session.scalars(select(TaskClaim).filter_by(user_id=user_id))
    rate = reward_setting("points_per_diamond")
    diamond_products = db.session.scalars(
        select(Product).filter_by(category="diamonds", archived=False).order_by(Product.position)
    )
    invite_count = db.session.scalar(select(func.count(Referral.id)).filter_by(referrer_user_id=user_id))
    return jsonify(
        balance=wallet.balance if wallet else 0, earned=earned, spent=abs(spent),
        redemptions=[order_json(item) for item in db.session.scalars(ORDER_SELECT.filter_by(
            kind="redemption", user_id=user_id).order_by(StoreOrder.created_at.desc()).limit(20))],
        referral_points=amounts.get("referral", 0), task_points=amounts.get("task", 0),
        eligible_referrals=next((count for source, _, count in rows if source == "referral"), 0),
        referred=invite_count, referral_reward=reward_setting("referral_points"),
        referral_requires_delivery=reward_setting("referral_requires_delivery"),
        ads=ad_status(user_id), rate=rate,
        daily_diamonds=reward_setting("daily_diamonds"), account_diamonds=reward_setting("account_diamonds"),
        packages=[dict(product_json(item), point_cost=item.quantity * rate) for item in diamond_products
                  if reward_setting("redemptions") and sellable(item, points=True)],
        ledger=[{"amount": item.amount, "source": item.source, "reason": item.reason,
                 "at": date_string(item.created_at)} for item in entries],
        tasks=[task_json(item) for item in tasks], claims={item.task_id: item.status for item in claims},
    )


@store.post("/api/store/tasks/<identifier>/claim")
@as_api
def claim(identifier):
    data = body()
    item = db.session.scalar(select(Task).where(Task.id == identifier, *active_window(Task), Task.archived.is_(False)))
    if not item:
        raise RuleError("This task is closed.", 409)
    user_id = g.store_user.id
    channel = item.channel
    if item.kind == "channel" and not auth()["channel_member"](channel, user_id):
        raise RuleError("Telegram has not confirmed membership in that channel.", 409)
    item = lock(Task, identifier)
    if (not item.enabled or item.archived or item.channel != channel
        or (item.starts_at and utc(item.starts_at) > now()) or (item.ends_at and utc(item.ends_at) <= now())):
        raise RuleError("This task changed. Refresh and try again.", 409)
    if item.verified_buyer_only and not db.session.scalar(
        select(StoreOrder.id).filter_by(user_id=user_id, kind="purchase", payment_status="paid",
                                       fulfillment_status="delivered").limit(1)
    ):
        raise RuleError("This task requires a completed purchase.", 403)
    existing = db.session.scalar(select(TaskClaim).filter_by(task_id=item.id, user_id=user_id))
    if existing:
        raise RuleError(f"Your claim is {existing.status}.", 409)
    count = db.session.scalar(select(func.count(TaskClaim.id)).filter_by(task_id=item.id)
                              .where(TaskClaim.status != "rejected"))
    if item.max_claims is not None and count >= item.max_claims:
        raise RuleError("This task has reached its claim limit.", 409)
    proof = media_id(data, "evidence_id", public=False, owner_id=user_id) if item.kind == "manual" else None
    if item.kind == "manual" and not proof:
        raise RuleError("A screenshot is required for manual review.")
    record = TaskClaim(id=uuid4().hex, task_id=item.id, user_id=user_id,
                       status="approved" if item.kind == "channel" else "pending",
                       points=item.points, evidence_id=proof)
    db.session.add(record)
    if record.status == "approved":
        lock(User, user_id)
        change_points(user_id, record.points, "task", f"task:{record.id}", item.title)
    db.session.commit()
    return jsonify(status=record.status), 201


def ad_status(user_id):
    from ads import rewarded_status

    return rewarded_status(user_id, reward_setting("daily_ads"))
