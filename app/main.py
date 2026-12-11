import logging
from contextlib import asynccontextmanager
from datetime import date, timedelta
from pathlib import Path
from typing import Annotated

import psycopg
from fastapi import Depends, FastAPI, File, HTTPException, Query, Response, UploadFile
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app import envelopes as env
from app import finance
from app import repository as repo
from app.auth import COOKIE_NAME, MAX_AGE, check_password, make_token, require_session
from app.config import get_settings
from app.db import get_conn, init_schema
from app.normalize import CATEGORIES
from app.ocr import GeminiReceiptReader, OcrError, ReceiptReader
from app.schemas import (
    AccountIn,
    AllocationIn,
    EnvelopeIn,
    PayBillIn,
    SpendIn,
    ConfirmReceipt,
    FixedExpenseIn,
    GoalIn,
    IncomeIn,
    LoginRequest,
    ReceiptDraft,
    SavingsEntryIn,
)

STATIC_DIR = Path(__file__).resolve().parent.parent / "static"
ALLOWED_IMAGES = {"image/jpeg", "image/png", "image/webp", "image/heic", "image/heif"}
MONTH_PATTERN = r"^\d{4}-(0[1-9]|1[0-2])$"

logger = logging.getLogger("uvicorn.error")


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_schema()
    yield


app = FastAPI(title="Household Spend Tracker", lifespan=lifespan)

Conn = Annotated[psycopg.Connection, Depends(get_conn)]
Auth = Depends(require_session)


def get_reader() -> ReceiptReader:
    s = get_settings()
    try:
        fallbacks = [m.strip() for m in s.gemini_fallback_models.split(",") if m.strip()]
        return GeminiReceiptReader(s.gemini_api_key, s.gemini_model, fallbacks)
    except OcrError as exc:
        raise HTTPException(503, str(exc)) from exc


def this_month() -> str:
    return date.today().strftime("%Y-%m")


# ---------- auth ----------


@app.post("/api/login")
def login(body: LoginRequest, response: Response):
    if not check_password(body.password):
        raise HTTPException(401, "Wrong password")
    response.set_cookie(
        COOKIE_NAME, make_token(), max_age=MAX_AGE, httponly=True,
        samesite="lax", secure=get_settings().cookie_secure,
    )
    return {"ok": True}


@app.post("/api/logout")
def logout(response: Response):
    response.delete_cookie(COOKIE_NAME)
    return {"ok": True}


@app.get("/api/config", dependencies=[Auth])
def config(conn: Conn):
    return {
        "members": get_settings().members,
        "categories": CATEGORIES,
        "stores": repo.store_names(conn),
        "products": repo.list_products(conn),
        "accounts": finance.list_accounts(conn),
        "fixed_categories": finance.FIXED_CATEGORIES,
        "income_sources": finance.income_sources(conn),
    }


# ---------- receipts ----------


@app.post("/api/receipts/scan", response_model=ReceiptDraft, dependencies=[Auth])
async def scan_receipt(
    conn: Conn,
    image: UploadFile = File(...),
    reader: ReceiptReader = Depends(get_reader),
):
    if image.content_type not in ALLOWED_IMAGES:
        raise HTTPException(415, "Send a photo (JPEG, PNG, WEBP or HEIC)")
    data = await image.read()
    if len(data) > get_settings().max_upload_mb * 1024 * 1024:
        raise HTTPException(413, "Photo is too large")

    known = [p["name"] for p in repo.list_products(conn)]
    try:
        extracted = reader.read(data, image.content_type, known)
    except OcrError as exc:
        logger.warning("Receipt reading failed: %s", exc.__cause__ or exc)
        raise HTTPException(502, str(exc)) from exc
    if not extracted.items:
        raise HTTPException(422, "No items found on this photo")

    s = get_settings()
    return repo.build_draft(conn, extracted, s.alias_match_threshold, s.product_match_threshold)


@app.post("/api/receipts", status_code=201, dependencies=[Auth])
def create_receipt(body: ConfirmReceipt, conn: Conn):
    if body.paid_by not in get_settings().members:
        raise HTTPException(422, "Unknown household member")
    receipt_id = repo.save_receipt(conn, body)
    env.record_receipt(conn, receipt_id, body.store.strip(), body.purchased_on, body.total, body.paid_by)
    return {"id": receipt_id}


@app.get("/api/receipts", dependencies=[Auth])
def get_receipts(conn: Conn, month: str = Query(default_factory=this_month, pattern=MONTH_PATTERN)):
    return repo.list_receipts(conn, month)


@app.delete("/api/receipts/{receipt_id}", dependencies=[Auth])
def remove_receipt(receipt_id: int, conn: Conn):
    if not repo.delete_receipt(conn, receipt_id):
        raise HTTPException(404, "Receipt not found")
    return {"ok": True}


@app.get("/api/summary", dependencies=[Auth])
def get_summary(conn: Conn, month: str = Query(default_factory=this_month, pattern=MONTH_PATTERN)):
    return repo.summary(conn, month)


# ---------- money: accounts, income, fixed bills, goals ----------


def _check_account(conn: psycopg.Connection, account_id: int | None) -> None:
    if account_id is not None and finance.account_currency(conn, account_id) is None:
        raise HTTPException(422, "Unknown account")


def _check_envelope(conn: psycopg.Connection, envelope_id: int | None) -> None:
    if envelope_id is not None and env.get_envelope(conn, envelope_id) is None:
        raise HTTPException(422, "Unknown envelope")


@app.get("/api/accounts", dependencies=[Auth])
def get_accounts(conn: Conn):
    return finance.list_accounts(conn)


@app.post("/api/accounts", status_code=201, dependencies=[Auth])
def create_account(body: AccountIn, conn: Conn):
    return {"id": finance.create_account(conn, body)}


@app.get("/api/incomes", dependencies=[Auth])
def get_incomes(conn: Conn, month: str = Query(default_factory=this_month, pattern=MONTH_PATTERN)):
    return finance.list_incomes(conn, month)


@app.post("/api/incomes", status_code=201, dependencies=[Auth])
def create_income(body: IncomeIn, conn: Conn):
    if body.person not in get_settings().members:
        raise HTTPException(422, "Unknown household member")
    _check_account(conn, body.account_id)
    return {"id": finance.create_income(conn, body)}


@app.delete("/api/incomes/{income_id}", dependencies=[Auth])
def remove_income(income_id: int, conn: Conn):
    if not finance.delete_income(conn, income_id):
        raise HTTPException(404, "Income not found")
    return {"ok": True}


@app.get("/api/fixed-expenses", dependencies=[Auth])
def get_fixed(conn: Conn):
    return finance.list_fixed(conn)


@app.post("/api/fixed-expenses", status_code=201, dependencies=[Auth])
def create_fixed(body: FixedExpenseIn, conn: Conn):
    _check_account(conn, body.account_id)
    _check_envelope(conn, body.envelope_id)
    try:
        return {"id": finance.create_fixed(conn, body)}
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@app.put("/api/fixed-expenses/{fixed_id}", dependencies=[Auth])
def update_fixed(fixed_id: int, body: FixedExpenseIn, conn: Conn):
    _check_account(conn, body.account_id)
    _check_envelope(conn, body.envelope_id)
    if not finance.update_fixed(conn, fixed_id, body):
        raise HTTPException(404, "Bill not found")
    return {"ok": True}


@app.delete("/api/fixed-expenses/{fixed_id}", dependencies=[Auth])
def remove_fixed(fixed_id: int, conn: Conn):
    if not finance.delete_fixed(conn, fixed_id):
        raise HTTPException(404, "Bill not found")
    return {"ok": True}


@app.get("/api/goals", dependencies=[Auth])
def get_goals(conn: Conn):
    return finance.list_goals(conn)


@app.post("/api/goals", status_code=201, dependencies=[Auth])
def create_goal(body: GoalIn, conn: Conn):
    _check_account(conn, body.account_id)
    return {"id": finance.create_goal(conn, body)}


@app.delete("/api/goals/{goal_id}", dependencies=[Auth])
def remove_goal(goal_id: int, conn: Conn):
    if not finance.delete_goal(conn, goal_id):
        raise HTTPException(404, "Goal not found")
    return {"ok": True}


@app.get("/api/goals/{goal_id}/entries", dependencies=[Auth])
def get_goal_entries(goal_id: int, conn: Conn):
    if finance.goal_currency(conn, goal_id) is None:
        raise HTTPException(404, "Goal not found")
    return finance.list_entries(conn, goal_id)


@app.post("/api/goals/{goal_id}/entries", status_code=201, dependencies=[Auth])
def add_goal_entry(goal_id: int, body: SavingsEntryIn, conn: Conn):
    currency = finance.goal_currency(conn, goal_id)
    if currency is None:
        raise HTTPException(404, "Goal not found")
    if round(body.amount, 2) == 0:
        raise HTTPException(422, "Amount can't be zero")
    if body.amount_eur_sent and currency != "BRL":
        raise HTTPException(422, "Euros sent only applies to BRL goals")
    return {"id": finance.add_entry(conn, goal_id, currency, body)}


@app.delete("/api/savings-entries/{entry_id}", dependencies=[Auth])
def remove_goal_entry(entry_id: int, conn: Conn):
    if not finance.delete_entry(conn, entry_id):
        raise HTTPException(404, "Entry not found")
    return {"ok": True}


@app.get("/api/money/summary", dependencies=[Auth])
def get_money_summary(conn: Conn, month: str = Query(default_factory=this_month, pattern=MONTH_PATTERN)):
    return finance.money_summary(conn, month)


# ---------- envelopes (weekly budget, Friday to Thursday) ----------


@app.get("/api/envelopes", dependencies=[Auth])
def get_envelopes(conn: Conn, on: date | None = None):
    on = on or date.today()
    start, end = env.week_bounds(on)
    return {"week_start": start, "week_end": end - timedelta(days=1), "envelopes": env.list_envelopes(conn, on)}


@app.get("/api/envelopes/suggested", dependencies=[Auth])
def get_suggested_envelopes(conn: Conn):
    return env.suggested_envelopes(conn)


@app.post("/api/envelopes/setup", dependencies=[Auth])
def setup_envelopes(conn: Conn):
    return {"created": env.setup_defaults(conn)}


@app.post("/api/envelopes", status_code=201, dependencies=[Auth])
def create_envelope(body: EnvelopeIn, conn: Conn):
    return {"id": env.create_envelope(conn, body)}


@app.put("/api/envelopes/{envelope_id}", dependencies=[Auth])
def update_envelope(envelope_id: int, body: EnvelopeIn, conn: Conn):
    if not env.update_envelope(conn, envelope_id, body):
        raise HTTPException(404, "Envelope not found")
    return {"ok": True}


@app.delete("/api/envelopes/{envelope_id}", dependencies=[Auth])
def remove_envelope(envelope_id: int, conn: Conn):
    if not env.archive_envelope(conn, envelope_id):
        raise HTTPException(404, "Envelope not found")
    return {"ok": True}


@app.get("/api/week", dependencies=[Auth])
def get_week(conn: Conn, person: str, on: date | None = None):
    if person not in get_settings().members:
        raise HTTPException(422, "Unknown household member")
    return env.week_status(conn, person, on or date.today())


@app.post("/api/allocations", status_code=201, dependencies=[Auth])
def create_allocations(body: AllocationIn, conn: Conn):
    try:
        return {"ids": env.allocate(conn, body)}
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@app.delete("/api/allocations/{allocation_id}", dependencies=[Auth])
def remove_allocation(allocation_id: int, conn: Conn):
    if not env.delete_allocation(conn, allocation_id):
        raise HTTPException(404, "Not found")
    return {"ok": True}


@app.get("/api/spending", dependencies=[Auth])
def get_spending(conn: Conn, on: date | None = None):
    return env.list_spending(conn, on or date.today())


@app.post("/api/spending", status_code=201, dependencies=[Auth])
def create_spending(body: SpendIn, conn: Conn):
    try:
        return {"id": env.spend(conn, body)}
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@app.delete("/api/spending/{transaction_id}", dependencies=[Auth])
def remove_spending(transaction_id: int, conn: Conn):
    if not env.delete_spending(conn, transaction_id):
        raise HTTPException(404, "Not found (receipt lines are removed with the receipt)")
    return {"ok": True}


@app.post("/api/fixed-expenses/{fixed_id}/pay", status_code=201, dependencies=[Auth])
def pay_fixed(fixed_id: int, body: PayBillIn, conn: Conn):
    try:
        tx = env.pay_bill(conn, fixed_id, body)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    if tx is None:
        raise HTTPException(404, "Bill not found")
    return {"id": tx}


@app.get("/healthz")
def healthz():
    return {"ok": True}


# ---------- front-end ----------

app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


@app.get("/", include_in_schema=False)
def index():
    return FileResponse(STATIC_DIR / "index.html")
