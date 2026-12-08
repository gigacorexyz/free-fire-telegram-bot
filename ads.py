
import hmac
import os
import re
from datetime import timedelta
from secrets import token_urlsafe
from urllib.parse import urlsplit

from flask import g, jsonify, request
from sqlalchemy import func, select

from commerce import change_points, reward_setting, store
from dbtools import RuleError, as_api, db, lock, now, utc
from legacy_models import User

PLACEMENT = "daily_points"


class AdView(db.Model):
    id = db.Column(db.String(32), primary_key=True)
    user_id = db.Column(db.BigInteger, db.ForeignKey("user.id"), nullable=False, index=True)
    expires_at = db.Column(db.DateTime(timezone=True), nullable=False)
    verified_at = db.Column(db.DateTime(timezone=True))


def config():
    zone = os.getenv("MONETAG_ZONE_ID", "")
    secret = os.getenv("MONETAG_POSTBACK_SECRET", "")
    if (
        os.getenv("MONETAG_APPROVED_FOR_DIAMOND_REWARDS") != "1"
        or not re.fullmatch(r"[0-9]{4,18}", zone)
        or not re.fullmatch(r"[A-Za-z0-9_-]{32,128}", secret)
    ):
        return None
    sdk = os.getenv("MONETAG_SDK_URL", "")
    try:
        url = urlsplit(sdk)
        if url.scheme != "https" or not url.hostname or url.username or url.password or url.query or url.fragment:
            return None
    except ValueError:
        return None
    return zone, secret, sdk


def rewarded_status(user_id, limit):
    today = now().replace(hour=0, minute=0, second=0, microsecond=0)
    count = db.session.scalar(select(func.count(AdView.id)).filter_by(user_id=user_id)
                              .where(AdView.verified_at >= today))
    return {"available": bool(config()), "verified_today": count, "remaining_today": max(0, limit - count)}


@store.post("/api/store/ads/session")
@as_api
def ad_session():
    settings = config()
    if not settings:
        raise RuleError("Rewarded ads are unavailable.", 503)
    user = lock(User, g.store_user.id)
    current = now()
    if not rewarded_status(user.id, reward_setting("daily_ads"))["remaining_today"]:
        raise RuleError("Daily ad limit reached. Views reset at 00:00 UTC.", 429)
    active = db.session.scalar(select(AdView.id).filter_by(user_id=user.id, verified_at=None)
                               .where(AdView.expires_at > current).limit(1))
    if active:
        raise RuleError("An ad is awaiting network confirmation. Check back shortly.", 409)
    view = AdView(id=token_urlsafe(24), user_id=user.id, expires_at=current + timedelta(minutes=5))
    db.session.add(view)
    db.session.commit()
    return jsonify(ymid=view.id, zone=settings[0], placement=PLACEMENT, sdk_url=settings[2]), 201


def postback():
    settings = config()
    fields = ("secret", "ymid", "zone_id", "event_type", "reward_event_type", "telegram_id", "request_var")
    if not settings or any(len(request.args.getlist(name)) != 1 for name in fields):
        return "", 403
    args = request.args
    zone, secret, _ = settings
    if not hmac.compare_digest(args["secret"].encode(), secret.encode()) or args["zone_id"] != zone:
        return "", 403
    if (args["event_type"], args["reward_event_type"], args["request_var"]) != ("impression", "valued", PLACEMENT):
        return "", 204
    if not re.fullmatch(r"[A-Za-z0-9_-]{32}", args["ymid"]):
        return "", 204
    item = db.session.get(AdView, args["ymid"])
    if item is None or args["telegram_id"] != str(item.user_id):
        return "", 204
    user_id = item.user_id
    db.session.rollback()
    user = lock(User, user_id)
    item = db.session.get(AdView, args["ymid"])
    if (
        not user.is_banned and item.verified_at is None and utc(item.expires_at) >= now()
        and rewarded_status(user.id, reward_setting("daily_ads"))["remaining_today"]
    ):
        item.verified_at = now()
        change_points(user.id, 1, "ad", f"ad:{item.id}", "Verified Monetag impression")
    db.session.commit()
    return "", 204
