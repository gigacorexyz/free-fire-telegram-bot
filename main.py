import os
import logging
import threading
import time
import hmac
import hashlib
import json
from urllib.parse import parse_qsl
from datetime import datetime, timezone, timedelta
from functools import wraps

from flask import Flask, request, jsonify, render_template, redirect, url_for, session, flash
from flask_sqlalchemy import SQLAlchemy
from sqlalchemy import func, desc, or_
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
import telebot
from telebot import types

logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"))
log = logging.getLogger("free-fire-bot")

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
if not BOT_TOKEN:
    raise RuntimeError("BOT_TOKEN is required. Set it in Render Environment Variables.")

APP_URL = os.getenv("APP_URL", "").strip().rstrip("/")
WEBHOOK_SECRET = os.getenv("WEBHOOK_SECRET", "").strip()
WEBHOOK_PATH = "/telegram/webhook"
WEBHOOK_URL = f"{APP_URL}{WEBHOOK_PATH}" if APP_URL else ""
ADMIN_IDS = {
    int(value.strip()) for value in os.getenv("ADMIN_IDS", "").split(",")
    if value.strip().isdigit()
}
REQUIRED_CHANNELS = [
    item.strip() for item in os.getenv("REQUIRED_CHANNELS", "").split(",")
    if item.strip()
]
DAILY_LIMIT = max(1, int(os.getenv("DAILY_LIMIT", "1")))
DASHBOARD_USERNAME = os.getenv("DASHBOARD_USERNAME", "admin")
DASHBOARD_PASSWORD = os.getenv("DASHBOARD_PASSWORD", "")
SECRET_KEY = os.getenv("SECRET_KEY", "")
DATABASE_URL = os.getenv("DATABASE_URL", "sqlite:///bot.db")
if DATABASE_URL.startswith("postgres://"):
    DATABASE_URL = DATABASE_URL.replace("postgres://", "postgresql://", 1)

if not SECRET_KEY:
    raise RuntimeError("SECRET_KEY is required. Generate a long random value.")
if not DASHBOARD_PASSWORD:
    raise RuntimeError("DASHBOARD_PASSWORD is required.")

app = Flask(__name__)
app.config.update(
    SECRET_KEY=SECRET_KEY,
    SQLALCHEMY_DATABASE_URI=DATABASE_URL,
    SQLALCHEMY_TRACK_MODIFICATIONS=False,
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=bool(APP_URL.startswith("https://")),
)
db = SQLAlchemy(app)
bot = telebot.TeleBot(BOT_TOKEN, threaded=True)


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


def utc_today():
    return datetime.now(timezone.utc).date()


def is_admin(user_id):
    return user_id in ADMIN_IDS


def maintenance_enabled():
    setting = db.session.get(SystemSetting, "maintenance_mode")
    return bool(setting and setting.value == "1")


def set_maintenance(enabled):
    setting = db.session.get(SystemSetting, "maintenance_mode")
    if setting is None:
        db.session.add(SystemSetting(key="maintenance_mode", value="1" if enabled else "0"))
    else:
        setting.value = "1" if enabled else "0"
    db.session.commit()


def touch_user(tg_user):
    user = db.session.get(User, tg_user.id)
    if user is None:
        user = User(id=tg_user.id)
        db.session.add(user)
    user.username = tg_user.username
    user.first_name = tg_user.first_name
    db.session.commit()
    return user


def effective_limit(user):
    return user.daily_limit if user.daily_limit is not None else DAILY_LIMIT


def reserve_daily_slot(user):
    """Atomically reserve a daily request slot to prevent concurrent quota bypass."""
    today = utc_today()
    limit = effective_limit(user)
    dialect = db.engine.dialect.name
    if dialect == "postgresql":
        stmt = pg_insert(Usage).values(user_id=user.id, usage_date=today, count=1)
    else:
        stmt = sqlite_insert(Usage).values(user_id=user.id, usage_date=today, count=1)
    stmt = stmt.on_conflict_do_update(
        index_elements=["user_id", "usage_date"],
        set_={"count": Usage.count + 1},
        where=Usage.count < limit,
    ).returning(Usage.count)
    result = db.session.execute(stmt).scalar_one_or_none()
    db.session.commit()
    return result is not None


def remaining_today(user):
    row = Usage.query.filter_by(user_id=user.id, usage_date=utc_today()).first()
    return max(0, effective_limit(user) - (row.count if row else 0))


def check_membership(user_id):
    if not REQUIRED_CHANNELS:
        return True
    for channel in REQUIRED_CHANNELS:
        try:
            member = bot.get_chat_member(channel, user_id)
            if member.status in ("left", "kicked"):
                return False
        except Exception:
            log.exception("Could not verify membership for %s", channel)
            return False
    return True


def mock_like_result(region, uid):
    """Deterministic demo result; it never contacts or modifies Free Fire accounts."""
    seed = int(hashlib.sha256(f"{region}:{uid}:{utc_today()}".encode()).hexdigest()[:8], 16)
    before = 1200 + seed % 18000
    given = 100
    return {
        "nickname": f"DEMO_PLAYER_{uid[-4:]}",
        "before": before,
        "after": before + given,
        "given": given,
        "note": "DEMO ONLY — no likes were sent to Free Fire.",
    }


def make_join_markup():
    markup = types.InlineKeyboardMarkup()
    for channel in REQUIRED_CHANNELS:
        name = channel.lstrip("@")
        markup.add(types.InlineKeyboardButton(f"Join {channel}", url=f"https://t.me/{name}"))
    markup.add(types.InlineKeyboardButton("I've joined — Check", callback_data="check_join"))
    return markup


def send_help(chat_id):
    bot.send_message(
        chat_id,
        "🔥 *Free Fire Likes Demo Bot*\n\n"
        "`/like REGION UID` — simulate a likes request\n"
        "`/remain` — see today's remaining requests\n"
        "`/help` — show this help\n\n"
        "Example: `/like BD 123456789`\n"
        "This bot is in MOCK mode. It does not deliver real likes.",
        parse_mode="Markdown",
    )


@bot.message_handler(commands=["start"])
def start_cmd(message):
    with app.app_context():
        user = touch_user(message.from_user)
        start_parts = (message.text or "").split(maxsplit=1)
        if len(start_parts) == 2 and start_parts[1].startswith("ref_") and start_parts[1][4:].isdigit():
            referrer_id = int(start_parts[1][4:])
            if referrer_id != user.id and db.session.get(User, referrer_id) and not Referral.query.filter_by(referred_user_id=user.id).first():
                db.session.add(Referral(referred_user_id=user.id, referrer_user_id=referrer_id))
                db.session.commit()
        if user.is_banned:
            bot.reply_to(message, "Your access has been disabled. Contact an administrator.")
            return
        if not check_membership(message.from_user.id):
            bot.send_message(
                message.chat.id,
                "Please join the required channel(s), then press Check.",
                reply_markup=make_join_markup(),
            )
            return
        welcome = (
            f"Welcome, {message.from_user.first_name or 'player'}! 👋\n"
            "Open the Mini App to submit a player UID, view your daily quota and request history.\n\n"
            "⚠️ MOCK MODE: requests are simulated; no real likes are delivered."
        )
        if APP_URL.startswith("https://"):
            markup = types.InlineKeyboardMarkup()
            markup.add(types.InlineKeyboardButton(
                "🔥 Open Free Fire Mini App",
                web_app=types.WebAppInfo(url=f"{APP_URL}/app"),
            ))
            bot.send_message(message.chat.id, welcome, reply_markup=markup)
        else:
            bot.send_message(message.chat.id, welcome + "\nSet APP_URL to an HTTPS Render URL to enable the Mini App.")


@bot.callback_query_handler(func=lambda call: call.data == "check_join")
def check_join_callback(call):
    with app.app_context():
        if check_membership(call.from_user.id):
            bot.answer_callback_query(call.id, "Membership verified!")
            bot.send_message(call.message.chat.id, "✅ Membership verified. Send /start.")
        else:
            bot.answer_callback_query(call.id, "Please join all required channels first.", show_alert=True)


@bot.message_handler(commands=["help"])
def help_cmd(message):
    send_help(message.chat.id)


@bot.message_handler(commands=["remain"])
def remain_cmd(message):
    with app.app_context():
        user = touch_user(message.from_user)
        if user.is_banned:
            bot.reply_to(message, "Your access has been disabled.")
            return
        bot.reply_to(message, f"Today's remaining requests: {remaining_today(user)}/{effective_limit(user)}")


@bot.message_handler(commands=["like"])
def like_cmd(message):
    with app.app_context():
        user = touch_user(message.from_user)
        if user.is_banned:
            bot.reply_to(message, "Your access has been disabled.")
            return
        if not check_membership(message.from_user.id):
            bot.reply_to(message, "Join the required channel(s) first.", reply_markup=make_join_markup())
            return
        if maintenance_enabled() and not is_admin(user.id):
            bot.reply_to(message, "🛠 The service is temporarily under maintenance. Please try again later.")
            return
        parts = (message.text or "").split()
        if len(parts) != 3:
            bot.reply_to(message, "Usage: `/like REGION UID`\nExample: `/like BD 123456789`", parse_mode="Markdown")
            return
        region, uid = parts[1].upper(), parts[2]
        if not (2 <= len(region) <= 8 and region.isalpha()):
            bot.reply_to(message, "Invalid region. Use letters only, e.g. BD, IND, BR.")
            return
        if not (5 <= len(uid) <= 20 and uid.isdigit()):
            bot.reply_to(message, "Invalid UID. Use 5–20 digits.")
            return
        if not reserve_daily_slot(user):
            bot.reply_to(message, f"Daily limit reached. Try again after 00:00 UTC. Limit: {effective_limit(user)} per day.")
            return
        result = mock_like_result(region, uid)
        response = (
            "🧪 *MOCK REQUEST COMPLETED*\n\n"
            f"👤 Nickname: `{result['nickname']}`\n"
            f"🆔 UID: `{uid}`\n"
            f"🌍 Region: `{region}`\n"
            f"❤️ Likes before: `{result['before']}`\n"
            f"❤️ Likes after: `{result['after']}`\n"
            f"➕ Simulated likes: `{result['given']}`\n\n"
            "⚠️ *DEMO ONLY:* No likes were sent to Free Fire.\n"
            f"Requests remaining today: `{remaining_today(user)}`"
        )
        db.session.add(
            LikeRequest(
                user_id=user.id,
                username=user.username,
                region=region,
                game_uid=uid,
                status="MOCK",
                response_text=result["note"],
            )
        )
        db.session.commit()
        bot.reply_to(message, response, parse_mode="Markdown")


@bot.message_handler(commands=["admin"])
def admin_cmd(message):
    if not is_admin(message.from_user.id):
        bot.reply_to(message, "Admin access only.")
        return
    bot.reply_to(
        message,
        "🛠 *Admin commands*\n"
        "`/stats` — usage stats\n"
        "`/ban USER_ID` — ban user\n"
        "`/unban USER_ID` — unban user\n"
        "`/setlimit USER_ID NUMBER` — custom daily limit\n"
        "`/setlimit USER_ID default` — use global limit",
        parse_mode="Markdown",
    )


@bot.message_handler(commands=["stats"])
def stats_cmd(message):
    if not is_admin(message.from_user.id):
        return
    with app.app_context():
        users = User.query.count()
        total = LikeRequest.query.count()
        today = LikeRequest.query.filter(func.date(LikeRequest.created_at) == utc_today()).count()
        bot.reply_to(message, f"📊 Users: {users}\nDemo requests: {total}\nToday: {today}")


@bot.message_handler(commands=["ban", "unban"])
def ban_cmd(message):
    if not is_admin(message.from_user.id):
        return
    parts = (message.text or "").split()
    if len(parts) != 2 or not parts[1].isdigit():
        bot.reply_to(message, "Usage: /ban USER_ID or /unban USER_ID")
        return
    with app.app_context():
        user = db.session.get(User, int(parts[1]))
        if not user:
            bot.reply_to(message, "User not found.")
            return
        user.is_banned = message.text.startswith("/ban")
        db.session.commit()
        bot.reply_to(message, "User banned." if user.is_banned else "User unbanned.")


@bot.message_handler(commands=["setlimit"])
def setlimit_cmd(message):
    if not is_admin(message.from_user.id):
        return
    parts = (message.text or "").split()
    if len(parts) != 3 or not parts[1].isdigit() or (
        parts[2].lower() != "default" and not parts[2].isdigit()
    ):
        bot.reply_to(message, "Usage: /setlimit USER_ID NUMBER|default")
        return
    with app.app_context():
        user = db.session.get(User, int(parts[1]))
        if not user:
            bot.reply_to(message, "User not found.")
            return
        user.daily_limit = None if parts[2].lower() == "default" else max(0, min(1000, int(parts[2])))
        db.session.commit()
        bot.reply_to(message, "Limit updated.")




def validate_telegram_init_data(init_data):
    """Validate Telegram Mini App initData using Telegram's documented HMAC scheme."""
    if not init_data or len(init_data) > 8192:
        return None
    try:
        pairs = parse_qsl(init_data, keep_blank_values=True, strict_parsing=True)
        data = dict(pairs)
        received_hash = data.pop("hash", "")
        if not received_hash or len(received_hash) != 64:
            return None
        check_string = "\n".join(f"{key}={value}" for key, value in sorted(data.items()))
        secret_key = hmac.new(b"WebAppData", BOT_TOKEN.encode("utf-8"), hashlib.sha256).digest()
        calculated = hmac.new(secret_key, check_string.encode("utf-8"), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(calculated, received_hash):
            return None
        auth_date = int(data.get("auth_date", "0"))
        now = int(datetime.now(timezone.utc).timestamp())
        if auth_date > now + 60 or now - auth_date > 86400:
            return None
        user_data = json.loads(data.get("user", "{}"))
        user_id = int(user_data.get("id", 0))
        if user_id <= 0:
            return None
        return user_data
    except (ValueError, TypeError, json.JSONDecodeError):
        return None


def miniapp_user():
    telegram_user = validate_telegram_init_data(request.headers.get("X-Telegram-Init-Data", ""))
    if not telegram_user:
        return None
    user = db.session.get(User, int(telegram_user["id"]))
    if user is None:
        user = User(id=int(telegram_user["id"]))
        db.session.add(user)
    user.username = telegram_user.get("username")
    user.first_name = telegram_user.get("first_name")
    db.session.commit()
    return user

@app.before_request
def enforce_maintenance_mode():
    # Keep authentication and admin controls reachable, but block every normal Mini App API
    # while maintenance is active. Admins are deliberately exempt.
    if not maintenance_enabled():
        return None
    if not request.path.startswith("/api/") or request.path == "/api/me" or request.path.startswith("/api/admin/"):
        return None
    user = miniapp_user()
    if user and is_admin(user.id):
        return None
    return jsonify({
        "error": "🛠 Maintenance mode is active. The service will be back shortly.",
        "maintenance": True
    }), 503


def miniapp_user_payload(user):
    usage = Usage.query.filter_by(user_id=user.id, usage_date=utc_today()).first()
    used = usage.count if usage else 0
    limit = effective_limit(user)
    return {
        "id": user.id,
        "username": user.username,
        "first_name": user.first_name,
        "is_admin": is_admin(user.id),
        "daily_limit": limit,
        "used_today": used,
        "total_requests": LikeRequest.query.filter_by(user_id=user.id).count(),
        "remaining_today": max(0, limit - used),
        "membership_required": bool(REQUIRED_CHANNELS),
        "maintenance": maintenance_enabled() and not is_admin(user.id),
        "referral_count": Referral.query.filter_by(referrer_user_id=user.id).count(),
    }


@app.route("/app")
def mini_app():
    return render_template("miniapp.html", app_title="Free Fire Arena")


@app.route("/api/me", methods=["GET"])
def api_me():
    with app.app_context():
        user = miniapp_user()
        if not user:
            return jsonify({"error": "Telegram authentication failed. Open this app inside Telegram."}), 401
        if user.is_banned:
            return jsonify({"error": "Your account is disabled."}), 403
        if not check_membership(user.id):
            return jsonify({"error": "Join the required Telegram channel(s) before using the app.", "membership_required": True}), 403
        recent = LikeRequest.query.filter_by(user_id=user.id).order_by(desc(LikeRequest.created_at)).limit(5).all()
        payload = miniapp_user_payload(user)
        payload["recent_requests"] = [{
            "region": item.region,
            "uid": item.game_uid,
            "status": item.status,
            "created_at": item.created_at.isoformat() if item.created_at else None,
        } for item in recent]
        return jsonify(payload)


@app.route("/api/history", methods=["GET"])
def api_history():
    with app.app_context():
        user = miniapp_user()
        if not user:
            return jsonify({"error": "Telegram authentication failed."}), 401
        if user.is_banned:
            return jsonify({"error": "Your account is disabled."}), 403
        if not check_membership(user.id):
            return jsonify({"error": "Join the required Telegram channel(s) first."}), 403
        items = LikeRequest.query.filter_by(user_id=user.id).order_by(desc(LikeRequest.created_at)).limit(30).all()
        return jsonify({"items": [{
            "region": item.region,
            "uid": item.game_uid,
            "status": item.status,
            "created_at": item.created_at.isoformat() if item.created_at else None,
            "response_text": item.response_text,
        } for item in items]})


@app.route("/api/like", methods=["POST"])
def api_like():
    with app.app_context():
        user = miniapp_user()
        if not user:
            return jsonify({"error": "Telegram authentication failed. Reopen the Mini App from your Telegram bot."}), 401
        if user.is_banned:
            return jsonify({"error": "Your account is disabled."}), 403
        if not check_membership(user.id):
            return jsonify({"error": "Join the required Telegram channel(s) first.", "membership_required": True}), 403
        if maintenance_enabled() and not is_admin(user.id):
            return jsonify({"error": "The service is temporarily under maintenance.", "maintenance": True}), 503
        body = request.get_json(silent=True) or {}
        region = str(body.get("region", "")).strip().upper()
        uid = str(body.get("uid", "")).strip()
        if not (2 <= len(region) <= 8 and region.isalpha()):
            return jsonify({"error": "Choose a valid region."}), 400
        if not (5 <= len(uid) <= 20 and uid.isdigit()):
            return jsonify({"error": "Player UID must contain 5–20 digits."}), 400
        if not reserve_daily_slot(user):
            return jsonify({
                "error": "Daily request limit reached. Please try again after 00:00 UTC.",
                "remaining_today": remaining_today(user),
                "daily_limit": effective_limit(user),
            }), 429
        result = mock_like_result(region, uid)
        db.session.add(LikeRequest(
            user_id=user.id,
            username=user.username,
            region=region,
            game_uid=uid,
            status="MOCK",
            response_text=result["note"],
        ))
        db.session.commit()
        return jsonify({
            "status": "MOCK",
            "demo_only": True,
            "nickname": result["nickname"],
            "region": region,
            "uid": uid,
            "before": result["before"],
            "after": result["after"],
            "given": result["given"],
            "remaining_today": remaining_today(user),
            "message": result["note"],
        }), 200

@app.route("/api/referrals", methods=["GET"])
def api_referrals():
    with app.app_context():
        user = miniapp_user()
        if not user:
            return jsonify({"error": "Telegram authentication failed."}), 401
        if user.is_banned:
            return jsonify({"error": "Your account is disabled."}), 403
        try:
            username = bot.get_me().username
        except Exception:
            username = None
        link = f"https://t.me/{username}?start=ref_{user.id}" if username else None
        return jsonify({"count": Referral.query.filter_by(referrer_user_id=user.id).count(), "link": link})


def reward_wallet_for(user_id):
    wallet = db.session.get(RewardWallet, user_id)
    if wallet is None:
        wallet = RewardWallet(user_id=user_id)
        db.session.add(wallet)
        db.session.flush()
    return wallet


def reward_level(xp):
    return (max(0, int(xp)) // 100) + 1


def daily_mission_state(user, today):
    request_count = LikeRequest.query.filter(
        LikeRequest.user_id == user.id,
        func.date(LikeRequest.created_at) == today
    ).count()
    referral_count = Referral.query.filter(
        Referral.referrer_user_id == user.id,
        func.date(Referral.created_at) == today
    ).count()
    definitions = [
        {"key": "daily_request", "title": "Arena Activity", "description": "Complete one demo request today.", "progress": min(request_count, 1), "target": 1, "coins": 20, "xp": 15},
        {"key": "daily_invite", "title": "Bring a Friend", "description": "Refer one new Telegram user today.", "progress": min(referral_count, 1), "target": 1, "coins": 40, "xp": 25},
    ]
    for item in definitions:
        item["completed"] = item["progress"] >= item["target"]
        item["claimed"] = RewardClaim.query.filter_by(
            user_id=user.id, reward_key=item["key"], reward_date=today
        ).first() is not None
        item["can_claim"] = item["completed"] and not item["claimed"]
    return definitions


@app.route("/api/rewards", methods=["GET"])
def api_rewards():
    with app.app_context():
        user = miniapp_user()
        if not user:
            return jsonify({"error": "Telegram authentication failed."}), 401
        if user.is_banned:
            return jsonify({"error": "Your account is disabled."}), 403
        if not check_membership(user.id):
            return jsonify({"error": "Join the required Telegram channel(s) first."}), 403
        today = utc_today()
        wallet = reward_wallet_for(user.id)
        db.session.commit()
        total_requests = LikeRequest.query.filter_by(user_id=user.id).count()
        referrals = Referral.query.filter_by(referrer_user_id=user.id).count()
        claims = RewardClaim.query.filter_by(user_id=user.id).count()
        streak_badge = wallet.current_streak >= 7
        achievements = [
            {"key": "first_request", "title": "First Drop", "description": "Complete your first demo request.", "unlocked": total_requests >= 1},
            {"key": "five_requests", "title": "Arena Regular", "description": "Complete five demo requests.", "unlocked": total_requests >= 5},
            {"key": "five_referrals", "title": "Squad Builder", "description": "Refer five new players.", "unlocked": referrals >= 5},
            {"key": "week_streak", "title": "Seven-Day Streak", "description": "Reach a seven-day check-in streak.", "unlocked": streak_badge},
        ]
        return jsonify({
            "wallet": {"coins": wallet.coins, "xp": wallet.xp, "level": reward_level(wallet.xp), "current_streak": wallet.current_streak, "last_checkin": wallet.last_checkin.isoformat() if wallet.last_checkin else None, "claims": claims},
            "checkin": {"available": wallet.last_checkin != today, "base_coins": 25, "base_xp": 10},
            "missions": daily_mission_state(user, today),
            "achievements": achievements,
            "demo_only": True
        })


@app.route("/api/rewards/checkin", methods=["POST"])
def api_rewards_checkin():
    with app.app_context():
        user = miniapp_user()
        if not user:
            return jsonify({"error": "Telegram authentication failed."}), 401
        if user.is_banned:
            return jsonify({"error": "Your account is disabled."}), 403
        if not check_membership(user.id):
            return jsonify({"error": "Join the required Telegram channel(s) first."}), 403
        today = utc_today()
        wallet = reward_wallet_for(user.id)
        if RewardClaim.query.filter_by(user_id=user.id, reward_key="daily_checkin", reward_date=today).first():
            return jsonify({"error": "Today's check-in has already been claimed."}), 409
        yesterday = today - timedelta(days=1)
        streak = wallet.current_streak + 1 if wallet.last_checkin == yesterday else 1
        coins = 25 + min(streak - 1, 6) * 5
        xp = 10
        wallet.coins += coins
        wallet.xp += xp
        wallet.current_streak = streak
        wallet.last_checkin = today
        db.session.add(RewardClaim(user_id=user.id, reward_key="daily_checkin", reward_date=today, coins=coins, xp=xp))
        try:
            db.session.commit()
        except Exception:
            db.session.rollback()
            return jsonify({"error": "Today's check-in has already been claimed."}), 409
        return jsonify({"success": True, "coins": coins, "xp": xp, "streak": streak, "wallet": {"coins": wallet.coins, "xp": wallet.xp, "level": reward_level(wallet.xp)}})


@app.route("/api/rewards/claim", methods=["POST"])
def api_rewards_claim():
    with app.app_context():
        user = miniapp_user()
        if not user:
            return jsonify({"error": "Telegram authentication failed."}), 401
        if user.is_banned:
            return jsonify({"error": "Your account is disabled."}), 403
        if not check_membership(user.id):
            return jsonify({"error": "Join the required Telegram channel(s) first."}), 403
        body = request.get_json(silent=True) or {}
        key = str(body.get("mission_key", "")).strip()
        today = utc_today()
        definitions = {item["key"]: item for item in daily_mission_state(user, today)}
        mission = definitions.get(key)
        if not mission:
            return jsonify({"error": "Unknown mission."}), 400
        if not mission["completed"]:
            return jsonify({"error": "Complete the mission before claiming its reward."}), 409
        if mission["claimed"]:
            return jsonify({"error": "This mission reward has already been claimed today."}), 409
        wallet = reward_wallet_for(user.id)
        wallet.coins += mission["coins"]
        wallet.xp += mission["xp"]
        db.session.add(RewardClaim(user_id=user.id, reward_key=key, reward_date=today, coins=mission["coins"], xp=mission["xp"]))
        try:
            db.session.commit()
        except Exception:
            db.session.rollback()
            return jsonify({"error": "This mission reward has already been claimed today."}), 409
        return jsonify({"success": True, "coins": mission["coins"], "xp": mission["xp"], "wallet": {"coins": wallet.coins, "xp": wallet.xp, "level": reward_level(wallet.xp)}})


@app.route("/api/leaderboard", methods=["GET"])
def api_leaderboard():
    with app.app_context():
        viewer = miniapp_user()
        if not viewer:
            return jsonify({"error": "Telegram authentication failed."}), 401
        if viewer.is_banned:
            return jsonify({"error": "Your account is disabled."}), 403
        if not check_membership(viewer.id):
            return jsonify({"error": "Join the required Telegram channel(s) first."}), 403

        rows = (
            db.session.query(
                User.id,
                User.username,
                User.first_name,
                func.count(LikeRequest.id).label("request_count"),
            )
            .join(LikeRequest, LikeRequest.user_id == User.id)
            .filter(User.is_banned.is_(False))
            .group_by(User.id, User.username, User.first_name)
            .order_by(desc("request_count"), User.id.asc())
            .limit(25)
            .all()
        )
        items = []
        for rank, row in enumerate(rows, start=1):
            display_name = row.first_name or (f"@{row.username}" if row.username else "Player")
            items.append({
                "rank": rank,
                "name": display_name[:32],
                "requests": int(row.request_count),
                "is_you": row.id == viewer.id,
            })
        return jsonify({"items": items, "metric": "total_demo_requests", "demo_only": True})




def require_miniapp_admin():
    """Authenticate the Telegram Mini App request and enforce server-side admin access."""
    user = miniapp_user()
    if not user:
        return None, (jsonify({"error": "Telegram authentication failed."}), 401)
    if not is_admin(user.id):
        return None, (jsonify({"error": "Administrator access required."}), 403)
    return user, None


@app.route("/api/admin/overview", methods=["GET"])
def api_admin_overview():
    with app.app_context():
        admin, error = require_miniapp_admin()
        if error:
            return error
        today = utc_today()
        total_users = User.query.count()
        banned_users = User.query.filter_by(is_banned=True).count()
        total_requests = LikeRequest.query.count()
        today_requests = LikeRequest.query.filter(
            func.date(LikeRequest.created_at) == today
        ).count()
        recent = LikeRequest.query.order_by(desc(LikeRequest.created_at)).limit(10).all()
        return jsonify({
            "stats": {
                "total_users": total_users,
                "banned_users": banned_users,
                "total_requests": total_requests,
                "today_requests": today_requests,
            },
            "recent": [{
                "user_id": item.user_id,
                "username": item.username,
                "uid": item.game_uid,
                "region": item.region,
                "status": item.status,
                "created_at": item.created_at.isoformat() if item.created_at else None,
            } for item in recent],
            "global_daily_limit": DAILY_LIMIT,
            "maintenance": maintenance_enabled(),
            "referrals": Referral.query.count(),
        })


@app.route("/api/admin/analytics", methods=["GET"])
def api_admin_analytics():
    with app.app_context():
        admin, error = require_miniapp_admin()
        if error:
            return error
        requests = []
        users = []
        for offset in range(6, -1, -1):
            day = utc_today() - timedelta(days=offset)
            requests.append({"date": day.isoformat(), "requests": LikeRequest.query.filter(func.date(LikeRequest.created_at) == day).count()})
            users.append({"date": day.isoformat(), "users": User.query.filter(func.date(User.created_at) == day).count()})
        return jsonify({"daily_requests": requests, "new_users": users, "referrals": Referral.query.count()})


@app.route("/api/admin/maintenance", methods=["POST"])
def api_admin_maintenance():
    with app.app_context():
        admin, error = require_miniapp_admin()
        if error:
            return error
        body = request.get_json(silent=True) or {}
        if not isinstance(body.get("enabled"), bool):
            return jsonify({"error": "enabled must be true or false."}), 400
        set_maintenance(body["enabled"])
        return jsonify({"success": True, "maintenance": maintenance_enabled()})


broadcast_lock = threading.Lock()
broadcast_thread = None


def run_broadcast(job_id):
    with app.app_context():
        job = db.session.get(BroadcastJob, job_id)
        if not job or job.status != "queued":
            return
        job.status = "running"
        recipients = [row[0] for row in db.session.query(User.id).filter_by(is_banned=False).all()]
        job.total = len(recipients)
        message_text = job.message
        db.session.commit()
    for user_id in recipients:
        try:
            bot.send_message(user_id, message_text, disable_web_page_preview=True)
            delivered = True
        except Exception as exc:
            log.info("Broadcast delivery failed for user %s: %s", user_id, type(exc).__name__)
            delivered = False
        with app.app_context():
            current = db.session.get(BroadcastJob, job_id)
            if current:
                if delivered:
                    current.sent += 1
                else:
                    current.failed += 1
                db.session.commit()
        time.sleep(0.04)
    with app.app_context():
        current = db.session.get(BroadcastJob, job_id)
        if current:
            current.status = "completed"
            current.finished_at = datetime.now(timezone.utc)
            db.session.commit()


def launch_broadcast(job_id):
    global broadcast_thread
    with broadcast_lock:
        if broadcast_thread and broadcast_thread.is_alive():
            return False
        broadcast_thread = threading.Thread(target=run_broadcast, args=(job_id,), daemon=True)
        broadcast_thread.start()
        return True


@app.route("/api/admin/broadcast", methods=["GET", "POST"])
def api_admin_broadcast():
    with app.app_context():
        admin, error = require_miniapp_admin()
        if error:
            return error
        if request.method == "GET":
            jobs = BroadcastJob.query.order_by(desc(BroadcastJob.created_at)).limit(10).all()
            return jsonify({"jobs": [{"id": j.id, "status": j.status, "total": j.total, "sent": j.sent, "failed": j.failed} for j in jobs]})
        body = request.get_json(silent=True) or {}
        message_text = str(body.get("message", "")).strip()
        action = str(body.get("action", "preview")).lower()
        if not message_text or len(message_text) > 3500:
            return jsonify({"error": "Message must contain 1–3500 characters."}), 400
        audience = User.query.filter_by(is_banned=False).count()
        message_digest = hashlib.sha256(message_text.encode("utf-8")).hexdigest()
        preview_token = hmac.new(SECRET_KEY.encode("utf-8"), f"{admin.id}:{audience}:{message_digest}".encode("utf-8"), hashlib.sha256).hexdigest()
        if action == "preview":
            return jsonify({"preview": True, "audience": audience, "message": message_text, "preview_token": preview_token})
        if action != "send" or body.get("confirm") is not True or not hmac.compare_digest(str(body.get("preview_token", "")), preview_token):
            return jsonify({"error": "Create a fresh preview and confirm that exact message and audience."}), 400
        if BroadcastJob.query.filter(BroadcastJob.status.in_(["queued", "running"])).first():
            return jsonify({"error": "Another broadcast is already queued or running."}), 409
        job = BroadcastJob(admin_id=admin.id, message=message_text, status="queued", total=audience)
        db.session.add(job)
        db.session.commit()
        if not launch_broadcast(job.id):
            job.status = "failed"
            db.session.commit()
            return jsonify({"error": "Broadcast worker is busy. Please retry."}), 409
        return jsonify({"success": True, "job_id": job.id, "audience": audience, "status": "queued"}), 202


@app.route("/api/admin/users", methods=["GET"])
def api_admin_users():
    with app.app_context():
        admin, error = require_miniapp_admin()
        if error:
            return error
        query = request.args.get("q", "").strip()[:80]
        users_query = User.query
        if query:
            filters = []
            if query.isdigit():
                filters.append(User.id == int(query))
            filters.append(User.username.ilike(f"%{query.lstrip('@')}%"))
            filters.append(User.first_name.ilike(f"%{query}%"))
            users_query = users_query.filter(or_(*filters))
        users = users_query.order_by(desc(User.created_at)).limit(50).all()
        results = []
        for item in users:
            usage = Usage.query.filter_by(user_id=item.id, usage_date=utc_today()).first()
            results.append({
                "id": item.id,
                "username": item.username,
                "first_name": item.first_name,
                "is_banned": item.is_banned,
                "daily_limit": item.daily_limit,
                "effective_limit": effective_limit(item),
                "used_today": usage.count if usage else 0,
                "total_requests": LikeRequest.query.filter_by(user_id=item.id).count(),
                "created_at": item.created_at.isoformat() if item.created_at else None,
            })
        return jsonify({"items": results})


@app.route("/api/admin/users/<int:user_id>", methods=["POST"])
def api_admin_update_user(user_id):
    with app.app_context():
        admin, error = require_miniapp_admin()
        if error:
            return error
        body = request.get_json(silent=True) or {}
        action = str(body.get("action", "")).strip().lower()
        target = db.session.get(User, user_id)
        if not target:
            return jsonify({"error": "User not found."}), 404
        if target.id == admin.id and action == "ban":
            return jsonify({"error": "You cannot ban your own administrator account."}), 400
        if action == "ban":
            target.is_banned = True
        elif action == "unban":
            target.is_banned = False
        elif action == "reset_limit":
            target.daily_limit = None
        elif action == "set_limit":
            try:
                limit = int(body.get("limit"))
            except (TypeError, ValueError):
                return jsonify({"error": "Enter a valid daily limit."}), 400
            if not 0 <= limit <= 1000:
                return jsonify({"error": "Daily limit must be between 0 and 1000."}), 400
            target.daily_limit = limit
        else:
            return jsonify({"error": "Unsupported admin action."}), 400
        db.session.commit()
        return jsonify({
            "success": True,
            "user_id": target.id,
            "is_banned": target.is_banned,
            "daily_limit": effective_limit(target),
            "uses_global_limit": target.daily_limit is None,
        })


@app.route("/")
def home():
    return jsonify({"service": "Free Fire Telegram Demo Bot", "mode": "MOCK", "status": "ok"})


@app.route("/health")
def health():
    try:
        db.session.execute(db.text("SELECT 1"))
        return jsonify({"status": "healthy", "mode": "MOCK"}), 200
    except Exception:
        log.exception("Health check failed")
        return jsonify({"status": "unhealthy"}), 503


@app.route(WEBHOOK_PATH, methods=["POST"])
def telegram_webhook():
    if WEBHOOK_SECRET:
        supplied = request.headers.get("X-Telegram-Bot-Api-Secret-Token", "")
        if not hmac.compare_digest(supplied, WEBHOOK_SECRET):
            return "Forbidden", 403
    try:
        update = request.get_data().decode("utf-8")
        bot.process_new_updates([types.Update.de_json(update)])
        return "OK", 200
    except Exception:
        log.exception("Webhook update processing failed")
        return "Internal Server Error", 500


def dashboard_login_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if not session.get("dashboard_logged_in"):
            return redirect(url_for("login"))
        return fn(*args, **kwargs)
    return wrapper


@app.route("/dashboard/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        username = request.form.get("username", "")
        password = request.form.get("password", "")
        if username == DASHBOARD_USERNAME and hmac.compare_digest(password, DASHBOARD_PASSWORD):
            session.clear()
            session["dashboard_logged_in"] = True
            return redirect(url_for("dashboard"))
        flash("Invalid username or password.")
    return render_template("login.html")


@app.route("/dashboard/logout", methods=["POST"])
@dashboard_login_required
def logout():
    session.clear()
    return redirect(url_for("login"))


@app.route("/dashboard")
@dashboard_login_required
def dashboard():
    total_users = User.query.count()
    banned_users = User.query.filter_by(is_banned=True).count()
    total_requests = LikeRequest.query.count()
    today_requests = LikeRequest.query.filter(func.date(LikeRequest.created_at) == utc_today()).count()
    recent = LikeRequest.query.order_by(desc(LikeRequest.created_at)).limit(50).all()
    users = User.query.order_by(desc(User.created_at)).limit(100).all()
    return render_template(
        "dashboard.html",
        total_users=total_users,
        banned_users=banned_users,
        total_requests=total_requests,
        today_requests=today_requests,
        recent=recent,
        users=users,
        global_limit=DAILY_LIMIT,
    )


@app.route("/dashboard/user/<int:user_id>/ban", methods=["POST"])
@dashboard_login_required
def dashboard_ban(user_id):
    user = db.session.get(User, user_id)
    if user:
        user.is_banned = True
        db.session.commit()
    return redirect(url_for("dashboard"))


@app.route("/dashboard/user/<int:user_id>/unban", methods=["POST"])
@dashboard_login_required
def dashboard_unban(user_id):
    user = db.session.get(User, user_id)
    if user:
        user.is_banned = False
        db.session.commit()
    return redirect(url_for("dashboard"))


@app.route("/dashboard/user/<int:user_id>/limit", methods=["POST"])
@dashboard_login_required
def dashboard_limit(user_id):
    user = db.session.get(User, user_id)
    value = request.form.get("daily_limit", "default")
    if user:
        if value == "default":
            user.daily_limit = None
        elif value.isdigit():
            user.daily_limit = max(0, min(1000, int(value)))
        db.session.commit()
    return redirect(url_for("dashboard"))


def initialize():
    with app.app_context():
        db.create_all()
        interrupted = BroadcastJob.query.filter(BroadcastJob.status.in_(["queued", "running"])).all()
        for job in interrupted:
            job.status = "interrupted"
        if interrupted:
            db.session.commit()
    if APP_URL.startswith("https://"):
        try:
            bot.set_chat_menu_button(menu_button=types.MenuButtonWebApp(
                type="web_app", text="Open App", web_app=types.WebAppInfo(url=f"{APP_URL}/app")
            ))
        except Exception:
            log.exception("Could not configure Telegram Mini App menu button")
    if WEBHOOK_URL:
        try:
            bot.remove_webhook()
            bot.set_webhook(
                url=WEBHOOK_URL,
                secret_token=WEBHOOK_SECRET or None,
                drop_pending_updates=False,
            )
            log.info("Telegram webhook configured: %s", WEBHOOK_URL)
        except Exception:
            log.exception("Failed to configure Telegram webhook")
    else:
        log.warning("APP_URL not set; webhook is not configured. Set APP_URL to your Render URL.")


initialize()

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.getenv("PORT", "10000")))