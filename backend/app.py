"""Local-first transaction API with optional PostgreSQL via DATABASE_URL."""
from __future__ import annotations

import csv
import base64
import hashlib
import hmac
import ipaddress
import secrets
import io
import os
import json
import logging
import smtplib
import ssl
from email.message import EmailMessage
import re
from urllib.parse import quote, urlsplit
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta, timezone
from typing import Any

import pandas as pd
from fastapi import BackgroundTasks, FastAPI, File, HTTPException, Request, Response, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field
from sqlalchemy import Date, DateTime, Float, ForeignKey, Integer, String, create_engine, select
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, sessionmaker
from dotenv import load_dotenv

load_dotenv()
logger = logging.getLogger(__name__)


CATEGORY_KEYWORDS: dict[str, tuple[str, ...]] = {
    "Groceries": ("grocery", "market", "basket", "zepto", "blinkit", "instamart", "supermarket", "fresh produce", "fresh market", "freshdirect"),
    "Dining": ("restaurant", "cafe", "coffee", "freshmenu", "swiggy", "zomato", "food", "kitchen", "grill", "bistro", "pizza"),
    "Transport": ("uber", "ola", "rapido", "metro", "fuel", "petrol", "cab", "bus", "parking"),
    "Shopping": ("amazon", "flipkart", "myntra", "shopping", "store", "mall", "fashion", "book", "h&m"),
    "Subscriptions": ("spotify", "netflix", "subscription", "prime video", "youtube premium", "hotstar"),
    "Health": ("pharmacy", "apollo", "doctor", "hospital", "health", "medical", "cult.fit"),
    "Utilities": ("electricity", "water bill", "broadband", "airtel", "jio", "recharge", "internet"),
}
VALID_CATEGORIES = set(CATEGORY_KEYWORDS) | {"Other"}


def rule_category(text: str) -> str:
    normalized = text.casefold()
    for category, keywords in CATEGORY_KEYWORDS.items():
        if any(keyword in normalized for keyword in keywords):
            return category
    return "Other"


def parse_amount(value: Any) -> float:
    text = "".join(char for char in str("" if value is None else value).strip() if char.isdigit() or char in ",.+()-")
    if not text:
        return float("nan")
    text = text.strip("()+-")
    comma, dot = text.rfind(","), text.rfind(".")
    if comma >= 0 and dot >= 0:
        text = text.replace(".", "").replace(",", ".") if comma > dot else text.replace(",", "")
    elif comma >= 0:
        decimals = len(text) - comma - 1
        text = text.replace(",", ".") if decimals in (1, 2) else text.replace(",", "")
    try:
        return abs(float(text))
    except ValueError:
        return float("nan")


class Base(DeclarativeBase):
    pass


class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    display_name: Mapped[str] = mapped_column(String(100))
    email: Mapped[str] = mapped_column(String(320), unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(String(256))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))


class LoginSession(Base):
    __tablename__ = "login_sessions"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


class AccountToken(Base):
    __tablename__ = "account_tokens"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    purpose: Mapped[str] = mapped_column(String(32), index=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


class EmailVerification(Base):
    __tablename__ = "email_verifications"
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class MFASettings(Base):
    __tablename__ = "mfa_settings"
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    secret_ciphertext: Mapped[str] = mapped_column(String(512))
    enabled: Mapped[bool] = mapped_column(default=False)
    recovery_hashes: Mapped[str] = mapped_column(String(4000), default="[]")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))


class Transaction(Base):
    __tablename__ = "transactions"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    posted_at: Mapped[date] = mapped_column(Date, index=True)
    merchant: Mapped[str] = mapped_column(String(250), index=True)
    amount: Mapped[float] = mapped_column(Float)
    category: Mapped[str] = mapped_column(String(80), index=True)
    location: Mapped[str] = mapped_column(String(250), default="")
    method: Mapped[str] = mapped_column(String(80), default="card")


database_url = os.getenv("DATABASE_URL", "sqlite:///./spendsense.db")
engine = create_engine(database_url, connect_args={"check_same_thread": False} if database_url.startswith("sqlite") else {}, pool_pre_ping=True)
Session = sessionmaker(bind=engine, autoflush=False)


@asynccontextmanager
async def lifespan(_: FastAPI):
    from alembic import command
    from alembic.config import Config
    from pathlib import Path

    migration_config = Config(str(Path(__file__).resolve().parent.parent / "alembic.ini"))
    with engine.begin() as connection:
        migration_config.attributes["connection"] = connection
        command.upgrade(migration_config, "head")
    yield


app = FastAPI(title="SpendSense API", version="1.0.0", description="Local-first transaction analysis API", lifespan=lifespan)
PUBLIC_ORIGIN = os.getenv("PUBLIC_ORIGIN", os.getenv("CORS_ORIGINS", "http://localhost:5173").split(",")[0]).rstrip("/")
ALLOWED_ORIGINS = {origin.strip().rstrip("/") for origin in os.getenv("CORS_ORIGINS", PUBLIC_ORIGIN).split(",") if origin.strip()}
ALLOWED_ORIGINS.add(PUBLIC_ORIGIN)
if engine.dialect.name == "sqlite":
    ALLOWED_ORIGINS.update({"http://localhost:5173", "http://127.0.0.1:5173"})
app.add_middleware(CORSMiddleware, allow_origins=sorted(ALLOWED_ORIGINS), allow_methods=["GET", "POST", "DELETE"], allow_headers=["Content-Type"])


def validate_request_origin(request: Request) -> None:
    origin = request.headers.get("origin", "").rstrip("/")
    if not origin or not any(hmac.compare_digest(origin, allowed) for allowed in ALLOWED_ORIGINS):
        raise HTTPException(403, "Request origin is not allowed")


def local_password_reset_fallback(request: Request) -> bool:
    """Allow a visible reset link only for direct loopback development requests."""
    if os.getenv("SMTP_HOST", "").strip() and os.getenv("SMTP_FROM", "").strip():
        return False
    origin = request.headers.get("origin", "").rstrip("/")
    client_host = request.client.host if request.client else ""
    try:
        parts = urlsplit(origin)
        origin_is_local = parts.scheme == "http" and parts.hostname in {"localhost", "127.0.0.1", "::1"}
        client_is_local = client_host.casefold() == "localhost" or ipaddress.ip_address(client_host).is_loopback
        return bool(origin_is_local and client_is_local)
    except ValueError:
        return False


class RegisterIn(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    email: str = Field(min_length=3, max_length=320)
    password: str = Field(min_length=12, max_length=256)


class LoginIn(BaseModel):
    email: str = Field(min_length=3, max_length=320)
    password: str = Field(min_length=1, max_length=256)


class EmailIn(BaseModel):
    email: str = Field(min_length=3, max_length=320)


class PasswordResetIn(BaseModel):
    token: str = Field(min_length=20, max_length=200)
    password: str = Field(min_length=12, max_length=256)


class PasswordChangeIn(BaseModel):
    current_password: str = Field(min_length=1, max_length=256)
    new_password: str = Field(min_length=12, max_length=256)


class AccountTokenIn(BaseModel):
    token: str = Field(min_length=20, max_length=200)


class MFACodeIn(BaseModel):
    code: str = Field(min_length=6, max_length=32)


class MFAChallengeIn(BaseModel):
    challenge: str = Field(min_length=20, max_length=200)
    code: str = Field(min_length=6, max_length=32)


class MFADisableIn(BaseModel):
    password: str = Field(min_length=1, max_length=256)
    code: str = Field(min_length=6, max_length=32)


def password_digest(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 600_000)
    return "pbkdf2_sha256$600000$" + base64.b64encode(salt).decode() + "$" + base64.b64encode(digest).decode()


def password_matches(password: str, stored: str) -> bool:
    try:
        scheme, rounds, salt, expected = stored.split("$")
        actual = hashlib.pbkdf2_hmac("sha256", password.encode(), base64.b64decode(salt), int(rounds))
        return scheme == "pbkdf2_sha256" and hmac.compare_digest(actual, base64.b64decode(expected))
    except (ValueError, TypeError):
        return False


def _fernet():
    from cryptography.fernet import Fernet

    key = os.getenv("MFA_ENCRYPTION_KEY", "").strip()
    if not key:
        raise HTTPException(503, "Authenticator setup is unavailable until MFA_ENCRYPTION_KEY is configured.")
    try:
        return Fernet(key.encode("ascii"))
    except (ValueError, UnicodeEncodeError):
        raise HTTPException(503, "MFA_ENCRYPTION_KEY is invalid. Generate a Fernet key and restart the API.") from None


def _totp(secret: str, timestamp: int | None = None) -> str:
    counter = int((datetime.now(timezone.utc).timestamp() if timestamp is None else timestamp) // 30)
    key = base64.b32decode(secret + "=" * ((8 - len(secret) % 8) % 8), casefold=True)
    digest = hmac.new(key, counter.to_bytes(8, "big"), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    value = (int.from_bytes(digest[offset:offset + 4], "big") & 0x7FFFFFFF) % 1_000_000
    return f"{value:06d}"


def _verify_totp(secret: str, candidate: str) -> bool:
    if not re.fullmatch(r"\d{6}", candidate):
        return False
    now = datetime.now(timezone.utc).timestamp()
    return any(hmac.compare_digest(_totp(secret, now + offset * 30), candidate) for offset in (-1, 0, 1))


def _new_recovery_codes(count: int = 8) -> tuple[list[str], list[str]]:
    codes = [secrets.token_hex(10).upper() for _ in range(count)]
    hashes = [hashlib.sha256(code.encode()).hexdigest() for code in codes]
    return codes, hashes


def _verify_mfa_code(settings: MFASettings, candidate: str) -> bool:
    if re.fullmatch(r"\d{6}", candidate):
        try:
            secret = _fernet().decrypt(settings.secret_ciphertext.encode()).decode("ascii")
        except Exception:
            return False
        return _verify_totp(secret, candidate)
    digest = hashlib.sha256(candidate.strip().replace("-", "").upper().encode()).hexdigest()
    stored = json.loads(settings.recovery_hashes or "[]")
    if not isinstance(stored, list):
        return False
    for code_hash in stored:
        if hmac.compare_digest(code_hash, digest):
            settings.recovery_hashes = json.dumps([item for item in stored if not hmac.compare_digest(item, digest)])
            return True
    return False


def profile(user: User) -> dict[str, Any]:
    return {"id": user.id, "display_name": user.display_name, "email": user.email}


def current_user(request: Request, session: Any) -> User | None:
    token = request.cookies.get("spendsense_session")
    if not token:
        return None
    digest = hashlib.sha256(token.encode()).hexdigest()
    login = session.scalar(select(LoginSession).where(LoginSession.token_hash == digest))
    if not login:
        return None
    expires = login.expires_at
    if expires.tzinfo is None:
        expires = expires.replace(tzinfo=timezone.utc)
    if expires <= datetime.now(timezone.utc):
        session.delete(login)
        return None
    return session.get(User, login.user_id)


def set_login_cookie(response: Response, session: Any, user: User) -> None:
    token = secrets.token_urlsafe(32)
    session.add(LoginSession(user_id=user.id, token_hash=hashlib.sha256(token.encode()).hexdigest(),
        expires_at=datetime.now(timezone.utc) + timedelta(days=30)))
    response.set_cookie("spendsense_session", token, max_age=2592000, httponly=True,
        secure=os.getenv("COOKIE_SECURE", "false").lower() == "true", samesite="strict", path="/api")


class TransactionIn(BaseModel):
    posted_at: date
    merchant: str = Field(min_length=1, max_length=250)
    amount: float = Field(gt=0, le=10_000_000)
    category: str | None = None
    location: str = ""
    method: str = "card"


class RuleIn(BaseModel):
    merchant: str = Field(min_length=1, max_length=250)
    category: str


class MerchantIn(BaseModel):
    merchant: str = Field(min_length=1, max_length=250)


def to_dict(row: Transaction) -> dict[str, Any]:
    return {"id": row.id, "date": row.posted_at.isoformat(), "merchant": row.merchant, "amount": row.amount,
            "category": row.category, "location": row.location, "method": row.method}


def classify_rows(training_texts: list[str], labels: list[str], descriptions: list[str]) -> list[dict[str, Any]]:
    """Learn from saved user-labeled rows, else use transparent keyword rules."""
    from sklearn.feature_extraction.text import TfidfVectorizer
    from sklearn.linear_model import LogisticRegression
    from sklearn.pipeline import make_pipeline

    model = None
    if len(training_texts) >= 8 and len(set(labels)) >= 2 and all(label in VALID_CATEGORIES for label in labels):
        model = make_pipeline(TfidfVectorizer(ngram_range=(1, 2), strip_accents="unicode", sublinear_tf=True),
                              LogisticRegression(max_iter=600, class_weight="balanced", random_state=7))
        model.fit(training_texts, labels)

    result = []
    for description in descriptions:
        predicted = model.predict([description])[0] if model else rule_category(description)
        confidence = float(max(model.predict_proba([description])[0])) if model else None
        result.append({"category": predicted, "method": "ml" if model else "rules", "confidence": confidence})
    return result


def send_password_reset_email(email: str, token: str) -> bool:
    host = os.getenv("SMTP_HOST", "").strip()
    sender = os.getenv("SMTP_FROM", "").strip()
    if not host or not sender:
        return False
    port = int(os.getenv("SMTP_PORT", "587"))
    username, password = os.getenv("SMTP_USERNAME", ""), os.getenv("SMTP_PASSWORD", "")
    origin = os.getenv("PUBLIC_ORIGIN", "http://localhost:5173").rstrip("/")
    reset_url = origin + "/#reset_token=" + token
    message = EmailMessage()
    message["Subject"] = "Reset your SpendSense password"
    message["From"], message["To"] = sender, email
    message.set_content("A password reset was requested for your SpendSense account.\n\n"
                        "Open this link within 30 minutes to set a new password: " + reset_url +
                        "\n\nIf you did not request this, you can ignore this message.")
    context = ssl.create_default_context()
    if port == 465:
        with smtplib.SMTP_SSL(host, port, timeout=10, context=context) as client:
            if username:
                client.login(username, password)
            client.send_message(message)
    else:
        with smtplib.SMTP(host, port, timeout=10) as client:
            client.ehlo()
            client.starttls(context=context)
            client.ehlo()
            if username:
                client.login(username, password)
            client.send_message(message)
    return True


def send_email_verification(email: str, token: str) -> bool:
    host = os.getenv("SMTP_HOST", "").strip()
    sender = os.getenv("SMTP_FROM", "").strip()
    if not host or not sender:
        return False
    port = int(os.getenv("SMTP_PORT", "587"))
    username, password = os.getenv("SMTP_USERNAME", ""), os.getenv("SMTP_PASSWORD", "")
    origin = os.getenv("PUBLIC_ORIGIN", "http://localhost:5173").rstrip("/")
    message = EmailMessage()
    message["Subject"] = "Verify your SpendSense email"
    message["From"], message["To"] = sender, email
    message.set_content("Verify your SpendSense account within 24 hours using this link: " +
                        origin + "/#verify_token=" + token +
                        "\n\nIf you did not create this account, you can ignore this message.")
    context = ssl.create_default_context()
    if port == 465:
        with smtplib.SMTP_SSL(host, port, timeout=10, context=context) as client:
            if username:
                client.login(username, password)
            client.send_message(message)
    else:
        with smtplib.SMTP(host, port, timeout=10) as client:
            client.ehlo()
            client.starttls(context=context)
            client.ehlo()
            if username:
                client.login(username, password)
            client.send_message(message)
    return True


def deliver_email_verification(email: str, token: str) -> None:
    try:
        if send_email_verification(email, token):
            return
    except (OSError, smtplib.SMTPException, ValueError, UnicodeError) as error:
        logger.warning("Email verification delivery failed (%s); token invalidated.", type(error).__name__)
    else:
        logger.warning("Email verification was not delivered; token invalidated.")
    digest = hashlib.sha256(token.encode()).hexdigest()
    with Session() as session:
        session.query(AccountToken).filter(AccountToken.token_hash == digest).delete()
        session.commit()


@app.post("/api/auth/email-verification/request")
def request_email_verification(payload: EmailIn, request: Request, background_tasks: BackgroundTasks) -> dict[str, str]:
    validate_request_origin(request)
    if not os.getenv("SMTP_HOST", "").strip() or not os.getenv("SMTP_FROM", "").strip():
        raise HTTPException(503, "Email delivery is not configured. Set SMTP_HOST and SMTP_FROM to use email verification.")
    email = payload.email.strip().casefold()
    if re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email) and os.getenv("SMTP_HOST", "").strip() and os.getenv("SMTP_FROM", "").strip():
        with Session() as session:
            user = session.scalar(select(User).where(User.email == email))
            status = session.get(EmailVerification, user.id) if user else None
            if user and status and status.verified_at is None:
                now = datetime.now(timezone.utc)
                recent = session.scalar(select(AccountToken).where(
                    AccountToken.user_id == user.id,
                    AccountToken.purpose == "email_verification",
                    AccountToken.expires_at > now + timedelta(hours=23),
                ))
                if not recent:
                    session.query(AccountToken).filter(AccountToken.user_id == user.id,
                        AccountToken.purpose == "email_verification").delete(synchronize_session=False)
                    token = secrets.token_urlsafe(32)
                    session.add(AccountToken(user_id=user.id, purpose="email_verification",
                        token_hash=hashlib.sha256(token.encode()).hexdigest(),
                        expires_at=now + timedelta(hours=24)))
                    session.commit()
                    background_tasks.add_task(deliver_email_verification, email, token)
    return {"message": "If the address needs verification, instructions will be sent."}


@app.post("/api/auth/email-verification/confirm")
def confirm_email_verification(payload: AccountTokenIn, request: Request) -> dict[str, str]:
    validate_request_origin(request)
    token_hash = hashlib.sha256(payload.token.encode()).hexdigest()
    now = datetime.now(timezone.utc)
    with Session() as session:
        token = session.scalar(select(AccountToken).where(
            AccountToken.token_hash == token_hash,
            AccountToken.purpose == "email_verification",
            AccountToken.expires_at > now,
        ))
        if not token:
            raise HTTPException(400, "This verification link is invalid or has expired.")
        status = session.get(EmailVerification, token.user_id)
        if not status:
            raise HTTPException(400, "This verification link is invalid or has expired.")
        status.verified_at = now
        session.query(AccountToken).filter(AccountToken.user_id == token.user_id,
            AccountToken.purpose == "email_verification").delete(synchronize_session=False)
        session.commit()
    return {"message": "Email verified. You can now sign in."}


def deliver_password_reset_email(email: str, token: str) -> None:
    try:
        if send_password_reset_email(email, token):
            return
    except (OSError, smtplib.SMTPException, ValueError, UnicodeError) as error:
        logger.warning("Password reset email delivery failed (%s); token invalidated.", type(error).__name__)
    else:
        logger.warning("Password reset email was not delivered; token invalidated.")
    digest = hashlib.sha256(token.encode()).hexdigest()
    with Session() as session:
        session.query(AccountToken).filter(AccountToken.token_hash == digest).delete()
        session.commit()


@app.post("/api/auth/password-reset/request")
def request_password_reset(payload: EmailIn, request: Request, background_tasks: BackgroundTasks) -> dict[str, str]:
    validate_request_origin(request)
    email_delivery = bool(os.getenv("SMTP_HOST", "").strip() and os.getenv("SMTP_FROM", "").strip())
    local_fallback = not email_delivery and local_password_reset_fallback(request)
    if not email_delivery and not local_fallback:
        raise HTTPException(503, "Email delivery is not configured. Set SMTP_HOST and SMTP_FROM to use password recovery.")
    email = payload.email.strip().casefold()
    reset_url = None
    if re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
        with Session() as session:
            user = session.scalar(select(User).where(User.email == email))
            if user:
                now = datetime.now(timezone.utc)
                recent = session.scalar(select(AccountToken).where(
                    AccountToken.user_id == user.id,
                    AccountToken.purpose == "password_reset",
                    AccountToken.expires_at > now,
                ))
                if local_fallback or not recent:
                    session.query(AccountToken).filter(AccountToken.user_id == user.id,
                        AccountToken.purpose == "password_reset").delete(synchronize_session=False)
                    token = secrets.token_urlsafe(32)
                    session.add(AccountToken(user_id=user.id, purpose="password_reset",
                        token_hash=hashlib.sha256(token.encode()).hexdigest(),
                        expires_at=now + timedelta(minutes=30)))
                    session.commit()
                    if local_fallback:
                        reset_url = request.headers["origin"].rstrip("/") + "/#reset_token=" + token
                    else:
                        background_tasks.add_task(deliver_password_reset_email, email, token)
    if local_fallback:
        reset_url = reset_url or request.headers["origin"].rstrip("/") + "/#reset_token=" + secrets.token_urlsafe(32)
        return {"message": "If the address matches an account, a local password reset link is available below.",
                "reset_url": reset_url}
    return {"message": "If an account matches that address, password reset instructions will be sent."}


@app.post("/api/auth/password-reset/confirm")
def confirm_password_reset(payload: PasswordResetIn, request: Request) -> dict[str, str]:
    validate_request_origin(request)
    token_hash = hashlib.sha256(payload.token.encode()).hexdigest()
    now = datetime.now(timezone.utc)
    with Session() as session:
        reset = session.scalar(select(AccountToken).where(
            AccountToken.token_hash == token_hash,
            AccountToken.purpose == "password_reset",
            AccountToken.expires_at > now,
        ))
        if not reset:
            raise HTTPException(400, "This password reset link is invalid or has expired.")
        user = session.get(User, reset.user_id)
        if not user:
            session.delete(reset)
            session.commit()
            raise HTTPException(400, "This password reset link is invalid or has expired.")
        user.password_hash = password_digest(payload.password)
        session.query(LoginSession).filter(LoginSession.user_id == user.id).delete(synchronize_session=False)
        session.query(AccountToken).filter(AccountToken.user_id == user.id).delete(synchronize_session=False)
        session.commit()
    return {"message": "Your password was changed. Sign in with the new password."}


@app.post("/api/auth/password/change")
def change_password(payload: PasswordChangeIn, request: Request) -> dict[str, str]:
    validate_request_origin(request)
    with Session() as session:
        user = current_user(request, session)
        if not user:
            raise HTTPException(401, "Sign in to change your password.")
        if not password_matches(payload.current_password, user.password_hash):
            raise HTTPException(401, "Current password is incorrect.")
        if password_matches(payload.new_password, user.password_hash):
            raise HTTPException(400, "Choose a new password different from your current password.")
        user.password_hash = password_digest(payload.new_password)
        current_token = request.cookies.get("spendsense_session", "")
        current_hash = hashlib.sha256(current_token.encode()).hexdigest()
        sessions = session.scalars(select(LoginSession).where(LoginSession.user_id == user.id)).all()
        for login_session in sessions:
            if not hmac.compare_digest(login_session.token_hash, current_hash):
                session.delete(login_session)
        session.commit()
    return {"message": "Password changed. Other signed-in sessions were signed out."}


@app.post("/api/auth/register", status_code=201)
def register(payload: RegisterIn, response: Response, request: Request, background_tasks: BackgroundTasks) -> dict[str, Any]:
    validate_request_origin(request)
    name, email = payload.name.strip(), payload.email.strip().casefold()
    verification_required = os.getenv("EMAIL_VERIFICATION_REQUIRED", "false").lower() == "true"
    if verification_required and (not os.getenv("SMTP_HOST", "").strip() or not os.getenv("SMTP_FROM", "").strip()):
        raise HTTPException(503, "Email verification is enabled but email delivery is not configured.")
    if not name or not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
        raise HTTPException(422, "Enter a valid name and email address")
    with Session() as session:
        if session.scalar(select(User).where(User.email == email)):
            raise HTTPException(409, "An account with this email already exists")
        user = User(display_name=name, email=email, password_hash=password_digest(payload.password))
        session.add(user)
        session.flush()
        if verification_required:
            now = datetime.now(timezone.utc)
            token = secrets.token_urlsafe(32)
            session.add(EmailVerification(user_id=user.id, verified_at=None))
            session.add(AccountToken(user_id=user.id, purpose="email_verification",
                token_hash=hashlib.sha256(token.encode()).hexdigest(),
                expires_at=now + timedelta(hours=24)))
            session.commit()
            background_tasks.add_task(deliver_email_verification, email, token)
            return {"verification_required": True, "message": "Check your email for a verification link before signing in."}
        session.commit()
        session.refresh(user)
        set_login_cookie(response, session, user)
        session.commit()
        return profile(user)


@app.post("/api/auth/login")
def login(payload: LoginIn, response: Response, request: Request) -> dict[str, Any]:
    validate_request_origin(request)
    with Session() as session:
        user = session.scalar(select(User).where(User.email == payload.email.strip().casefold()))
        if not user or not password_matches(payload.password, user.password_hash):
            raise HTTPException(401, "Email or password is incorrect")
        verification = session.get(EmailVerification, user.id)
        if verification and verification.verified_at is None:
            raise HTTPException(403, "Verify your email before signing in. You can request a new verification link.")
        mfa = session.get(MFASettings, user.id)
        if mfa and mfa.enabled:
            now = datetime.now(timezone.utc)
            session.query(AccountToken).filter(AccountToken.user_id == user.id,
                AccountToken.purpose == "login_mfa").delete(synchronize_session=False)
            challenge = secrets.token_urlsafe(32)
            session.add(AccountToken(user_id=user.id, purpose="login_mfa",
                token_hash=hashlib.sha256(challenge.encode()).hexdigest(),
                expires_at=now + timedelta(minutes=5)))
            session.commit()
            return {"mfa_required": True, "challenge": challenge}
        set_login_cookie(response, session, user)
        session.commit()
        return profile(user)


@app.get("/api/auth/me")
def whoami(request: Request) -> dict[str, Any]:
    with Session() as session:
        user = current_user(request, session)
        if not user:
            raise HTTPException(401, "Sign in to continue")
        return profile(user)


@app.post("/api/auth/logout", status_code=204)
def logout(request: Request, response: Response) -> Response:
    validate_request_origin(request)
    token = request.cookies.get("spendsense_session")
    if token:
        digest = hashlib.sha256(token.encode()).hexdigest()
        with Session() as session:
            login = session.scalar(select(LoginSession).where(LoginSession.token_hash == digest))
            if login:
                session.delete(login)
                session.commit()
    response.delete_cookie("spendsense_session", path="/api", httponly=True,
        secure=os.getenv("COOKIE_SECURE", "false").lower() == "true", samesite="strict")
    response.status_code = 204
    return response


@app.get("/api/auth/sessions")
def list_sessions(request: Request) -> list[dict[str, Any]]:
    with Session() as session:
        user = current_user(request, session)
        if not user:
            raise HTTPException(401, "Sign in to continue")
        token = request.cookies.get("spendsense_session", "")
        current_hash = hashlib.sha256(token.encode()).hexdigest()
        rows = session.scalars(select(LoginSession).where(
            LoginSession.user_id == user.id,
            LoginSession.expires_at > datetime.now(timezone.utc),
        ).order_by(LoginSession.expires_at)).all()
        return [{"current": hmac.compare_digest(row.token_hash, current_hash),
                 "expires_at": row.expires_at.isoformat()} for row in rows]


@app.post("/api/auth/sessions/revoke-others")
def revoke_other_sessions(request: Request) -> dict[str, int]:
    validate_request_origin(request)
    with Session() as session:
        user = current_user(request, session)
        if not user:
            raise HTTPException(401, "Sign in to continue")
        token = request.cookies.get("spendsense_session", "")
        current_hash = hashlib.sha256(token.encode()).hexdigest()
        rows = session.scalars(select(LoginSession).where(LoginSession.user_id == user.id)).all()
        revoked = 0
        for row in rows:
            if not hmac.compare_digest(row.token_hash, current_hash):
                session.delete(row)
                revoked += 1
        session.commit()
        return {"revoked": revoked}


@app.get("/api/auth/mfa/status")
def mfa_status(request: Request) -> dict[str, bool]:
    with Session() as session:
        user = current_user(request, session)
        if not user:
            raise HTTPException(401, "Sign in to continue")
        settings = session.get(MFASettings, user.id)
        return {"enabled": bool(settings and settings.enabled)}


@app.post("/api/auth/mfa/setup")
def mfa_setup(request: Request) -> dict[str, str]:
    validate_request_origin(request)
    with Session() as session:
        user = current_user(request, session)
        if not user:
            raise HTTPException(401, "Sign in to continue")
        settings = session.get(MFASettings, user.id)
        if settings and settings.enabled:
            raise HTTPException(409, "Authenticator MFA is already enabled.")
        fernet = _fernet()
        secret = base64.b32encode(secrets.token_bytes(20)).decode("ascii").rstrip("=")
        if not settings:
            settings = MFASettings(user_id=user.id, secret_ciphertext=fernet.encrypt(secret.encode()).decode(), enabled=False)
            session.add(settings)
        else:
            settings.secret_ciphertext = fernet.encrypt(secret.encode()).decode()
        session.commit()
        label = quote(user.email, safe="")
        uri = f"otpauth://totp/{quote('SpendSense:' + user.email, safe='')}?secret={secret}&issuer=SpendSense&algorithm=SHA1&digits=6&period=30"
        try:
            import qrcode
            image = qrcode.make(uri)
            output = io.BytesIO()
            image.save(output, format="PNG")
        except ImportError:
            raise HTTPException(503, "QR setup requires the qrcode package. Install the project requirements and restart the API.") from None
        qr = base64.b64encode(output.getvalue()).decode("ascii")
        return {"secret": secret, "qr_data_url": "data:image/png;base64," + qr, "account": label}


@app.post("/api/auth/mfa/enable")
def mfa_enable(payload: MFACodeIn, request: Request) -> dict[str, Any]:
    validate_request_origin(request)
    with Session() as session:
        user = current_user(request, session)
        if not user:
            raise HTTPException(401, "Sign in to continue")
        settings = session.get(MFASettings, user.id)
        if not settings or settings.enabled:
            raise HTTPException(409, "Start authenticator setup before enabling MFA.")
        try:
            secret = _fernet().decrypt(settings.secret_ciphertext.encode()).decode("ascii")
        except Exception:
            raise HTTPException(503, "Could not read the configured MFA secret.") from None
        if not _verify_totp(secret, payload.code):
            raise HTTPException(400, "That authenticator code is not valid. Try the current six-digit code.")
        codes, hashes = _new_recovery_codes()
        settings.recovery_hashes = json.dumps(hashes)
        settings.enabled = True
        session.commit()
        return {"enabled": True, "recovery_codes": codes}


@app.post("/api/auth/mfa/disable")
def mfa_disable(payload: MFADisableIn, request: Request) -> dict[str, bool]:
    validate_request_origin(request)
    with Session() as session:
        user = current_user(request, session)
        if not user:
            raise HTTPException(401, "Sign in to continue")
        if not password_matches(payload.password, user.password_hash):
            raise HTTPException(401, "Password is incorrect.")
        settings = session.get(MFASettings, user.id)
        if not settings or not settings.enabled or not _verify_mfa_code(settings, payload.code):
            raise HTTPException(400, "Authenticator or recovery code is not valid.")
        settings.enabled = False
        settings.secret_ciphertext = ""
        settings.recovery_hashes = "[]"
        token = request.cookies.get("spendsense_session", "")
        current_hash = hashlib.sha256(token.encode()).hexdigest()
        sessions = session.scalars(select(LoginSession).where(LoginSession.user_id == user.id)).all()
        for login_session in sessions:
            if not hmac.compare_digest(login_session.token_hash, current_hash):
                session.delete(login_session)
        session.commit()
        return {"enabled": False}


@app.post("/api/auth/mfa/complete")
def mfa_complete(payload: MFAChallengeIn, request: Request, response: Response) -> dict[str, Any]:
    validate_request_origin(request)
    digest = hashlib.sha256(payload.challenge.encode()).hexdigest()
    now = datetime.now(timezone.utc)
    with Session() as session:
        challenge = session.scalar(select(AccountToken).where(AccountToken.token_hash == digest,
            AccountToken.purpose == "login_mfa", AccountToken.expires_at > now))
        if not challenge:
            raise HTTPException(401, "This sign-in challenge is invalid or has expired. Sign in again.")
        user = session.get(User, challenge.user_id)
        settings = session.get(MFASettings, challenge.user_id)
        if not user or not settings or not settings.enabled or not _verify_mfa_code(settings, payload.code):
            raise HTTPException(401, "Authenticator or recovery code is not valid.")
        session.delete(challenge)
        set_login_cookie(response, session, user)
        session.commit()
        return profile(user)


@app.get("/api/health")
def health() -> dict[str, str]:
    return {"status": "ok", "storage": "postgresql" if engine.dialect.name == "postgresql" else "sqlite"}


@app.get("/api/transactions")
def list_transactions(limit: int = 1000) -> list[dict[str, Any]]:
    with Session() as session:
        rows = session.scalars(select(Transaction).order_by(Transaction.posted_at.desc(), Transaction.id.desc()).limit(min(max(limit, 1), 5000))).all()
        return [to_dict(row) for row in rows]


@app.post("/api/transactions", status_code=201)
def add_transaction(payload: TransactionIn) -> dict[str, Any]:
    if payload.category and payload.category not in VALID_CATEGORIES:
        raise HTTPException(422, "Unknown category")
    merchant = payload.merchant.strip()
    if not merchant:
        raise HTTPException(422, "Merchant cannot be empty")
    category = payload.category or rule_category(merchant)
    with Session() as session:
        row = Transaction(posted_at=payload.posted_at, merchant=merchant, amount=payload.amount,
                          category=category, location=payload.location.strip(), method=payload.method.strip() or "card")
        session.add(row)
        session.commit()
        session.refresh(row)
        return to_dict(row)


@app.post("/api/import")
async def import_csv(file: UploadFile = File(...)) -> dict[str, Any]:
    if not file.filename or not file.filename.lower().endswith(".csv"):
        raise HTTPException(415, "Upload a CSV file")
    raw = await file.read(8 * 1024 * 1024 + 1)
    if len(raw) > 8 * 1024 * 1024:
        raise HTTPException(413, "CSV must be smaller than 8 MB")
    try:
        frame = pd.read_csv(io.BytesIO(raw), sep=None, engine="python", encoding="utf-8-sig")
    except Exception as exc:
        raise HTTPException(400, "Could not parse the CSV file") from exc
    frame.columns = [str(column).strip().casefold() for column in frame.columns]
    def column(*aliases: str) -> str | None:
        return next((c for c in frame.columns if any(alias in c for alias in aliases)), None)
    date_col, merchant_col, amount_col = column("date", "posted"), column("merchant", "description", "payee", "name", "narration"), column("amount", "debit", "value")
    if not all((date_col, merchant_col, amount_col)):
        raise HTTPException(422, "CSV needs date, description or merchant, and amount columns")
    parsed_dates = pd.to_datetime(frame[date_col], errors="coerce", dayfirst=True)
    amounts = pd.to_numeric(frame[amount_col].map(parse_amount), errors="coerce")
    merchants = frame[merchant_col].fillna("").astype(str).str.strip()
    valid = parsed_dates.notna() & amounts.gt(0) & merchants.ne("")
    if not valid.any():
        raise HTTPException(422, "No valid transactions found")
    category_col, location_col, method_col = column("category"), column("location", "place"), column("method", "type")
    records = []
    with Session() as session:
        for idx in frame.index[valid]:
            merchant = merchants.loc[idx]
            explicit = str(frame.loc[idx, category_col]).strip() if category_col and pd.notna(frame.loc[idx, category_col]) else ""
            category = explicit if explicit in VALID_CATEGORIES else rule_category(merchant)
            records.append(Transaction(posted_at=parsed_dates.loc[idx].date(), merchant=merchant,
                                       amount=float(amounts.loc[idx]), category=category,
                                       location=str(frame.loc[idx, location_col]).strip() if location_col and pd.notna(frame.loc[idx, location_col]) else "",
                                       method=str(frame.loc[idx, method_col]).strip() if method_col and pd.notna(frame.loc[idx, method_col]) else "card"))
        session.add_all(records)
        session.commit()
        return {"imported": len(records), "skipped": int(len(frame) - len(records)), "transactions": [to_dict(row) for row in records]}


@app.post("/api/categorize")
def categorize(payload: list[MerchantIn]) -> list[dict[str, Any]]:
    if len(payload) > 5000:
        raise HTTPException(413, "Classify at most 5000 transactions at a time")
    descriptions = [item.merchant.strip() for item in payload]
    with Session() as session:
        labeled = session.scalars(select(Transaction).where(Transaction.category.in_(VALID_CATEGORIES))).all()
        training_texts = [row.merchant for row in labeled]
        labels = [row.category for row in labeled]
    return classify_rows(training_texts, labels, descriptions)


@app.get("/api/summary")
def summary(month: str | None = None) -> dict[str, Any]:
    try:
        start = datetime.strptime(month, "%Y-%m").date().replace(day=1) if month else date.today().replace(day=1)
    except ValueError as exc:
        raise HTTPException(422, "Month must use YYYY-MM format") from exc
    next_month = date(start.year + (start.month == 12), start.month % 12 + 1, 1)
    with Session() as session:
        rows = session.scalars(select(Transaction).where(Transaction.posted_at >= start, Transaction.posted_at < next_month)).all()
    total = sum(row.amount for row in rows)
    by_category: dict[str, float] = {}
    for row in rows:
        by_category[row.category] = by_category.get(row.category, 0) + row.amount
    today = date.today()
    days_elapsed = max(1, min(today.day, (next_month - start).days)) if start.year == today.year and start.month == today.month else (next_month - start).days
    forecast = round(total / days_elapsed * (next_month - start).days, 2)
    return {"month": start.strftime("%Y-%m"), "transaction_count": len(rows), "total": round(total, 2),
            "by_category": by_category, "daily_average": round(total / days_elapsed, 2), "forecast": forecast}


@app.get("/api/alerts")
def unusual_transactions(month: str | None = None) -> list[dict[str, Any]]:
    try:
        start = datetime.strptime(month, "%Y-%m").date().replace(day=1) if month else date.today().replace(day=1)
    except ValueError as exc:
        raise HTTPException(422, "Month must use YYYY-MM format") from exc
    next_month = date(start.year + (start.month == 12), start.month % 12 + 1, 1)
    with Session() as session:
        history = session.scalars(select(Transaction).where(Transaction.posted_at < start).order_by(Transaction.posted_at.desc()).limit(1000)).all()
        current = session.scalars(select(Transaction).where(Transaction.posted_at >= start, Transaction.posted_at < next_month)).all()
    amounts = [row.amount for row in history]
    if len(amounts) < 8:
        threshold = max(5000.0, (sum(amounts) / len(amounts) * 2.5) if amounts else 5000.0)
    else:
        series = pd.Series(amounts)
        q1, q3 = series.quantile(.25), series.quantile(.75)
        threshold = max(5000.0, float(q3 + 2.5 * (q3 - q1)))
    return [{**to_dict(row), "reason": f"Higher than your usual transaction range (₹{threshold:,.0f})"}
            for row in current if row.amount > threshold]


@app.post("/api/rules")
def apply_rule(payload: RuleIn) -> dict[str, Any]:
    if payload.category not in VALID_CATEGORIES:
        raise HTTPException(422, "Unknown category")
    needle = payload.merchant.strip().casefold()
    if not needle:
        raise HTTPException(422, "Merchant rule cannot be empty")
    with Session() as session:
        rows = session.scalars(select(Transaction)).all()
        matched = [row for row in rows if needle in row.merchant.casefold()]
        for row in matched:
            row.category = payload.category
        session.commit()
    return {"merchant_contains": payload.merchant.strip(), "category": payload.category, "updated": len(matched)}


@app.delete("/api/transactions")
def clear_transactions() -> dict[str, int]:
    with Session() as session:
        count = len(session.scalars(select(Transaction)).all())
        session.query(Transaction).delete()
        session.commit()
    return {"deleted": count}
