import hashlib
import json
import logging
import os
import re

from flask import Blueprint, current_app, jsonify, request, url_for
from sqlalchemy.exc import SQLAlchemyError
from werkzeug.exceptions import RequestEntityTooLarge

from dbtools import RuleError, allowed, as_api, db, parse_request_id
from legacy_models import User
from likes import like_history, lookup_receipt, provider_health, request_like

likes_api = Blueprint("likes_api", __name__)
log = logging.getLogger(__name__)


def load_clients():
    try:
        data = json.loads(os.getenv("VEYRA_LIKES_CLIENTS", "{}"))
        if (
            not isinstance(data, dict) or len(data) > 64
            or any(
                not re.fullmatch(r"[0-9a-f]{64}", digest)
                or type(user_id) is not int or not 0 < user_id < 2**52
                for digest, user_id in data.items()
            )
        ):
            raise ValueError
        return data
    except (ValueError, TypeError, RecursionError):
        log.warning("VEYRA_LIKES_CLIENTS is invalid. Bearer clients are disabled.")
        return {}


def register_likes_api(app):
    app.extensions["likes_clients"] = load_clients()
    app.register_blueprint(likes_api)


def actor(auth):
    authorization = request.headers.get("Authorization")
    if authorization:
        if request.headers.get("X-Telegram-Init-Data"):
            raise RuleError("Use one authentication method.", 400, code="ambiguous_auth")
        match = re.fullmatch(r"Bearer ([A-Za-z0-9_-]{43,128})", authorization, re.IGNORECASE | re.ASCII)
        if match:
            digest = hashlib.sha256(match[1].encode("ascii")).hexdigest()
            user_id = current_app.extensions["likes_clients"].get(digest)
            user = db.session.get(User, user_id) if user_id else None
        else:
            user = None
    else:
        user = auth["user"]()
    if user is None:
        raise RuleError("Provide authorized Telegram launch data or a Veyra API bearer key.", 401, code="unauthorized")
    if user.is_banned:
        raise RuleError("Your account is disabled.", 403, code="account_disabled")
    return user


def rate_limit(scope, user_id, maximum):
    if not allowed(scope, user_id, maximum, 60):
        raise RuleError("Too many requests. Try again in a minute.", 429, code="rate_limit", retry_after=60)


def verify_membership(auth, user_id):
    if not auth["membership"](user_id):
        raise RuleError("Telegram channel membership is required.", 403, code="membership_required")


def idempotency_key(data):
    header = request.headers.get("Idempotency-Key")
    body = data.get("request_id")
    key = parse_request_id(header if header is not None else body)
    if header is not None and "request_id" in data and parse_request_id(body) != key:
        raise RuleError("Idempotency-Key and request_id must match.", 400, code="idempotency_mismatch")
    return key


@likes_api.errorhandler(RequestEntityTooLarge)
def body_too_large(_error):
    return jsonify(error="Request body is too large.", code="body_too_large"), 413


@likes_api.post("/api/like")
@as_api
def submit():
    auth = current_app.extensions["store_auth"]
    user = actor(auth)
    if auth["maintenance"]() and not auth["is_admin"](user.id):
        raise RuleError("The service is temporarily under maintenance.", 503, code="maintenance", maintenance=True)
    user_id = user.id
    rate_limit("free-likes", user_id, 10)
    verify_membership(auth, user_id)
    request.max_content_length = 4096
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        raise RuleError("Expected a JSON object.", 400, code="invalid_body")
    key = idempotency_key(data)
    result = request_like(
        user_id, data.get("region"), data.get("uid"), f"web:{user_id}:{key}",
        current_app.config["LIKES_DAILY_LIMIT"], auth["likes"],
    )
    response = jsonify(result)
    response.headers["Location"] = url_for("likes_api.request_status", identifier=result["id"])
    return response, 202 if result["status"] == "processing" else 200


@likes_api.get("/api/like/requests")
@as_api
def request_history():
    auth = current_app.extensions["store_auth"]
    user_id = actor(auth).id
    rate_limit("free-likes-read", user_id, 60)
    verify_membership(auth, user_id)
    limit = request.args.get("limit", 30, type=int)
    return jsonify(items=like_history(user_id, max(1, min(limit, 50))))


@likes_api.get("/api/like/requests/<int:identifier>")
@as_api
def request_status(identifier):
    auth = current_app.extensions["store_auth"]
    user_id = actor(auth).id
    rate_limit("free-likes-read", user_id, 60)
    verify_membership(auth, user_id)
    result = lookup_receipt(user_id, identifier) if 0 < identifier < 2**31 else None
    if result is None:
        raise RuleError("Request not found.", 404, code="request_not_found")
    return jsonify(result)


@likes_api.get("/health/likes")
def readiness():
    try:
        provider = provider_health(current_app.extensions["store_auth"]["likes"])
        return jsonify(service="Veyra Free Fire Likes API", status="healthy", provider=provider)
    except SQLAlchemyError as error:
        db.session.rollback()
        log.warning("Likes health check could not read the database (%s)", type(error).__name__)
        return jsonify(service="Veyra Free Fire Likes API", status="unhealthy"), 503
