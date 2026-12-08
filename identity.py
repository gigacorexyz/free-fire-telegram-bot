
import base64
import hashlib
import hmac
import json
import re
from datetime import timedelta
from urllib.parse import parse_qsl

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from dbtools import db, insert, now
from legacy_models import Referral, User
from likes import PlayerActivity


# Telegram's published production key for Mini App third-party verification.
TELEGRAM_WEBAPP_PUBLIC_KEY = Ed25519PublicKey.from_public_bytes(bytes.fromhex(
    "e7bf03a2fa4602af4580703d88dda5bb59f32ed8b02a56c187fe7d34caed242d"
))


def data_check_string(data, excluded=()):
    return "\n".join(f"{key}={value}" for key, value in sorted(data.items()) if key not in excluded)


def verify_telegram_signature(data, bot_id):
    signature = data.get("signature", "")
    if not bot_id or not re.fullmatch(r"[A-Za-z0-9_-]{86}(?:==)?", signature):
        return False
    check = data_check_string(data, ("signature",))
    try:
        TELEGRAM_WEBAPP_PUBLIC_KEY.verify(
            base64.urlsafe_b64decode(signature.rstrip("=") + "=="),
            f"{bot_id}:WebAppData\n{check}".encode(),
        )
    except InvalidSignature:
        return False
    return True


def verify_telegram_hmac(data, received, token):
    if not token:
        return False
    secret = hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
    expected = hmac.new(secret, data_check_string(data).encode(), hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, received)


def validate_init_data(init_data, token=None, *, bot_id=None):
    if not init_data or len(init_data) > 8192:
        return None
    try:
        pairs = parse_qsl(init_data, keep_blank_values=True, strict_parsing=True, max_num_fields=24, errors="strict")
        data = dict(pairs)
        if len(data) != len(pairs) or any(
            not re.fullmatch(r"[a-zA-Z0-9_]+", key) or "\n" in value or "\r" in value for key, value in pairs
        ):
            return None
        received = data.pop("hash", "")
        current_time = int(now().timestamp())
        issued = int(data.get("auth_date", 0))
        if not re.fullmatch(r"[0-9a-f]{64}", received) or not current_time - 3600 <= issued <= current_time + 60:
            return None
        if not (verify_telegram_signature(data, bot_id) or verify_telegram_hmac(data, received, token)):
            return None
        user = json.loads(data.get("user", "{}"))
        if not isinstance(user, dict) or type(user.get("id")) is not int or not 0 < user["id"] < 2**52:
            return None
        return user, data.get("start_param", "")
    except (ValueError, TypeError):
        return None


def telegram_name(value):
    return value[:128] if isinstance(value, str) else None


def register_user(identifier, username, name, invite=""):
    result = insert(User).values(
        id=identifier, username=telegram_name(username), first_name=telegram_name(name)
    ).on_conflict_do_nothing().returning(User.id)
    created = db.session.execute(result).scalar_one_or_none() is not None
    user = db.session.get(User, identifier)
    user.username, user.first_name = telegram_name(username), telegram_name(name)
    if created and re.fullmatch(r"ref_[0-9]{1,16}", invite or ""):
        ref_id = int(invite[4:])
        referred_by = db.session.get(User, ref_id)
        if ref_id != identifier and referred_by and not referred_by.is_banned:
            db.session.add(Referral(referred_user_id=identifier, referrer_user_id=ref_id))
    current = now()
    seen = insert(PlayerActivity).values(user_id=identifier, seen_at=current)
    db.session.execute(seen.on_conflict_do_update(
        index_elements=["user_id"], set_={"seen_at": current},
        where=PlayerActivity.seen_at < current - timedelta(minutes=10),
    ))
    db.session.commit()
    return user
