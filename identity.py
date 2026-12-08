
import hashlib
import hmac
import json
import re
from datetime import timedelta
from urllib.parse import parse_qsl

from sqlalchemy import select

from dbtools import db, insert, now
from legacy_models import Referral, User
from likes import PlayerActivity


def validate_init_data(init_data, token):
    if not init_data or len(init_data) > 8192:
        return None
    try:
        pairs = parse_qsl(init_data, keep_blank_values=True, strict_parsing=True, max_num_fields=24)
        data = dict(pairs)
        received = data.pop("hash", "")
        if len(data) != len(pairs) - 1 or not re.fullmatch(r"[0-9a-f]{64}", received):
            return None
        check = "\n".join(f"{key}={value}" for key, value in sorted(data.items()))
        secret = hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
        expected = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
        current_time = int(now().timestamp())
        issued = int(data.get("auth_date", 0))
        if not hmac.compare_digest(expected, received) or not current_time - 3600 <= issued <= current_time + 60:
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
