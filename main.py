import os
import logging
import hmac
import hashlib
from datetime import datetime, timezone
from functools import wraps

from flask import Flask, request, jsonify, render_template, redirect, url_for, session, flash
from flask_sqlalchemy import SQLAlchemy
from sqlalchemy import func, desc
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


def utc_today():
    return datetime.now(timezone.utc).date()


def is_admin(user_id):
    return user_id in ADMIN_IDS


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
        bot.reply_to(
            message,
            f"Welcome, {message.from_user.first_name or 'player'}! 👋\n"
            "Use `/like REGION UID` to run a demo request.\n"
            "Daily limit: one request.\n\n"
            "⚠️ MOCK MODE: no real likes are delivered.",
            parse_mode="Markdown",
        )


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
        today = LikeRequest.query.filter(func.date(LikeRequest.created_at) == utc_today().isoformat()).count()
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
    today_requests = LikeRequest.query.filter(func.date(LikeRequest.created_at) == utc_today().isoformat()).count()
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
