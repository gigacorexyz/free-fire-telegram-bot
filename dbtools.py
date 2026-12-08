
from datetime import datetime, timezone
from functools import wraps
from time import time
from uuid import UUID

from flask import jsonify
from flask_sqlalchemy import SQLAlchemy
from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert as postgres_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

db = SQLAlchemy()


def now():
    return datetime.now(timezone.utc)


def utc(value):
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def insert(model):
    builder = postgres_insert if db.engine.dialect.name == "postgresql" else sqlite_insert
    return builder(model)


def lock(model, key):
    """Serialize a write on an existing row in PostgreSQL and local SQLite."""
    column = model.__table__.primary_key.columns.values()[0]
    if db.engine.dialect.name == "sqlite":
        db.session.execute(update(model).where(column == key).values({column: column}))
    return db.session.scalar(
        select(model).where(column == key).with_for_update().execution_options(populate_existing=True)
    )


class RateBucket(db.Model):
    scope = db.Column(db.String(32), primary_key=True)
    subject = db.Column(db.String(80), primary_key=True)
    number = db.Column(db.BigInteger, primary_key=True)
    count = db.Column(db.Integer, nullable=False)


def allowed(scope, subject, limit, seconds):
    bucket = int(time()) // seconds
    stmt = insert(RateBucket).values(scope=scope, subject=str(subject)[:80], number=bucket, count=1)
    stmt = stmt.on_conflict_do_update(
        index_elements=["scope", "subject", "number"],
        set_={"count": RateBucket.count + 1}, where=RateBucket.count < limit,
    ).returning(RateBucket.count)
    accepted = db.session.execute(stmt).scalar_one_or_none() is not None
    # Retain the current and last window only.
    db.session.query(RateBucket).filter_by(scope=scope, subject=str(subject)[:80]).filter(
        RateBucket.number < bucket - 1
    ).delete()
    db.session.commit()
    return accepted


class RuleError(Exception):
    def __init__(self, message, status=400, **details):
        super().__init__(message)
        self.status = status
        self.details = details


def parse_request_id(value):
    if not isinstance(value, str) or len(value) != 36:
        raise RuleError("Provide a UUIDv4 request identifier.", code="invalid_idempotency_key")
    try:
        parsed = UUID(value)
        if parsed.version == 4 and str(parsed) == value.lower():
            return str(parsed)
    except ValueError:
        pass
    raise RuleError("Provide a UUIDv4 request identifier.", code="invalid_idempotency_key")


def as_api(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        try:
            return view(*args, **kwargs)
        except RuleError as err:
            db.session.rollback()
            response = jsonify(error=str(err), **err.details)
            if err.status == 429 and "retry_after" in err.details:
                response.headers["Retry-After"] = str(err.details["retry_after"])
            return response, err.status
    return wrapped
