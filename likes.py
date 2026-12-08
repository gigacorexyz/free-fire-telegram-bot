
import hashlib
import json
import logging
import os
import re
from dataclasses import asdict, dataclass
from datetime import timedelta
from typing import Protocol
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
FINAL_STATES = {"successful", "invalid_uid", "provider_limit", "failed", "unverified", "development_mock"}
log = logging.getLogger(__name__)
MESSAGES = {
    "processing": "Waiting for the likes provider.",
    "successful": "The provider confirmed the request.",
    "invalid_uid": "The provider did not recognize this UID.",
    "provider_limit": "The provider’s request limit was reached.",
    "failed": "The provider declined the request.",
    "development_mock": "Development test only. No likes were sent to Free Fire.",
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


class LikesProviderHealth(db.Model):
    provider_key = db.Column(db.String(64), primary_key=True)
    checked_at = db.Column(db.DateTime(timezone=True), nullable=False)
    state = db.Column(db.String(24), nullable=False)
    source = db.Column(db.String(12), nullable=False)


@dataclass(frozen=True)
class LikeResult:
    status: str
    player_name: str | None = None
    likes_before: int | None = None
    likes_after: int | None = None
    likes_added: int | None = None
    provider_state: str = "responding"


class LikesProvider(Protocol):
    mode: str
    regions: set[str]
    configured: bool
    health_check_supported: bool
    health_key: str

    def submit(self, region: str, uid: str) -> LikeResult: ...

    def check_health(self) -> str: ...


def https_endpoint(value):
    try:
        url = urlsplit(value)
        if (
            url.scheme == "https" and url.hostname and not url.username and not url.password
            and not url.query and not url.fragment and not re.search(r"[\s\\]", value)
        ):
            return (url.hostname, url.port or 443, url.path or "/")
    except ValueError:
        pass
    return None


def safe_count(value):
    if isinstance(value, str) and re.fullmatch(r"[0-9]{1,12}", value):
        value = int(value)
    return value if type(value) is int and 0 <= value < 10**12 else None


def read_provider_json(response):
    data = bytearray()
    for chunk in response.iter_content(chunk_size=8192):
        data.extend(chunk)
        if len(data) > 64 * 1024:
            raise ValueError("Likes provider response is too large.")
    return json.loads(data)


class AuthorizedLikesAPI:
    """Adapter for a provider with the signed-off legacy JSON response contract."""

    def __init__(self, enabled=True):
        self.enabled = enabled
        self.mode = "live" if enabled else "disabled"
        self.name = os.environ.get("LIKES_API_PROVIDER", "").strip()
        self.url = os.environ.get("LIKES_API_URL", "").strip()
        self.health_url = os.environ.get("LIKES_API_HEALTH_URL", "").strip()
        self.token = os.environ.get("LIKES_API_TOKEN", "").strip()
        self.auth_header = os.environ.get("LIKES_API_AUTH_HEADER", "Authorization").strip()
        self.auth_prefix = os.environ.get("LIKES_API_AUTH_PREFIX", "Bearer").strip()
        self.regions = {
            value.strip().upper() for value in os.environ.get("LIKES_API_REGIONS", "").split(",")
        }.intersection(REGIONS)

    @property
    def configured(self):
        return bool(
            self.enabled and self.name and self.token and self.regions
            and re.fullmatch(r"[A-Za-z0-9-]{1,64}", self.auth_header)
            and re.fullmatch(r"[!-~]{1,1024}", self.token)
            and re.fullmatch(r"[A-Za-z0-9_-]{0,32}", self.auth_prefix)
            and https_endpoint(self.url)
        )

    @property
    def health_key(self):
        return hashlib.sha256(f"{self.name}|{self.url}|{self.health_url}".encode()).hexdigest()

    @property
    def health_check_supported(self):
        submit = https_endpoint(self.url)
        health = https_endpoint(self.health_url)
        return bool(self.configured and submit and health and submit[:2] == health[:2] and health[2] != submit[2])

    def headers(self):
        return {self.auth_header: f"{self.auth_prefix} {self.token}".strip(), "Accept": "application/json"}

    def check_health(self):
        if not self.health_check_supported:
            raise RuleError("No documented supplier health endpoint is configured.", 409, code="probe_unavailable")
        try:
            with requests.get(
                self.health_url, headers=self.headers(), timeout=(3, 5), allow_redirects=False, stream=True
            ) as response:
                if 200 <= response.status_code < 300:
                    return "responding"
                return http_state(response.status_code)
        except requests.Timeout:
            return "timeout"
        except requests.RequestException:
            return "unreachable"

    def submit(self, region, uid):
        try:
            with requests.get(
                self.url, params={"uid": uid, "server_name": region.lower()}, headers=self.headers(),
                timeout=(3, 12), allow_redirects=False, stream=True,
            ) as response:
                if response.status_code == 429:
                    return LikeResult("provider_limit", provider_state="rate_limited")
                if response.status_code == 422:
                    return LikeResult("invalid_uid")
                if response.status_code != 200:
                    return LikeResult("unverified", provider_state=http_state(response.status_code))
                data = read_provider_json(response)
        except ValueError:
            return LikeResult("unverified", provider_state="invalid_response")
        except requests.Timeout:
            return LikeResult("unverified", provider_state="timeout")
        except requests.RequestException:
            return LikeResult("unverified", provider_state="unreachable")
        if not isinstance(data, dict) or data.get("error") or type(data.get("status")) is not int:
            return LikeResult("unverified", provider_state="invalid_response")
        if data["status"] != 1:
            return LikeResult("failed")
        if str(data.get("UID", uid)) != uid or str(data.get("Region", region)).upper() != region:
            return LikeResult("unverified", provider_state="invalid_response")
        before, after, added = (
            safe_count(data.get(field)) for field in ("LikesbeforeCommand", "LikesafterCommand", "LikesGivenByAPI")
        )
        if added == 0 or (before is not None and after is not None and after <= before):
            return LikeResult("failed")
        name = data.get("PlayerNickname")
        return LikeResult("successful", name[:100] if isinstance(name, str) else None, before, after, added)


def http_state(code):
    if code in {401, 403}:
        return "auth_error"
    if code == 429:
        return "rate_limited"
    return "http_error"


class DevelopmentLikesProvider:
    mode = "development"
    regions = set(REGIONS)
    configured = True
    health_check_supported = False
    health_key = "development"

    def submit(self, region, uid):
        return LikeResult("development_mock")

    def check_health(self):
        raise RuleError("The development provider makes no upstream calls.", 409, code="probe_unavailable")


def load_likes_provider() -> LikesProvider:
    mode = os.environ.get("LIKES_PROVIDER_MODE", "live").strip().lower()
    if mode == "mock":
        if (
            os.environ.get("VEYRA_ENV") != "development"
            or os.environ.get("RENDER") or os.environ.get("APP_URL")
        ):
            log.warning("Likes disabled because the development provider was requested outside local development.")
            return AuthorizedLikesAPI(enabled=False)
        return DevelopmentLikesProvider()
    if mode not in {"disabled", "live"}:
        log.warning("Likes disabled because LIKES_PROVIDER_MODE is invalid.")
    return AuthorizedLikesAPI(enabled=mode == "live")


def likes_paused():
    setting = db.session.get(SystemSetting, "free_likes_paused")
    return bool(setting and setting.value == "1")


def record_provider_health(provider, state, source):
    if provider.mode != "live":
        return
    values = {"checked_at": now(), "state": state, "source": source}
    stmt = insert(LikesProviderHealth).values(provider_key=provider.health_key, **values)
    db.session.execute(stmt.on_conflict_do_update(
        index_elements=["provider_key"], set_=values, where=LikesProviderHealth.checked_at <= values["checked_at"]
    ))


def provider_health(provider):
    paused = likes_paused()
    configured = provider.configured
    row = db.session.get(LikesProviderHealth, provider.health_key) if configured and provider.mode == "live" else None
    state = "not_checked"
    if not configured:
        state = "disabled" if provider.mode == "disabled" else "not_configured"
    elif provider.mode == "development":
        state = "development"
    elif row:
        state = "stale" if utc(row.checked_at) < now() - timedelta(minutes=30) else row.state
    return {
        "mode": provider.mode if configured else "disabled", "state": state, "configured": configured,
        "available": configured and not paused, "paused": paused,
        "regions": sorted(provider.regions) if configured else [],
        "player_lookup": False, "health_check_supported": provider.health_check_supported,
        "last_checked_at": utc(row.checked_at).isoformat() if row else None,
        "last_result": row.state if row else None, "last_source": row.source if row else None,
    }


def valid_player(region, uid, regions=REGIONS):
    if not isinstance(region, str) or region.strip().upper() not in regions:
        raise RuleError("Choose a supported Free Fire region.", code="invalid_region")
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
        "confirmed": status == "successful", "test_only": status in {"development_mock", "MOCK"},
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
            raise RuleError("This request was already used for another player.", 409, code="idempotency_conflict")
        payload = receipt_payload(row, prior)
        payload["remaining_today"] = max(0, limit - used_today(user_id))
        payload["replayed"] = True
        db.session.rollback()
        return payload
    if likes_paused():
        raise RuleError("Free likes have been paused by an administrator.", 503, code="likes_paused")
    if not provider.configured:
        raise RuleError("An authorized likes supplier is not configured.", 503, code="provider_unavailable")
    if region not in provider.regions:
        raise RuleError("This region is unavailable from the configured supplier.", 422, code="unsupported_provider_region")
    current = now()
    if limit <= 0:
        raise daily_limit_error(current)
    reservation_day = current.date()
    stmt = insert(Usage).values(user_id=user_id, usage_date=reservation_day, count=1)
    stmt = stmt.on_conflict_do_update(
        index_elements=["user_id", "usage_date"], set_={"count": Usage.count + 1},
        where=Usage.count < limit,
    ).returning(Usage.count)
    count = db.session.execute(stmt).scalar_one_or_none()
    if count is None:
        raise daily_limit_error(current)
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
    try:
        result = provider.submit(region, uid)
        if result.status not in FINAL_STATES or (provider.mode == "development" and result.status != "development_mock"):
            result = LikeResult("unverified", provider_state="invalid_response")
    except Exception as error:
        log.warning("Likes provider request could not be confirmed (%s)", type(error).__name__)
        result = LikeResult("unverified", provider_state="unreachable")
    attempt = db.session.get(LikeRequest, row_id)
    receipt = db.session.get(LikeReceipt, row_id)
    attempt.status = result.status
    attempt.response_text = MESSAGES[result.status]
    receipt.data = {key: value for key, value in asdict(result).items() if key != "provider_state"}
    record_provider_health(provider, result.provider_state, "request")
    if result.status in {"invalid_uid", "provider_limit", "failed"}:
        db.session.execute(update(Usage).where(
            Usage.user_id == user_id, Usage.usage_date == reservation_day, Usage.count > 0
        ).values(count=Usage.count - 1))
    db.session.commit()
    payload = receipt_payload(attempt, receipt)
    payload["remaining_today"] = max(0, limit - used_today(user_id))
    payload["replayed"] = False
    return payload


def daily_limit_error(current):
    reset = (current + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    return RuleError(
        "Daily limit reached. Requests reset at 00:00 UTC.", 429, code="daily_limit",
        retry_after=max(1, int((reset - current).total_seconds()) + 1), resets_at=reset.isoformat(),
    )


def lookup_receipt(user_id, identifier):
    row = db.session.execute(
        select(LikeRequest, LikeReceipt).outerjoin(LikeReceipt)
        .where(LikeRequest.id == identifier, LikeRequest.user_id == user_id)
    ).one_or_none()
    return receipt_payload(*row) if row else None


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
        .where(LikeRequest.created_at >= midnight, LikeRequest.status.not_in(("MOCK", "development_mock")))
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
