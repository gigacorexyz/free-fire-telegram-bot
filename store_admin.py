
import re
from datetime import timedelta
from urllib.parse import urlsplit
from uuid import uuid4

from flask import current_app, g, jsonify, request
from sqlalchemy import func, or_, select

from commerce import (
    CATEGORIES, DEFAULT_SETTINGS, ORDER_SELECT, audit, banner_json, body, bot, change_points,
    date_string, flag, media_id, number, order_json, payment_event, product_json, request_id,
    reward_referral, reward_setting, save_setting, store, supplier_name, task_json, text_field,
    timestamp, window,
)
from dbtools import RuleError, as_api, db, lock, now, utc
from legacy_models import Referral, User
from likes import PlayerActivity, REGIONS
from store_models import AuditLog, Banner, Payment, PointEntry, PointWallet, Product, StoreOrder, Task, TaskClaim


def admin_id():
    return g.store_user.id


@store.get("/api/admin/store/catalog")
def admin_catalog():
    products = db.session.scalars(select(Product).order_by(Product.position))
    banners = db.session.scalars(select(Banner).order_by(Banner.position))
    return jsonify(
        products=[product_json(item, staff=True) for item in products if not item.archived],
        banners=[banner_json(item) for item in banners], supplier=supplier_name() or None,
    )


@store.post("/api/admin/store/products")
@store.post("/api/admin/store/products/<identifier>")
@as_api
def save_product(identifier=None):
    data = body()
    item = lock(Product, identifier) if identifier else Product(id=str(uuid4()))
    if not item or item.archived:
        raise RuleError("Product not found.", 404)
    category = text_field(data, "category", 10, required=True)
    if category not in CATEGORIES:
        raise RuleError("Select a product category.")
    item.category = category
    item.name = text_field(data, "name", 100, required=True)
    item.quantity = number(data, "quantity", 1, 100000)
    item.price_minor = number(data, "price_minor", 1, 100000000)
    item.discount_minor = number(data, "discount_minor", 1, item.price_minor - 1, optional=True)
    item.cost_minor = number(data, "cost_minor", 0, 100000000, optional=True)
    item.stars = number(data, "stars", 1, 1000000, optional=True)
    item.sku = text_field(data, "sku", 100) or None
    regions = data.get("regions")
    if not isinstance(regions, list) or any(not isinstance(v, str) or v not in REGIONS for v in regions):
        raise RuleError("Select valid product regions.")
    item.regions = sorted(set(regions))
    item.benefits = text_field(data, "benefits", 800)
    item.validity_days = number(data, "validity_days", 1, 366, optional=True) if category in ("weekly", "monthly") else None
    item.delivery_estimate = text_field(data, "delivery_estimate", 100)
    item.image_id = media_id(data, "image_id")
    item.enabled, item.featured = flag(data, "enabled"), flag(data, "featured")
    item.position = number(data, "position", 0, 1000000)
    if item.enabled and not (item.sku and item.regions):
        raise RuleError("Enabled products need an authorized supplier SKU and at least one region.")
    if item.enabled and category in ("weekly", "monthly") and not item.validity_days:
        raise RuleError("Enabled memberships need a validity period.")
    db.session.add(item)
    audit(admin_id(), "product_saved", item.id, enabled=item.enabled, price_minor=item.price_minor, stars=item.stars)
    db.session.commit()
    return jsonify(product_json(item, staff=True))


@store.delete("/api/admin/store/products/<identifier>")
@as_api
def archive_product(identifier):
    item = lock(Product, identifier)
    if not item:
        raise RuleError("Product not found.", 404)
    item.archived, item.enabled = True, False
    audit(admin_id(), "product_archived", item.id)
    db.session.commit()
    return jsonify(ok=True)


@store.post("/api/admin/store/banners")
@store.post("/api/admin/store/banners/<identifier>")
@as_api
def save_banner(identifier=None):
    data = body()
    item = lock(Banner, identifier) if identifier else Banner(id=str(uuid4()))
    if not item:
        raise RuleError("Banner not found.", 404)
    item.title = text_field(data, "title", 100, required=True)
    item.image_id = media_id(data, "image_id")
    if not item.image_id:
        raise RuleError("Upload a banner image.")
    item.category = text_field(data, "category", 10) or None
    if item.category and item.category not in CATEGORIES:
        raise RuleError("Select a product category.")
    item.starts_at, item.ends_at = window(data)
    item.position = number(data, "position", 0, 1000000)
    item.enabled = flag(data, "enabled")
    db.session.add(item)
    audit(admin_id(), "banner_saved", item.id)
    db.session.commit()
    return jsonify(banner_json(item))


@store.delete("/api/admin/store/banners/<identifier>")
@as_api
def delete_banner(identifier):
    item = lock(Banner, identifier)
    if not item:
        raise RuleError("Banner not found.", 404)
    db.session.delete(item)
    audit(admin_id(), "banner_removed", identifier)
    db.session.commit()
    return jsonify(ok=True)


@store.get("/api/admin/store/orders")
def admin_orders():
    query = ORDER_SELECT
    for key in ("category", "payment_status", "fulfillment_status"):
        value = request.args.get(key, "")[:30]
        if value == "expired" and key == "payment_status":
            query = query.where(or_(
                (StoreOrder.payment_status == "awaiting_payment") & (StoreOrder.expires_at <= now()),
                (StoreOrder.payment_status == "pending") & (StoreOrder.expires_at <= now() - timedelta(minutes=20)),
            ))
        elif value:
            query = query.where(getattr(StoreOrder, key) == value)
            if key == "payment_status" and value in {"awaiting_payment", "pending"}:
                grace = timedelta(minutes=20) if value == "pending" else timedelta()
                query = query.where(StoreOrder.expires_at > now() - grace)
    term = request.args.get("q", "").strip()[:40]
    if term:
        clauses = [StoreOrder.id.startswith(term, autoescape=True), StoreOrder.uid == term]
        if term.isascii() and term.isdigit() and len(term) < 19:
            clauses.append(StoreOrder.user_id == int(term))
        query = query.where(or_(*clauses))
    offset = request.args.get("offset", 0, type=int)
    rows = db.session.scalars(query.order_by(StoreOrder.created_at.desc()).offset(max(0, offset)).limit(51)).all()
    return jsonify(items=[dict(order_json(row), user_id=str(row.user_id)) for row in rows[:50]], has_more=len(rows) > 50)


@store.get("/api/admin/store/orders/<identifier>")
@as_api
def admin_order_detail(identifier):
    order = db.session.get(StoreOrder, identifier)
    if not order:
        raise RuleError("Order not found.", 404)
    return jsonify(order_json(order, staff=True))


@store.post("/api/admin/store/orders/<identifier>")
@as_api
def update_order(identifier):
    data = body()
    order = lock(StoreOrder, identifier)
    if not order:
        raise RuleError("Order not found.", 404)
    action = text_field(data, "action", 24, required=True)
    reason = text_field(data, "reason", 500, required=True)
    payout_state = "points" if order.kind == "redemption" else "paid"
    if action == "note":
        audit(admin_id(), "order_note", identifier, reason=reason)
    elif action == "refund":
        return refund_order(order, reason)
    elif order.payment_status != payout_state or order.supplier != supplier_name():
        raise RuleError("Order lacks verified payment or supplier authorization.", 409)
    elif action == "processing" and order.fulfillment_status == "pending":
        order.fulfillment_status = "processing"
    elif action in ("delivered", "failed") and order.fulfillment_status == "processing":
        order.supplier_reference = text_field(data, "supplier_reference", 128, required=True)
        conflict = db.session.scalar(select(StoreOrder.id).filter_by(
            supplier=order.supplier, supplier_reference=order.supplier_reference
        ).where(StoreOrder.id != identifier).execution_options(autoflush=False))
        if conflict:
            raise RuleError("This supplier receipt is already linked to an order.", 409)
        order.supplier_evidence_id = media_id(data, "evidence_id", public=False, owner_id=admin_id())
        if not order.supplier_evidence_id:
            raise RuleError("Attach the supplier’s confirmation or failure receipt.")
        if action == "delivered":
            order.delivered_at = now()
            if order.category in ("weekly", "monthly"):
                order.activated_at = timestamp(data, "activated_at")
                order.membership_expires_at = timestamp(data, "membership_expires_at")
                if (
                    not order.activated_at or not order.membership_expires_at
                    or order.activated_at > now() or order.membership_expires_at <= order.activated_at
                ):
                    raise RuleError("Enter the verified membership activation and expiry time.")
            order.fulfillment_status = "delivered"
            order.fulfillment_note = reason
            db.session.flush()
            if order.kind == "purchase" and reward_setting("referral_requires_delivery"):
                reward_referral(order.user_id)
        else:
            order.fulfillment_status = "failed"
            order.fulfillment_note = reason
    elif action == "retry" and order.fulfillment_status == "failed":
        order.fulfillment_status = "pending"
    else:
        raise RuleError("This action is unavailable for the order’s current status.", 409)
    if action != "note":
        audit(admin_id(), f"order_{action}", identifier, reason=reason, reference=order.supplier_reference)
    db.session.commit()
    return jsonify(order_json(order, staff=True))


def refund_order(order, reason):
    if order.fulfillment_status not in ("failed", "pending") or order.payment_status not in ("points", "paid"):
        raise RuleError("Only undelivered, settled orders can be refunded.", 409)
    if order.kind == "redemption":
        if order.fulfillment_status != "failed" or not reward_setting("refund_points"):
            raise RuleError("Point returns require confirmed supplier failure and an enabled refund policy.", 409)
        lock(User, order.user_id)
        change_points(order.user_id, order.point_cost, "point_refund", f"point-refund:{order.id}", reason)
        order.payment_status = "refunded"
        order.fulfillment_status = "cancelled"
        audit(admin_id(), "order_point_refund", order.id, reason=reason)
        db.session.commit()
        return jsonify(order_json(order, staff=True))
    payment = db.session.get(Payment, order.id)
    identifier, user_id, charge = order.id, order.user_id, payment.charge_id
    if not charge:
        raise RuleError("No verified Telegram Stars charge.", 409)
    if not current_app.config["TELEGRAM_ENABLED"]:
        raise RuleError("Telegram refunds are paused.", 503)
    order.payment_status = "refund_pending"
    audit(admin_id(), "order_refund_requested", identifier, reason=reason)
    payment_event(identifier, f"refund-request:{charge}", "refund_requested")
    db.session.commit()
    try:
        confirmed = bot().refund_star_payment(user_id, charge)
    except Exception as err:
        current_app.logger.warning("Telegram refund confirmation unavailable (%s)", type(err).__name__)
        confirmed = False
    if confirmed is True:
        order = lock(StoreOrder, identifier)
        payment = db.session.get(Payment, identifier)
        if payment.refunded_at is None:
            payment.refunded_at = now()
            order.payment_status, order.fulfillment_status = "refunded", "cancelled"
            payment_event(identifier, f"refund:{charge}", "refund_confirmed")
        db.session.commit()
    return jsonify(order_json(db.session.get(StoreOrder, identifier), staff=True))


@store.get("/api/admin/store/settings")
def settings():
    return jsonify({key: reward_setting(key) for key in DEFAULT_SETTINGS})


@store.post("/api/admin/store/settings")
@as_api
def update_settings():
    data = body()
    ranges = {
        "points_per_diamond": (1, 10000), "daily_ads": (0, 20), "referral_points": (0, 10000),
        "daily_diamonds": (1, 10000), "account_diamonds": (1, 100000),
    }
    new = {key: number(data, key, *ranges[key]) if key in ranges else flag(data, key) for key in DEFAULT_SETTINGS}
    for key, value in new.items():
        save_setting(f"store_{key}", value)
    audit(admin_id(), "reward_settings", "rewards", **new)
    db.session.commit()
    return jsonify(new)


@store.get("/api/admin/store/users/<int:identifier>")
@as_api
def user_detail(identifier):
    user = db.session.get(User, identifier)
    if not user:
        raise RuleError("User not found.", 404)
    wallet = db.session.get(PointWallet, identifier)
    ledger = db.session.scalars(select(PointEntry).filter_by(user_id=identifier)
                               .order_by(PointEntry.created_at.desc()).limit(30))
    orders = db.session.scalars(ORDER_SELECT.filter_by(user_id=identifier)
                                .order_by(StoreOrder.created_at.desc()).limit(20))
    referrals = db.session.scalars(select(Referral).filter_by(referrer_user_id=identifier)
                                   .order_by(Referral.id.desc()).limit(50))
    referral_items = []
    for item in referrals:
        entry = db.session.get(PointEntry, f"referral:{item.referred_user_id}")
        referral_items.append({"user_id": str(item.referred_user_id), "at": date_string(item.created_at),
                               "reward": entry.amount if entry else 0})
    return jsonify(
        user_id=str(identifier), name=user.first_name, username=user.username, banned=user.is_banned,
        balance=wallet.balance if wallet else 0, orders=[order_json(item) for item in orders],
        referrals=referral_items, ledger=[{"at": date_string(item.created_at), "amount": item.amount,
                                           "reason": item.reason, "source": item.source} for item in ledger],
    )


@store.post("/api/admin/store/users/<int:identifier>/points")
@as_api
def adjust_user(identifier):
    data = body()
    user = lock(User, identifier)
    if not user:
        raise RuleError("User not found.", 404)
    reason = text_field(data, "reason", 500, required=True)
    amount = number(data, "amount", -100000, 100000)
    key = f"manual:{admin_id()}:{identifier}:{request_id(data)}"
    if not amount:
        raise RuleError("The point adjustment must be nonzero.")
    if change_points(identifier, amount, "admin", key, reason):
        audit(admin_id(), "points_adjusted", identifier, amount=amount, reason=reason)
    db.session.commit()
    return jsonify(ok=True)


@store.post("/api/admin/store/referrals/<int:identifier>/approve")
@as_api
def approve_referral(identifier):
    if reward_setting("referral_requires_delivery"):
        raise RuleError("Referral rewards are issued after the first verified delivery.", 409)
    reason = text_field(body(), "reason", 500, required=True)
    referred = db.session.get(User, identifier)
    if not referred or referred.is_banned or not reward_referral(identifier):
        raise RuleError("This referral is ineligible or already rewarded.", 409)
    audit(admin_id(), "referral_approved", identifier, reason=reason)
    db.session.commit()
    return jsonify(ok=True)


@store.get("/api/admin/store/tasks")
def admin_tasks():
    tasks = db.session.scalars(select(Task).filter_by(archived=False))
    claims = db.session.execute(select(TaskClaim, Task.title).join(Task).where(TaskClaim.status == "pending")
                                .order_by(TaskClaim.created_at).limit(50))
    summary = db.session.execute(select(TaskClaim.task_id, TaskClaim.status, func.count(TaskClaim.id))
                                 .group_by(TaskClaim.task_id, TaskClaim.status))
    task_counts = {}
    for task_id, status, count in summary:
        task_counts.setdefault(task_id, {})[status] = count
    return jsonify(
        tasks=[dict(task_json(item, staff=True), claims=task_counts.get(item.id, {})) for item in tasks],
        claims=[{"id": row.id, "task": title, "user_id": str(row.user_id), "evidence_id": row.evidence_id,
                 "points": row.points, "at": date_string(row.created_at)} for row, title in claims],
    )


@store.post("/api/admin/store/tasks")
@store.post("/api/admin/store/tasks/<identifier>")
@as_api
def save_task(identifier=None):
    data = body()
    item = lock(Task, identifier) if identifier else Task(id=uuid4().hex)
    if not item or item.archived:
        raise RuleError("Task not found.", 404)
    item.kind = text_field(data, "kind", 12, required=True)
    if item.kind not in ("manual", "channel"):
        raise RuleError("Choose Telegram membership or manual screenshot review.")
    item.title = text_field(data, "title", 100, required=True)
    item.description = text_field(data, "description", 600, required=True)
    item.channel = text_field(data, "channel", 35) or None
    item.link = text_field(data, "link", 255) or None
    if item.kind == "channel":
        if not re.fullmatch(r"@[A-Za-z][A-Za-z0-9_]{4,31}", item.channel or ""):
            raise RuleError("Enter a public Telegram channel username.")
        item.link = f"https://t.me/{item.channel[1:]}"
    else:
        item.channel = None
        if item.link:
            try:
                parsed = urlsplit(item.link)
                if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
                    raise ValueError
            except ValueError:
                raise RuleError("Enter a valid HTTPS link.") from None
    item.points = number(data, "points", 1, 10000)
    item.max_claims = number(data, "max_claims", 1, 1000000, optional=True)
    item.image_id = media_id(data, "image_id")
    item.verified_buyer_only = flag(data, "verified_buyer_only")
    item.enabled = flag(data, "enabled")
    item.starts_at, item.ends_at = window(data)
    db.session.add(item)
    audit(admin_id(), "task_saved", item.id, enabled=item.enabled, points=item.points)
    db.session.commit()
    return jsonify(task_json(item, staff=True))


@store.delete("/api/admin/store/tasks/<identifier>")
@as_api
def archive_task(identifier):
    item = lock(Task, identifier)
    if not item:
        raise RuleError("Task not found.", 404)
    item.archived, item.enabled = True, False
    audit(admin_id(), "task_archived", identifier)
    db.session.commit()
    return jsonify(ok=True)


@store.post("/api/admin/store/task-claims/<identifier>")
@as_api
def review_task_claim(identifier):
    data = body()
    reason = text_field(data, "reason", 500, required=True)
    decision = text_field(data, "decision", 12, required=True)
    claim = lock(TaskClaim, identifier)
    if not claim or claim.status != "pending" or decision not in ("approved", "rejected"):
        raise RuleError("This claim cannot be reviewed.", 409)
    if decision == "approved":
        user = lock(User, claim.user_id)
        if user.is_banned:
            raise RuleError("This player is banned.", 409)
        task = db.session.get(Task, claim.task_id)
        change_points(user.id, claim.points, "task", f"task:{claim.id}", task.title)
    claim.status, claim.reason = decision, reason
    audit(admin_id(), f"task_{decision}", identifier, reason=reason)
    db.session.commit()
    return jsonify(status=decision)


@store.get("/api/admin/store/analytics")
def store_analytics():
    today = now().replace(hour=0, minute=0, second=0, microsecond=0)
    span = 7 if request.args.get("period") == "7" else 30
    since = today - timedelta(days=span - 1)
    grouped = db.session.execute(select(StoreOrder.payment_status, StoreOrder.fulfillment_status,
                                        func.count(StoreOrder.id)).group_by(
        StoreOrder.payment_status, StoreOrder.fulfillment_status
    )).all()
    points = db.session.execute(select(PointEntry.source, func.sum(PointEntry.amount))
                                .group_by(PointEntry.source)).all()
    paid = db.session.execute(select(Payment.paid_at, StoreOrder.category, StoreOrder.stars, StoreOrder.quantity)
                              .join(StoreOrder).where(Payment.paid_at >= since, Payment.refunded_at.is_(None)))
    dates = {(since + timedelta(days=i)).date().isoformat(): [0, 0] for i in range(span)}
    sold = {}
    for paid_at, category, stars, count in paid:
        target = dates[utc(paid_at).date().isoformat()]
        target[0] += 1
        target[1] += stars
        sold[category] = sold.get(category, 0) + count
    audits = db.session.scalars(select(AuditLog).order_by(AuditLog.id.desc()).limit(30))
    return jsonify(
        users=db.session.scalar(select(func.count(User.id))),
        active_users=db.session.scalar(select(func.count(PlayerActivity.user_id)).where(PlayerActivity.seen_at >= since)),
        referrals=db.session.scalar(select(func.count(Referral.id))),
        qualified_referrals=db.session.scalar(select(func.count(PointEntry.key)).filter_by(source="referral")),
        states=[{"payment": p, "fulfillment": f, "count": c} for p, f, c in grouped],
        points=dict(points), sales=sold,
        daily=[{"date": d, "orders": values[0], "stars": values[1]} for d, values in dates.items()],
        audit=[{"actor": row.actor, "action": row.action, "target": row.target, "details": row.details,
                "at": date_string(row.created_at)} for row in audits],
    )
