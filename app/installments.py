"""Installment purchases kept as bills: Revolut Pay Later (3 payments, 30 days
apart, the first on the purchase day) and Brazilian credit card (N monthly
installments). Pure date/amount maths plus a helper to read progress."""

from __future__ import annotations

import calendar
from datetime import date, timedelta
from decimal import Decimal

import psycopg

PAYLATER_INSTALLMENTS = 3
PAYLATER_DAYS = 30


def add_months(d: date, months: int) -> date:
    y, m = divmod(d.month - 1 + months, 12)
    year, month = d.year + y, m + 1
    return date(year, month, min(d.day, calendar.monthrange(year, month)[1]))


def split_amount(total: float, n: int) -> float:
    """Regular installment, rounded down to the cent; the last one takes the rest."""
    return int(round(total * 100) // n) / 100


def installment_amount(bill: dict, k: int) -> float:
    per = float(bill["amount"])
    total = bill.get("purchase_total")
    if k == bill["installments"] and total is not None:
        return round(float(total) - per * (bill["installments"] - 1), 2)
    return per


def due_date(bill: dict, k: int) -> date:
    """Due date of installment k (1-based)."""
    steps = k - bill["installments_before"] - 1
    start = bill["next_due_start"]
    if bill["pay_method"] == "paylater":
        return start + timedelta(days=PAYLATER_DAYS * steps)
    return add_months(start, steps)


def paid_count(conn: psycopg.Connection, bill: dict) -> int:
    """Installments paid so far (a 50/50 split counts once)."""
    row = conn.execute(
        "SELECT COUNT(*) AS n FROM transactions WHERE fixed_expense_id = %s AND split_of IS NULL",
        (bill["id"],),
    ).fetchone()
    return bill["installments_before"] + row["n"]


def progress(conn: psycopg.Connection, bill: dict) -> dict:
    if bill.get("pay_method", "recurring") == "recurring" or not bill.get("installments"):
        return {}
    paid = paid_count(conn, bill)
    n = bill["installments"]
    nxt = paid + 1 if paid < n else None
    return {
        "paid_count": paid,
        "next_no": nxt,
        "next_due": due_date(bill, nxt) if nxt else None,
        "next_amount": installment_amount(bill, nxt) if nxt else None,
        "remaining_amount": round(sum(installment_amount(bill, k) for k in range(paid + 1, n + 1)), 2),
    }


def as_floats(row: dict) -> dict:
    return {k: float(v) if isinstance(v, Decimal) else v for k, v in row.items()}
