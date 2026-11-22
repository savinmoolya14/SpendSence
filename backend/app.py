"""Local-first transaction API with optional PostgreSQL via DATABASE_URL."""
from __future__ import annotations

import csv
import io
import os
import re
from contextlib import asynccontextmanager
from datetime import date, datetime
from typing import Any

import pandas as pd
from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field
from sqlalchemy import Date, Float, Integer, String, create_engine, select
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, sessionmaker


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
    Base.metadata.create_all(engine)
    yield


app = FastAPI(title="SpendSense API", version="1.0.0", description="Local-first transaction analysis API", lifespan=lifespan)
app.add_middleware(CORSMiddleware, allow_origins=os.getenv("CORS_ORIGINS", "http://localhost:5173").split(","), allow_methods=["GET", "POST", "DELETE"], allow_headers=["*"])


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
