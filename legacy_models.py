from datetime import datetime, timezone

from dbtools import db


class User(db.Model):
    id = db.Column(db.BigInteger, primary_key=True)
    username = db.Column(db.String(128))
    first_name = db.Column(db.String(128))
    is_banned = db.Column(db.Boolean, default=False, nullable=False)
    daily_limit = db.Column(db.Integer, nullable=True)
    created_at = db.Column(db.DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))


class Usage(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.BigInteger, db.ForeignKey("user.id"), nullable=False)
    usage_date = db.Column(db.Date, nullable=False)
    count = db.Column(db.Integer, nullable=False, default=0)
    __table_args__ = (db.UniqueConstraint("user_id", "usage_date", name="uq_usage_user_date"),)


class LikeRequest(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.BigInteger, db.ForeignKey("user.id"), nullable=False)
    username = db.Column(db.String(128))
    region = db.Column(db.String(24), nullable=False)
    game_uid = db.Column(db.String(32), nullable=False)
    status = db.Column(db.String(24), nullable=False, default="MOCK")
    response_text = db.Column(db.Text)
    created_at = db.Column(db.DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))


class SystemSetting(db.Model):
    key = db.Column(db.String(64), primary_key=True)
    value = db.Column(db.String(512), nullable=False, default="")


class Referral(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    referred_user_id = db.Column(db.BigInteger, db.ForeignKey("user.id"), unique=True, nullable=False)
    referrer_user_id = db.Column(db.BigInteger, db.ForeignKey("user.id"), nullable=False, index=True)
    created_at = db.Column(db.DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))


class RewardWallet(db.Model):
    user_id = db.Column(db.BigInteger, db.ForeignKey("user.id"), primary_key=True)
    coins = db.Column(db.Integer, nullable=False, default=0)
    xp = db.Column(db.Integer, nullable=False, default=0)
    current_streak = db.Column(db.Integer, nullable=False, default=0)
    last_checkin = db.Column(db.Date)


class RewardClaim(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.BigInteger, db.ForeignKey("user.id"), nullable=False, index=True)
    reward_key = db.Column(db.String(48), nullable=False)
    reward_date = db.Column(db.Date, nullable=False)
    coins = db.Column(db.Integer, nullable=False, default=0)
    xp = db.Column(db.Integer, nullable=False, default=0)
    created_at = db.Column(db.DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
    __table_args__ = (db.UniqueConstraint("user_id", "reward_key", "reward_date", name="uq_reward_user_key_date"),)


class BroadcastJob(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    admin_id = db.Column(db.BigInteger, nullable=False)
    message = db.Column(db.Text, nullable=False)
    status = db.Column(db.String(20), nullable=False, default="queued")
    total = db.Column(db.Integer, nullable=False, default=0)
    sent = db.Column(db.Integer, nullable=False, default=0)
    failed = db.Column(db.Integer, nullable=False, default=0)
    created_at = db.Column(db.DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
    finished_at = db.Column(db.DateTime(timezone=True))
