
import os
import re
from dataclasses import asdict, dataclass
from datetime import timedelta
from urllib.parse import urlsplit

import requests
from sqlalchemy import case, func, select, update

from dbtools import RuleError, db, insert, lock, now, utc
from legacy_models import LikeRequest, SystemSetting, Usage, User

REGIONS = {
    "BD": "Bangladesh", "IND": "India", "BR": "Brazil", "ID": "Indonesia",
    "US": "United States", "SG": "Singapore", "TH": "Thailand", "ME": "Middle East",
    "PK": "Pakistan", "EU": "Europe",
}
FINAL_STATES = {"successful", "invalid_uid", "provider_limit", "failed", "unverified"}
MESSAGES = {
    "processing": "Waiting for the likes provider.",
    "successful": "The provider confirmed the request.",
    "invalid_uid": "The provider did not recognize this UID.",
    "provider_limit": "The provider’s request limit was reached.",
    "failed": "The provider declined the request.",
    "unverified": "Delivery could not be verified. Check the player profile before requesting again.",
    "MOCK": "Archived demo activity. No game delivery took place.",
}


class LikeReceipt(db.Model):
    request_id = db.Column(db.Integer, db.ForeignKey("like_request.id"), primary_key=True)
    request_key = db.Column(db.String(100), unique=True, nullable=False)
    user_id = db.Column(db.BigInteger, db.ForeignKey("user.id"), nullable=False, index=True)
    data = db.Column(db.JSON)


class PlayerActivity(db.Model):
    user_id = db.Column(db.BigInteger, db.ForeignKey("user.id"), primary_key=True)
    seen_at = db.Column(db.DateTime(timezone=True), nullable=False, index=True)


@dataclass(frozen=True)
class LikeResult:
    status: str
    player_name: str | None = None
    likes_before: int | None = None
    likes_after: int | None = None
    likes_added: int | None = None


class AuthorizedLikesAPI:
    """Adapter for a provider with the signed-off legacy JSON response contract."""

    def __init__(self):
        self.name = os.environ.get("LIKES_API_PROVIDER", "").strip()
        self.url = os.environ.get("LIKES_API_URL", "").strip()
        self.token = os.environ.get("LIKES_API_TOKEN", "").strip()
        self.auth_header = os.environ.get("LIKES_API_AUTH_HEADER", "Authorization").strip()
        self.auth_prefix = os.environ.get("LIKES_API_AUTH_PREFIX", "Bearer").strip()
        self.regions = {
            value.strip().upper() for value in os.environ.get("LIKES_API_REGIONS", "").split(",")
        }.intersection(REGIONS)

    @property
    def configured(self):
        try:
            url = urlsplit(self.url)
            return bool(
                self.name and self.token and self.regions and re.fullmatch(r"[A-Za-z0-9-]+", self.auth_header)
                and url.scheme == "https" and url.hostname and not url.username and not url.password
                and not url.query and not url.fragment
            )
        except ValueError:
            return False

    def submit(self, region, uid):
        headers = {self.auth_header: f"{self.auth_prefix} {self.token}".strip(), "Accept": "application/json"}
        try:
            response = requests.get(
                self.url, params={"uid": uid, "server_name": region.lower()}, headers=headers,
                timeout=(3, 12), allow_redirects=False,
            )
        except requests.RequestException:
            return LikeResult("unverified")
        if response.status_code == 429:
            return LikeResult("provider_limit")
        if response.status_code == 422:
            return LikeResult("invalid_uid")
        if response.status_code != 200:
            return LikeResult("unverified" if response.status_code >= 500 else "failed")
        try:
            data = response.json()
        except ValueError:
            return LikeResult("unverified")
        if not isinstance(data, dict):
            return LikeResult("unverified")
        if type(data.get("status")) is not int or data["status"] != 1:
            return LikeResult("failed")
        if str(data.get("UID", uid)) != uid or str(data.get("Region", region)).upper() != region:
            return LikeResult("unverified")
        values = []
        for key in ("LikesbeforeCommand", "LikesafterCommand", "LikesGivenByAPI"):
            value = data.get(key)
            values.append(value if type(value) is int and 0 <= value < 10**12 else None)
        before, after, added = values
        if added == 0 or (before is not None and after is not None and after <= before):
            return LikeResult("failed")
        name = data.get("PlayerNickname")
        return LikeResult("successful", name[:100] if isinstance(name, str) else None, before, after, added)


def valid_player(region, uid, regions=REGIONS):
    if not isinstance(region, str) or region.strip().upper() not in regions:
        raise RuleError("Choose a supported Free Fire region.")
    if not isinstance(uid, str) or not re.fullmatch(r"[0-9]{5,20}", uid.strip()):
        raise RuleError("Free Fire UID must be 5–20 digits.", code="invalid_uid")
    return region.strip().upper(), uid.strip()


def global_limit(default):
    setting = db.session.get(SystemSetting, "free_likes_daily_limit")
    return int(setting.value) if setting else default


def used_today(user_id):
    return db.session.scalar(select(Usage.count).filter_by(user_id=user_id, usage_date=now().date())) or 0


def receipt_payload(row, receipt=None):
    status = row.status
    if status == "processing" and row.created_at and utc(row.created_at) < now() - timedelta(minutes=2):
        status = "unverified"
    return {
        "id": row.id, "status": status, "region": row.region, "uid": row.game_uid,
        "created_at": utc(row.created_at).isoformat() if row.created_at else None,
        "message": MESSAGES.get(status, "Archived request."),
        **({key: value for key, value in (receipt.data or {}).items() if key != "status"} if receipt else {}),
    }


def request_like(user_id, region, uid, key, default_limit, provider, on_processing=None):
    region, uid = valid_player(region, uid)
    user = lock(User, user_id)
    if not user or user.is_banned:
        raise RuleError("Your account is disabled.", 403)
    limit = user.daily_limit if user.daily_limit is not None else global_limit(default_limit)
    prior = db.session.scalar(select(LikeReceipt).filter_by(request_key=key, user_id=user_id))
    if prior:
        row = db.session.get(LikeRequest, prior.request_id)
        if (region, uid) != (row.region, row.game_uid):
            raise RuleError("This request was already used for another player.", 409)
        payload = receipt_payload(row, prior)
        payload["remaining_today"] = max(0, limit - used_today(user_id))
        db.session.rollback()
        return payload
    if not provider.configured or region not in provider.regions:
        raise RuleError("Free likes are unavailable for this region.", 503, code="provider_unavailable")
    if limit <= 0:
        raise RuleError("Daily limit reached. Requests reset at 00:00 UTC.", 429, code="daily_limit")
    reservation_day = now().date()
    stmt = insert(Usage).values(user_id=user_id, usage_date=reservation_day, count=1)
    stmt = stmt.on_conflict_do_update(
        index_elements=["user_id", "usage_date"], set_={"count": Usage.count + 1},
        where=Usage.count < limit,
    ).returning(Usage.count)
    count = db.session.execute(stmt).scalar_one_or_none()
    if count is None:
        raise RuleError("Daily limit reached. Requests reset at 00:00 UTC.", 429, code="daily_limit")
    attempt = LikeRequest(
        user_id=user_id, username=user.username, region=region, game_uid=uid, status="processing"
    )
    db.session.add(attempt)
    db.session.flush()
    row_id = attempt.id
    db.session.add(LikeReceipt(request_id=row_id, user_id=user_id, request_key=key))
    db.session.commit()
    if on_processing:
        on_processing()
    result = provider.submit(region, uid)
    if result.status not in FINAL_STATES:
        result = LikeResult("unverified")
    attempt = db.session.get(LikeRequest, row_id)
    receipt = db.session.get(LikeReceipt, row_id)
    attempt.status = result.status
    attempt.response_text = MESSAGES[result.status]
    receipt.data = asdict(result)
    if result.status in {"invalid_uid", "provider_limit", "failed"}:
        db.session.execute(update(Usage).where(
            Usage.user_id == user_id, Usage.usage_date == reservation_day, Usage.count > 0
        ).values(count=Usage.count - 1))
    db.session.commit()
    payload = receipt_payload(attempt, receipt)
    payload["remaining_today"] = max(0, limit - used_today(user_id))
    return payload


def like_history(user_id, limit=30):
    rows = db.session.execute(
        select(LikeRequest, LikeReceipt).outerjoin(LikeReceipt).filter(LikeRequest.user_id == user_id)
        .order_by(LikeRequest.id.desc()).limit(limit)
    )
    return [receipt_payload(row, receipt) for row, receipt in rows]


def like_stats(default_limit, provider):
    midnight = now().replace(hour=0, minute=0, second=0, microsecond=0)
    grouped = db.session.execute(
        select(LikeRequest.region, LikeRequest.status, func.count(LikeRequest.id))
        .where(LikeRequest.created_at >= midnight, LikeRequest.status != "MOCK")
        .group_by(LikeRequest.region, LikeRequest.status)
    )
    stats = {
        "total_users": db.session.scalar(select(func.count(User.id))),
        "active_users": db.session.scalar(select(func.count(PlayerActivity.user_id)).where(
            PlayerActivity.seen_at >= midnight
        )),
        "requests": 0, "successful": 0, "failed": 0, "processing": 0, "regions": {},
        "provider_configured": provider.configured, "daily_limit": global_limit(default_limit),
    }
    limits = func.coalesce(User.daily_limit, stats["daily_limit"]) - func.coalesce(Usage.count, 0)
    stats["remaining"] = db.session.scalar(
        select(func.coalesce(func.sum(case((limits > 0, limits), else_=0)), 0)).select_from(User)
        .outerjoin(Usage, (Usage.user_id == User.id) & (Usage.usage_date == midnight.date()))
        .where(User.is_banned.is_(False))
    )
    for region, status, count in grouped:
        stats["requests"] += count
        stats[status if status in {"successful", "processing"} else "failed"] += count
        stats["regions"][region] = stats["regions"].get(region, 0) + count
    return stats
