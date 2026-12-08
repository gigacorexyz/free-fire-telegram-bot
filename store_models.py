
from dbtools import db, now

CATEGORIES = {
    "likes": "Likes", "diamonds": "Diamonds", "weekly": "Weekly membership",
    "monthly": "Monthly membership",
}


class StoreRevision(db.Model):
    version = db.Column(db.Integer, primary_key=True)


class Media(db.Model):
    id = db.Column(db.String(64), primary_key=True)
    image = db.Column(db.LargeBinary, nullable=False)
    public = db.Column(db.Boolean, nullable=False)
    owner_id = db.Column(db.BigInteger, db.ForeignKey("user.id"), nullable=False)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=now)


class Product(db.Model):
    id = db.Column(db.String(36), primary_key=True)
    category = db.Column(db.String(10), nullable=False, index=True)
    name = db.Column(db.String(100), nullable=False)
    quantity = db.Column(db.Integer, nullable=False)
    price_minor = db.Column(db.Integer, nullable=False)
    discount_minor = db.Column(db.Integer)
    cost_minor = db.Column(db.Integer)
    stars = db.Column(db.Integer)
    sku = db.Column(db.String(100))
    regions = db.Column(db.JSON, nullable=False, default=list)
    benefits = db.Column(db.String(800), nullable=False, default="")
    validity_days = db.Column(db.Integer)
    delivery_estimate = db.Column(db.String(100), nullable=False, default="")
    image_id = db.Column(db.String(64), db.ForeignKey("media.id"))
    enabled = db.Column(db.Boolean, nullable=False, default=False)
    featured = db.Column(db.Boolean, nullable=False, default=False)
    archived = db.Column(db.Boolean, nullable=False, default=False)
    position = db.Column(db.Integer, nullable=False, default=0)
    __table_args__ = (
        db.CheckConstraint("quantity > 0 AND price_minor > 0", name="product_amounts_positive"),
    )


class Banner(db.Model):
    id = db.Column(db.String(36), primary_key=True)
    title = db.Column(db.String(100), nullable=False)
    image_id = db.Column(db.String(64), db.ForeignKey("media.id"), nullable=False)
    category = db.Column(db.String(10))
    starts_at = db.Column(db.DateTime(timezone=True))
    ends_at = db.Column(db.DateTime(timezone=True))
    enabled = db.Column(db.Boolean, nullable=False)
    position = db.Column(db.Integer, nullable=False)


class StoreOrder(db.Model):
    id = db.Column(db.String(32), primary_key=True)
    user_id = db.Column(db.BigInteger, db.ForeignKey("user.id"), nullable=False, index=True)
    request_key = db.Column(db.String(36), nullable=False)
    product_id = db.Column(db.String(36), db.ForeignKey("product.id"), nullable=False, index=True)
    kind = db.Column(db.String(12), nullable=False)
    product_name = db.Column(db.String(100), nullable=False)
    category = db.Column(db.String(10), nullable=False)
    quantity = db.Column(db.Integer, nullable=False)
    validity_days = db.Column(db.Integer)
    amount_minor = db.Column(db.Integer, nullable=False)
    stars = db.Column(db.Integer)
    point_cost = db.Column(db.Integer)
    uid = db.Column(db.String(20), nullable=False, index=True)
    region = db.Column(db.String(8), nullable=False)
    sku = db.Column(db.String(100), nullable=False)
    supplier = db.Column(db.String(100), nullable=False)
    supplier_reference = db.Column(db.String(128))
    supplier_evidence_id = db.Column(db.String(64), db.ForeignKey("media.id"))
    payment_status = db.Column(db.String(24), nullable=False, index=True)
    fulfillment_status = db.Column(db.String(24), nullable=False, index=True)
    fulfillment_note = db.Column(db.String(500))
    expires_at = db.Column(db.DateTime(timezone=True))
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=now, index=True)
    delivered_at = db.Column(db.DateTime(timezone=True))
    activated_at = db.Column(db.DateTime(timezone=True))
    membership_expires_at = db.Column(db.DateTime(timezone=True))
    __table_args__ = (
        db.UniqueConstraint("user_id", "request_key", name="uq_store_order_key"),
        db.UniqueConstraint("supplier", "supplier_reference", name="uq_store_delivery_receipt"),
        db.CheckConstraint("quantity > 0 AND amount_minor >= 0", name="order_amounts_valid"),
    )


class Payment(db.Model):
    order_id = db.Column(db.String(32), db.ForeignKey("store_order.id"), primary_key=True)
    pre_checkout_id = db.Column(db.String(255), unique=True)
    charge_id = db.Column(db.String(255), unique=True)
    paid_at = db.Column(db.DateTime(timezone=True))
    refunded_at = db.Column(db.DateTime(timezone=True))


class PaymentEvent(db.Model):
    key = db.Column(db.String(275), primary_key=True)
    order_id = db.Column(db.String(32), db.ForeignKey("store_order.id"), nullable=False, index=True)
    event = db.Column(db.String(40), nullable=False)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=now)


class PointWallet(db.Model):
    user_id = db.Column(db.BigInteger, db.ForeignKey("user.id"), primary_key=True)
    balance = db.Column(db.BigInteger, nullable=False, default=0)
    __table_args__ = (db.CheckConstraint("balance >= 0", name="points_not_negative"),)


class PointEntry(db.Model):
    key = db.Column(db.String(120), primary_key=True)
    user_id = db.Column(db.BigInteger, db.ForeignKey("user.id"), nullable=False, index=True)
    amount = db.Column(db.Integer, nullable=False)
    source = db.Column(db.String(25), nullable=False, index=True)
    reason = db.Column(db.String(500), nullable=False)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=now, index=True)


class Task(db.Model):
    id = db.Column(db.String(32), primary_key=True)
    title = db.Column(db.String(100), nullable=False)
    description = db.Column(db.String(600), nullable=False)
    image_id = db.Column(db.String(64), db.ForeignKey("media.id"))
    link = db.Column(db.String(255))
    channel = db.Column(db.String(35))
    kind = db.Column(db.String(12), nullable=False)
    points = db.Column(db.Integer, nullable=False)
    max_claims = db.Column(db.Integer)
    verified_buyer_only = db.Column(db.Boolean, nullable=False, default=False)
    starts_at = db.Column(db.DateTime(timezone=True))
    ends_at = db.Column(db.DateTime(timezone=True))
    enabled = db.Column(db.Boolean, nullable=False)
    archived = db.Column(db.Boolean, nullable=False, default=False)


class TaskClaim(db.Model):
    id = db.Column(db.String(32), primary_key=True)
    task_id = db.Column(db.String(32), db.ForeignKey("task.id"), nullable=False, index=True)
    user_id = db.Column(db.BigInteger, db.ForeignKey("user.id"), nullable=False, index=True)
    status = db.Column(db.String(12), nullable=False)
    points = db.Column(db.Integer, nullable=False)
    evidence_id = db.Column(db.String(64), db.ForeignKey("media.id"))
    reason = db.Column(db.String(500))
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=now)
    __table_args__ = (db.UniqueConstraint("task_id", "user_id", name="uq_store_task_claim"),)


class AuditLog(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    actor = db.Column(db.String(50), nullable=False)
    action = db.Column(db.String(40), nullable=False)
    target = db.Column(db.String(100), nullable=False, index=True)
    details = db.Column(db.JSON, nullable=False, default=dict)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=now, index=True)


def install_catalog():
    from dbtools import insert

    revision = insert(StoreRevision).values(version=1).on_conflict_do_nothing().returning(StoreRevision.version)
    if db.session.execute(revision).scalar_one_or_none() is None:
        db.session.rollback()
        return
    for count, taka in ((100, 20), (500, 50), (1000, 90)):
        db.session.add(Product(
            id=f"likes-{count}", category="likes", name=f"{count:,} Likes", quantity=count,
            price_minor=100 * taka, enabled=False, featured=True, position=count, regions=["BD"],
        ))
    db.session.commit()
