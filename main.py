import os
import logging
import threading
import time
import hmac
import hashlib
import json
import re
from pathlib import Path
from secrets import token_urlsafe
from functools import lru_cache
from urllib.parse import urlsplit
from datetime import datetime, timezone, timedelta
from functools import wraps

from flask import Flask, abort, g, request, jsonify, render_template, redirect, url_for, session, flash
from dbtools import RuleError, allowed, as_api, db, now
from commerce import accept_payment, audit, pre_checkout, save_setting, store
from ads import postback
import store_admin  # Registers admin routes on the store blueprint.
from identity import register_user, validate_init_data
from likes import (
    global_limit, like_history, like_stats, likes_paused, load_likes_provider, provider_health,
    record_provider_health, request_like, used_today,
)
from likes_api import register_likes_api
from store_models import install_catalog
from legacy_models import BroadcastJob, LikeRequest, Referral, RewardClaim, RewardWallet, SystemSetting, Usage, User
from sqlalchemy import desc, event, func, inspect, or_, select
import telebot
from telebot import types

logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"))
log = logging.getLogger("free-fire-bot")

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
if not BOT_TOKEN:
    raise RuntimeError("BOT_TOKEN is required. Set it in Render Environment Variables.")
bot_id_text = BOT_TOKEN.partition(":")[0]
BOT_WEBAPP_ID = int(bot_id_text) if re.fullmatch(r"[1-9][0-9]{0,15}", bot_id_text) else None

APP_URL = os.getenv("APP_URL", "").strip().rstrip("/")
WEBHOOK_SECRET = os.getenv("WEBHOOK_SECRET", "").strip()
if WEBHOOK_SECRET and not re.fullmatch(r"[A-Za-z0-9_-]{1,256}", WEBHOOK_SECRET):
    WEBHOOK_SECRET = hashlib.sha256(WEBHOOK_SECRET.encode()).hexdigest()
BOT_MODE = os.getenv("BOT_MODE", "webhook" if APP_URL else "disabled").strip().lower()
TELEGRAM_ENABLED = os.getenv("TELEGRAM_TOKEN_ROTATED") == "1"
if BOT_MODE not in {"webhook", "polling", "disabled"}:
    raise RuntimeError("BOT_MODE must be webhook, polling, or disabled.")
if BOT_MODE == "polling" and APP_URL:
    raise RuntimeError("Use polling with a separate development bot and without APP_URL.")
if TELEGRAM_ENABLED and BOT_MODE == "webhook" and (not APP_URL.startswith("https://") or not WEBHOOK_SECRET):
    raise RuntimeError("Webhook mode requires an HTTPS APP_URL and WEBHOOK_SECRET.")
LIKES_PROVIDER = load_likes_provider()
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
if DATABASE_URL.startswith(("postgres://", "postgresql://")):
    DATABASE_URL = "postgresql+psycopg://" + DATABASE_URL.split("://", 1)[1]
if os.getenv("RENDER") == "true" and not DATABASE_URL.startswith("postgresql"):
    raise RuntimeError("Render requires a persistent PostgreSQL DATABASE_URL.")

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
    PERMANENT_SESSION_LIFETIME=timedelta(hours=8),
    MAX_CONTENT_LENGTH=2 * 1024 * 1024 + 16 * 1024,
    MAX_FORM_PARTS=12,
    TELEGRAM_ENABLED=TELEGRAM_ENABLED,
    LIKES_DAILY_LIMIT=DAILY_LIMIT,
)
db.init_app(app)
bot = telebot.TeleBot(BOT_TOKEN, threaded=True)
bot_user_name = None


@lru_cache(maxsize=32)
def asset(filename):
    digest = hashlib.sha256((Path(app.static_folder) / filename).read_bytes()).hexdigest()[:12]
    return url_for("static", filename=filename, v=digest)


app.jinja_env.globals.update(asset=asset)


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


def touch_user(tg_user, invite=""):
    return register_user(tg_user.id, tg_user.username, tg_user.first_name, invite)


def effective_limit(user):
    return user.daily_limit if user.daily_limit is not None else global_limit(DAILY_LIMIT)


def remaining_today(user):
    return max(0, effective_limit(user) - used_today(user.id))


def configured_channels():
    setting = db.session.get(SystemSetting, "required_channels")
    return json.loads(setting.value) if setting else REQUIRED_CHANNELS


def channel_member(channel, user_id):
    if not TELEGRAM_ENABLED:
        return False
    try:
        member = bot.get_chat_member(channel, user_id)
        return member.status in {"member", "administrator", "creator"} or (
            member.status == "restricted" and getattr(member, "is_member", False)
        )
    except Exception as error:
        log.warning("Telegram membership check failed (%s)", type(error).__name__)
        return False


def check_membership(user_id):
    return all(channel_member(channel, user_id) for channel in configured_channels())


def make_join_markup():
    markup = types.InlineKeyboardMarkup()
    for channel in configured_channels():
        name = channel.lstrip("@")
        if re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{4,31}", name):
            markup.add(types.InlineKeyboardButton(f"Join {channel}", url=f"https://t.me/{name}"))
    markup.add(types.InlineKeyboardButton("Verify membership", callback_data="check_join"))
    return markup


def bot_username():
    name = bot_user_name or os.getenv("TELEGRAM_BOT_USERNAME", "VeyraFreeFireDemoBot").lstrip("@")
    return name if re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{4,31}", name) else None


def send_help(chat_id, admin=False):
    lines = [
        "/start — Open the Free Fire Mini App",
        "/like BD 123456789 — Request free likes for a player UID",
        "/profile — View your remaining daily requests",
        "/history — View your latest likes requests",
        "/refer — Get your referral link",
    ]
    if admin:
        lines.append("/remain — View owner statistics")
    bot.send_message(chat_id, "\n".join(lines))


@bot.message_handler(commands=["start"])
def start_cmd(message):
    with app.app_context():
        start_parts = (message.text or "").split(maxsplit=1)
        invite = start_parts[1] if len(start_parts) == 2 and message.chat.type == "private" else ""
        user = touch_user(message.from_user, invite)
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
            f"Welcome, {message.from_user.first_name or 'player'}.\n"
            "Open Fire Arena to see the store, rewards and order history. "
            "Use /like for a free request and /profile for your daily quota."
        )
        if APP_URL.startswith("https://") and message.chat.type == "private":
            markup = types.InlineKeyboardMarkup()
            markup.add(types.InlineKeyboardButton(
                "🔥 Open Free Fire Mini App",
                web_app=types.WebAppInfo(url=f"{APP_URL}/app"),
            ))
            bot.send_message(message.chat.id, welcome, reply_markup=markup)
        else:
            bot.send_message(message.chat.id, welcome)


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
    send_help(message.chat.id, is_admin(message.from_user.id))


@bot.message_handler(commands=["remain"])
def remain_cmd(message):
    if not is_admin(message.from_user.id) or message.chat.type != "private":
        bot.reply_to(message, "Owner statistics are available to administrators in the bot’s private chat.")
        return
    with app.app_context():
        stats = like_stats(DAILY_LIMIT, LIKES_PROVIDER)
        regions = ", ".join(f"{region}: {count}" for region, count in sorted(stats["regions"].items())) or "None"
        bot.reply_to(message, "\n".join([
            f"Registered users: {stats['total_users']}",
            f"Active today (UTC): {stats['active_users']}",
            f"Requests today: {stats['requests']}",
            f"Successful: {stats['successful']} · Failed or unverified: {stats['failed']}",
            f"Processing: {stats['processing']} · Unused quota: {stats['remaining']}",
            f"Requests by region: {regions}",
            "Likes source: " + ("configured" if stats["provider_configured"] else "unavailable"),
        ]))


@bot.message_handler(commands=["profile", "history", "refer"])
def account_cmd(message):
    if message.chat.type != "private":
        bot.reply_to(message, "Open the bot’s private chat for account information.")
        return
    with app.app_context():
        user = touch_user(message.from_user)
        if user.is_banned or not check_membership(user.id):
            bot.reply_to(message, "Account or channel membership verification required.")
            return
        command = message.text.split()[0].split("@")[0].lower()
        if command == "/profile":
            text = f"Free likes today: {remaining_today(user)}/{effective_limit(user)} remaining. Reset at 00:00 UTC."
        elif command == "/history":
            rows = like_history(user.id, 8)
            text = "\n".join(f"{row['region']} {row['uid']} · {row['message']}" for row in rows) or "No requests yet."
        else:
            username = bot_username()
            text = f"https://t.me/{username}?start=ref_{user.id}" if username else "The referral link is unavailable."
        bot.reply_to(message, text)


@bot.message_handler(commands=["terms"])
def terms_cmd(message):
    bot.reply_to(message, f"Store terms and refunds: {APP_URL}/app/terms" if APP_URL else "See store terms in the Mini App.")


@bot.message_handler(commands=["paysupport"])
def payment_support_cmd(message):
    support = os.getenv("SUPPORT_TELEGRAM_USERNAME", "").lstrip("@")
    text = "Open Orders in the Mini App and keep the order ID for support."
    if re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{4,31}", support):
        text += f" Contact https://t.me/{support}."
    bot.reply_to(message, text)


@bot.message_handler(commands=["like"])
def like_cmd(message):
    with app.app_context():
        user = touch_user(message.from_user)
        if user.is_banned:
            bot.reply_to(message, "Your account is disabled.")
            return
        if not check_membership(user.id):
            bot.reply_to(message, "Join the required channels first.", reply_markup=make_join_markup())
            return
        if maintenance_enabled() and not is_admin(user.id):
            bot.reply_to(message, "The service is temporarily under maintenance.")
            return
        parts = (message.text or "").split()
        if len(parts) != 3:
            bot.reply_to(message, "Usage: /like BD 123456789")
            return
        user_id = user.id
        if not allowed("free-likes", user_id, 10, 60):
            bot.reply_to(message, "Too many requests. Try again in a minute.")
            return
        progress = None

        def processing_notice():
            nonlocal progress
            try:
                progress = bot.reply_to(message, "Processing your free likes request…")
            except Exception as error:
                log.warning("Could not send likes progress (%s)", type(error).__name__)

        try:
            result = request_like(
                user_id, parts[1], parts[2], f"bot:{message.chat.id}:{message.message_id}:{user_id}",
                DAILY_LIMIT, LIKES_PROVIDER, on_processing=processing_notice,
            )
        except RuleError as error:
            db.session.rollback()
            bot.reply_to(message, str(error))
            return
        lines = [result["message"], f"Player UID: {result['uid']} · {result['region']}"]
        for key, label in (
            ("player_name", "Player"), ("likes_before", "Likes before"),
            ("likes_after", "Likes after"), ("likes_added", "Likes added"),
        ):
            if result.get(key) is not None:
                lines.append(f"{label}: {result[key]}")
        lines.append(f"Free requests left today: {result['remaining_today']}")
        text = "\n".join(lines)
        if progress:
            try:
                bot.edit_message_text(text, chat_id=progress.chat.id, message_id=progress.message_id)
                return
            except Exception as error:
                log.warning("Could not edit likes result (%s)", type(error).__name__)
        bot.reply_to(message, text)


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
    if not is_admin(message.from_user.id) or message.chat.type != "private":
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




def miniapp_user():
    if "current_miniapp_user" in g:
        return g.current_miniapp_user
    auth = validate_init_data(
        request.headers.get("X-Telegram-Init-Data", ""),
        token=BOT_TOKEN if TELEGRAM_ENABLED else None,
        bot_id=BOT_WEBAPP_ID,
    )
    if not auth:
        return None
    info, invite = auth
    g.current_miniapp_user = register_user(info["id"], info.get("username"), info.get("first_name"), invite)
    return g.current_miniapp_user


@app.before_request
def enforce_maintenance_mode():
    if request.method in {"GET", "HEAD", "OPTIONS"} or not request.path.startswith("/api/"):
        return None
    if request.path.startswith("/api/admin/") or request.blueprint == "likes_api":
        return None
    if not maintenance_enabled():
        return None
    user = miniapp_user()
    if user and is_admin(user.id):
        return None
    return jsonify(error="The service is temporarily under maintenance.", maintenance=True), 503


@app.before_request
def protect_dashboard_forms():
    if request.path.startswith("/dashboard") and request.method == "POST":
        token = session.get("dashboard_csrf", "")
        sent = request.form.get("csrf_token", "")
        if not token or not hmac.compare_digest(token.encode(), sent.encode()):
            abort(403)


@app.context_processor
def dashboard_csrf():
    def token():
        if "dashboard_csrf" not in session:
            session["dashboard_csrf"] = token_urlsafe(32)
        return session["dashboard_csrf"]

    return {"csrf_token": token}


@app.after_request
def add_response_headers(response):
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["X-Content-Type-Options"] = "nosniff"
    if request.path.startswith(("/api/", "/dashboard", "/app")):
        response.headers["Cache-Control"] = "no-store"
    if request.path.startswith("/dashboard"):
        response.headers["X-Frame-Options"] = "DENY"
    return response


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
        "membership_required": bool(configured_channels()),
        "support": support_link(),
        "maintenance": maintenance_enabled() and not is_admin(user.id),
        "referral_count": Referral.query.filter_by(referrer_user_id=user.id).count(),
    }


def support_link():
    username = os.getenv("SUPPORT_TELEGRAM_USERNAME", "").lstrip("@")
    return f"https://t.me/{username}" if re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{4,31}", username) else None


@app.get("/app")
def mini_app():
    return render_template("store.html", start_view="home", bot_username=bot_username())


@app.get("/app/community")
def community_app():
    return render_template("store.html", start_view="community", bot_username=bot_username())


@app.get("/app/community/management")
def community_management():
    return render_template("miniapp.html", app_title="Fire Arena · Community Management")


@app.get("/app/terms")
def store_terms():
    return render_template("terms.html", support=support_link())


@app.get("/api/me")
def api_me():
    user = miniapp_user()
    if not user:
        return jsonify(error="Open Fire Arena from the bot in an up-to-date Telegram app to sign in."), 401
    if user.is_banned:
        return jsonify(error="Your account is disabled."), 403
    if not check_membership(user.id):
        if not TELEGRAM_ENABLED:
            if not is_admin(user.id):
                return jsonify(error="Telegram channel verification is temporarily unavailable."), 503
        else:
            return jsonify(error="Join the required Telegram channels before using the app.",
                           membership_required=True, channels=configured_channels()), 403
    payload = miniapp_user_payload(user)
    payload["recent_requests"] = like_history(user.id, 5)
    return jsonify(payload)


@app.get("/api/history")
def api_history():
    user = miniapp_user()
    if not user:
        return jsonify(error="Telegram authentication failed."), 401
    if user.is_banned or not check_membership(user.id):
        return jsonify(error="Account or channel membership verification required."), 403
    return jsonify(items=like_history(user.id))


@app.get("/api/referrals")
def api_referrals():
    user = miniapp_user()
    if not user:
        return jsonify(error="Telegram authentication failed."), 401
    if user.is_banned:
        return jsonify(error="Your account is disabled."), 403
    username = bot_username()
    link = f"https://t.me/{username}?start=ref_{user.id}" if username else None
    return jsonify(count=Referral.query.filter_by(referrer_user_id=user.id).count(), link=link)


def reward_wallet_for(user_id):
    wallet = db.session.get(RewardWallet, user_id)
    if wallet is None:
        from dbtools import insert
        db.session.execute(insert(RewardWallet).values(user_id=user_id).on_conflict_do_nothing())
        wallet = db.session.get(RewardWallet, user_id)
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
        {"key": "daily_request", "title": "Arena Activity", "description": "Complete one free likes request today.", "progress": min(request_count, 1), "target": 1, "coins": 20, "xp": 15},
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
            {"key": "first_request", "title": "First Drop", "description": "Complete your first likes request.", "unlocked": total_requests >= 1},
            {"key": "five_requests", "title": "Arena Regular", "description": "Complete five likes requests.", "unlocked": total_requests >= 5},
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
    if user.is_banned or not is_admin(user.id):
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
        audit(admin.id, "maintenance_changed", "store", enabled=body["enabled"])
        db.session.commit()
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
        if not TELEGRAM_ENABLED:
            return jsonify(error="Telegram broadcasts are paused until the bot token is replaced."), 503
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
        audit(admin.id, "player_" + action, target.id, daily_limit=target.daily_limit)
        db.session.commit()
        return jsonify({
            "success": True,
            "user_id": target.id,
            "is_banned": target.is_banned,
            "daily_limit": effective_limit(target),
            "uses_global_limit": target.daily_limit is None,
        })


@app.get("/")
def home():
    return redirect(url_for("mini_app"))


@app.get("/health")
def health():
    try:
        db.session.execute(db.text("SELECT 1"))
        return jsonify(status="healthy", database=db.engine.dialect.name,
                       telegram_auth="enabled" if BOT_WEBAPP_ID or TELEGRAM_ENABLED else "unconfigured",
                       telegram_bot="enabled" if TELEGRAM_ENABLED and BOT_MODE == "webhook" else "paused"), 200
    except Exception as error:
        log.error("Database health check failed (%s)", type(error).__name__)
        return jsonify(status="unhealthy"), 503


@app.post(WEBHOOK_PATH)
def telegram_webhook():
    supplied = request.headers.get("X-Telegram-Bot-Api-Secret-Token", "")
    if not TELEGRAM_ENABLED or BOT_MODE != "webhook" or not WEBHOOK_SECRET:
        return "Webhook disabled", 503
    if not hmac.compare_digest(supplied.encode(), WEBHOOK_SECRET.encode()):
        return "Forbidden", 403
    data = request.get_json(silent=True)
    if not isinstance(data, dict) or type(data.get("update_id")) is not int:
        return "Invalid update", 400
    try:
        update = types.Update.de_json(data)
        if update.pre_checkout_query:
            pre_checkout(update.pre_checkout_query)
        elif update.message and update.message.successful_payment:
            accept_payment(update.message.from_user.id, update.message.successful_payment)
        elif update.message and (data.get("message") or {}).get("refunded_payment"):
            refund = types.RefundedPayment.de_json(data["message"]["refunded_payment"])
            accept_payment(update.message.from_user.id, refund, refunded=True)
        else:
            bot.process_new_updates([update])
        return "OK", 200
    except Exception as error:
        db.session.rollback()
        log.warning("Telegram update processing failed (%s)", type(error).__name__)
        return "Internal Server Error", 500


app.add_url_rule("/callbacks/monetag", "monetag_postback", postback)


def dashboard_login_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if not session.get("ops_signed_in"):
            return redirect(url_for("login"))
        return fn(*args, **kwargs)
    return wrapper


@app.route("/dashboard/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        if not allowed("dashboard-login", request.remote_addr or "unknown", 8, 900):
            return render_template("login.html"), 429
        username = request.form.get("username", "")
        password = request.form.get("password", "")
        if username == DASHBOARD_USERNAME and hmac.compare_digest(password.encode(), DASHBOARD_PASSWORD.encode()):
            session.clear()
            session["ops_signed_in"] = True
            session.permanent = True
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
        global_limit=global_limit(DAILY_LIMIT),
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


@app.route("/api/admin/likes-settings", methods=["GET", "POST"])
@as_api
def api_likes_settings():
    from commerce import body, flag, number

    admin, error = require_miniapp_admin()
    if error:
        return error
    if request.method == "POST":
        if not allowed("likes-settings", admin.id, 8, 60):
            raise RuleError("Too many updates. Try again in a minute.", 429)
        data = body()
        limit = number(data, "daily_limit", 0, 1000)
        channels = data.get("channels")
        if not isinstance(channels, list) or len(channels) > 10 or any(
            not isinstance(channel, str) or not re.fullmatch(r"@[A-Za-z][A-Za-z0-9_]{4,31}", channel)
            for channel in channels
        ):
            raise RuleError("Enter up to 10 public channels as @channel usernames.")
        normalized = list(dict.fromkeys(channel.lower() for channel in channels))
        save_setting("required_channels", json.dumps(normalized))
        save_setting("free_likes_daily_limit", limit)
        paused = likes_paused()
        if "paused" in data:
            paused = flag(data, "paused")
            save_setting("free_likes_paused", paused)
        audit(admin.id, "likes_settings", "free_likes", channels=normalized, daily_limit=limit, paused=paused)
        db.session.commit()
    return jsonify(
        channels=configured_channels(), stats=like_stats(DAILY_LIMIT, LIKES_PROVIDER),
        provider=provider_health(LIKES_PROVIDER),
    )


@app.post("/api/admin/likes-provider/check")
@as_api
def api_likes_provider_check():
    admin, error = require_miniapp_admin()
    if error:
        return error
    if not LIKES_PROVIDER.health_check_supported:
        raise RuleError("No documented supplier health endpoint is configured.", 409, code="probe_unavailable")
    if not allowed("likes-probe", "provider", 1, 60):
        raise RuleError("Wait a minute before checking again.", 429, code="rate_limit", retry_after=60)
    state = LIKES_PROVIDER.check_health()
    record_provider_health(LIKES_PROVIDER, state, "probe")
    audit(admin.id, "likes_provider_check", "free_likes", state=state)
    db.session.commit()
    return jsonify(provider=provider_health(LIKES_PROVIDER))


app.extensions["store_auth"] = {
    "user": miniapp_user, "is_admin": is_admin, "membership": check_membership,
    "channel_member": channel_member, "maintenance": maintenance_enabled, "likes": LIKES_PROVIDER,
    "support": support_link,
}
app.extensions["telegram_bot"] = bot
app.register_blueprint(store)
register_likes_api(app)


def initialize():
    with app.app_context():
        if db.engine.dialect.name == "sqlite":
            @event.listens_for(db.engine, "connect")
            def foreign_keys(connection, _):
                connection.execute("PRAGMA foreign_keys = ON")
        with db.engine.begin() as connection:
            if connection.dialect.name == "postgresql":
                connection.execute(db.text("SELECT pg_advisory_xact_lock(830690061)"))
            legacy_tables = {"user", "like_request", "referral", "system_setting", "reward_wallet"}
            prior = legacy_tables.intersection(inspect(connection).get_table_names())
            if prior:
                log.info("Database preflight found %d of %d legacy tables", len(prior), len(legacy_tables))
            db.metadata.create_all(bind=connection)
            ready = legacy_tables.intersection(inspect(connection).get_table_names())
            if prior - ready:
                raise RuntimeError("Legacy schema verification failed.")
            present = connection.execute(select(User.id).limit(1)).first() is not None
            log.info("Additive schema upgrade ready (%s); existing users present: %s",
                     connection.dialect.name, present)
        install_catalog()
        BroadcastJob.query.filter(BroadcastJob.status.in_(["queued", "running"])).update(
            {BroadcastJob.status: "interrupted"})
        db.session.commit()


def run_polling():
    global bot_user_name

    if not TELEGRAM_ENABLED or bot.get_webhook_info().url:
        raise RuntimeError("Polling requires a separate enabled bot token with no webhook.")
    bot_user_name = bot.get_me().username
    try:
        bot.infinity_polling(allowed_updates=["message", "callback_query"], skip_pending=False)
    finally:
        bot.stop_polling()


def configure_webhook():
    global bot_user_name

    try:
        bot_user_name = bot.get_me().username
        if not bot.set_webhook(
            url=WEBHOOK_URL, secret_token=WEBHOOK_SECRET,
            allowed_updates=["message", "callback_query", "pre_checkout_query"], drop_pending_updates=False,
        ):
            log.error("Telegram did not accept webhook registration")
            return
        log.info("Telegram webhook registered")
        bot.set_chat_menu_button(menu_button=types.MenuButtonWebApp(
            type="web_app", text="Open App", web_app=types.WebAppInfo(url=f"{APP_URL}/app"),
        ))
    except Exception as error:
        log.warning("Could not configure Telegram webhook or menu (%s)", type(error).__name__)


initialize()
if TELEGRAM_ENABLED and BOT_MODE == "webhook":
    configure_webhook()

if __name__ == "__main__":
    if BOT_MODE == "polling":
        run_polling()
    else:
        host = "127.0.0.1" if LIKES_PROVIDER.mode == "development" else "0.0.0.0"
        app.run(host=host, port=int(os.getenv("PORT", "10000")))
