"""Household finances: accounts, income, fixed bills, savings goals and the
monthly money summary (income − spending − savings = what is left)."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import psycopg

from app import installments as inst
from app.repository import month_bounds
from app.schemas import AccountIn, FixedExpenseIn, GoalIn, IncomeIn, SavingsEntryIn

# Starting point for the plan: 50% essentials, 30% everything else, 20% savings.
SPLIT_TARGETS = {"needs": 0.50, "wants": 0.30, "savings": 0.20}
FIXED_CATEGORIES = [
    "Rent", "Utilities", "Phone & Internet", "Transport", "Insurance",
    "Subscriptions", "Health", "Education", "Gym", "Other",
]


def _num(value) -> float:
    return float(value or 0)


def _row_floats(row: dict) -> dict:
    return {k: float(v) if isinstance(v, Decimal) else v for k, v in row.items()}


# ---------- accounts ----------


def list_accounts(conn: psycopg.Connection) -> list[dict]:
    return conn.execute(
        "SELECT id, name, owner, country, currency, kind FROM accounts WHERE active ORDER BY owner, name"
    ).fetchall()


def create_account(conn: psycopg.Connection, a: AccountIn) -> int:
    return conn.execute(
        "INSERT INTO accounts (name, owner, country, currency, kind) VALUES (%s, %s, %s, %s, %s) RETURNING id",
        (a.name.strip(), a.owner, a.country, a.currency, a.kind),
    ).fetchone()["id"]


def account_currency(conn: psycopg.Connection, account_id: int) -> str | None:
    row = conn.execute("SELECT currency FROM accounts WHERE id = %s", (account_id,)).fetchone()
    return row["currency"] if row else None


# ---------- income ----------


def list_incomes(conn: psycopg.Connection, month: str) -> list[dict]:
    start, end = month_bounds(month)
    rows = conn.execute(
        """SELECT i.id, i.person, i.source, i.amount, i.currency, i.received_on, a.name AS account
           FROM incomes i LEFT JOIN accounts a ON a.id = i.account_id
           WHERE i.received_on >= %s AND i.received_on < %s
           ORDER BY i.received_on DESC, i.id DESC""",
        (start, end),
    ).fetchall()
    return [_row_floats(r) for r in rows]


def income_sources(conn: psycopg.Connection) -> list[dict]:
    """Sources used before, per person (for autocomplete)."""
    return conn.execute(
        "SELECT person, source, MAX(received_on) AS last FROM incomes GROUP BY 1, 2 ORDER BY 3 DESC"
    ).fetchall()


def create_income(conn: psycopg.Connection, i: IncomeIn) -> int:
    return conn.execute(
        """INSERT INTO incomes (person, source, amount, currency, received_on, account_id)
           VALUES (%s, %s, %s, %s, %s, %s) RETURNING id""",
        (i.person, i.source.strip(), round(i.amount, 2), i.currency, i.received_on, i.account_id),
    ).fetchone()["id"]


def delete_income(conn: psycopg.Connection, income_id: int) -> bool:
    return conn.execute("DELETE FROM incomes WHERE id = %s", (income_id,)).rowcount > 0


# ---------- fixed bills ----------


def list_fixed(conn: psycopg.Connection) -> list[dict]:
    """Recurring bills plus installment purchases that still have payments left."""
    rows = conn.execute(
        """SELECT f.id, f.name, f.category, f.amount, f.currency, f.due_day, f.active,
                  f.account_id, a.name AS account, f.owner, f.envelope_id, e.name AS envelope,
                  f.pay_method, f.installments, f.installments_before, f.purchase_total, f.next_due_start,
                  (SELECT max(t.occurred_on) FROM transactions t
                    WHERE t.fixed_expense_id = f.id
                      AND date_trunc('month', t.occurred_on) = date_trunc('month', CURRENT_DATE)) AS paid_on
           FROM fixed_expenses f
           LEFT JOIN accounts a ON a.id = f.account_id
           LEFT JOIN envelopes e ON e.id = f.envelope_id
           WHERE f.finished_on IS NULL
           ORDER BY f.active DESC, f.due_day NULLS LAST, f.name"""
    ).fetchall()
    out = []
    for r in rows:
        r = _row_floats(r)
        r.update(inst.progress(conn, r))
        out.append(r)
    return out


def create_fixed(conn: psycopg.Connection, f: FixedExpenseIn) -> int:
    if f.pay_method == "recurring":
        return conn.execute(
            """INSERT INTO fixed_expenses (name, category, amount, currency, due_day, account_id, active, owner, envelope_id)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id""",
            (f.name.strip(), f.category, round(f.amount, 2), f.currency, f.due_day, f.account_id, f.active,
             f.owner, f.envelope_id),
        ).fetchone()["id"]

    # Installment purchase
    if f.pay_method == "paylater":
        n, before = inst.PAYLATER_INSTALLMENTS, 0
    else:
        if not f.installments:
            raise ValueError("How many installments?")
        n, before = f.installments, f.installments_before
    if before >= n:
        raise ValueError("All installments are already paid")
    total = f.purchase_total or (round(f.amount * n, 2) if f.amount else None)
    if not total:
        raise ValueError("Enter the purchase total")
    per = inst.split_amount(total, n)
    start = f.first_due or date.today()

    bill_id = conn.execute(
        """INSERT INTO fixed_expenses (name, category, amount, currency, due_day, account_id, active, owner,
                                       envelope_id, pay_method, installments, installments_before,
                                       purchase_total, next_due_start)
           VALUES (%s, %s, %s, %s, %s, %s, TRUE, %s, %s, %s, %s, %s, %s, %s) RETURNING id""",
        (f.name.strip(), f.category, per, f.currency, start.day, f.account_id, f.owner, f.envelope_id,
         f.pay_method, n, before, round(total, 2), start),
    ).fetchone()["id"]

    if f.pay_method == "paylater":
        # The first Pay Later payment leaves on the purchase day.
        from app.envelopes import pay_bill
        from app.schemas import PayBillIn

        payer = f.first_paid_by or (f.owner if f.owner != "Conjunta" else "Split")
        pay_bill(conn, bill_id, PayBillIn(paid_on=start, paid_by=payer))
    return bill_id


def update_fixed(conn: psycopg.Connection, fixed_id: int, f: FixedExpenseIn) -> bool:
    return conn.execute(
        """UPDATE fixed_expenses SET name = %s, category = %s, amount = %s, currency = %s,
                  due_day = %s, account_id = %s, active = %s, owner = %s, envelope_id = %s
           WHERE id = %s""",
        (f.name.strip(), f.category, round(f.amount, 2), f.currency, f.due_day, f.account_id, f.active,
         f.owner, f.envelope_id, fixed_id),
    ).rowcount > 0


def delete_fixed(conn: psycopg.Connection, fixed_id: int) -> bool:
    return conn.execute("DELETE FROM fixed_expenses WHERE id = %s", (fixed_id,)).rowcount > 0


# ---------- savings goals ----------


def _months_left(today: date, deadline: date) -> int:
    """Whole months from this month to the deadline month, at least 1."""
    return max(1, (deadline.year - today.year) * 12 + deadline.month - today.month + 1)


def list_goals(conn: psycopg.Connection, today: date | None = None) -> list[dict]:
    today = today or date.today()
    goals = [
        _row_floats(r)
        for r in conn.execute(
            """SELECT p.id, p.name, p.currency, p.target_amount, p.deadline, p.saved, p.remaining, p.pct,
                      a.name AS account
               FROM v_goal_progress p
               JOIN savings_goals g ON g.id = p.id
               LEFT JOIN accounts a ON a.id = g.account_id
               ORDER BY p.deadline NULLS LAST, p.id"""
        )
    ]
    by_person = conn.execute(
        """SELECT goal_id, COALESCE(person, 'Conjunta') AS person, SUM(amount) AS amount
           FROM savings_entries GROUP BY 1, 2 ORDER BY 1, 2"""
    ).fetchall()
    people: dict[int, list] = {}
    for r in by_person:
        people.setdefault(r["goal_id"], []).append({"person": r["person"], "amount": _num(r["amount"])})

    for g in goals:
        g["by_person"] = people.get(g["id"], [])
        g["monthly_needed"] = None
        if g["deadline"] and g["remaining"] > 0:
            g["monthly_needed"] = round(g["remaining"] / _months_left(today, g["deadline"]), 2)
    return goals


def create_goal(conn: psycopg.Connection, g: GoalIn) -> int:
    return conn.execute(
        """INSERT INTO savings_goals (name, target_amount, currency, deadline, account_id)
           VALUES (%s, %s, %s, %s, %s) RETURNING id""",
        (g.name.strip(), round(g.target_amount, 2), g.currency, g.deadline, g.account_id),
    ).fetchone()["id"]


def delete_goal(conn: psycopg.Connection, goal_id: int) -> bool:
    return conn.execute("DELETE FROM savings_goals WHERE id = %s", (goal_id,)).rowcount > 0


def goal_currency(conn: psycopg.Connection, goal_id: int) -> str | None:
    row = conn.execute("SELECT currency FROM savings_goals WHERE id = %s", (goal_id,)).fetchone()
    return row["currency"] if row else None


def add_entry(conn: psycopg.Connection, goal_id: int, currency: str, e: SavingsEntryIn) -> int:
    fx_rate = None
    eur_sent = None
    if currency == "BRL" and e.amount_eur_sent:
        eur_sent = round(e.amount_eur_sent, 2)
        fx_rate = round(e.amount / eur_sent, 6)
        if fx_rate > 0:
            conn.execute(
                """INSERT INTO fx_rates (rate_date, base, quote, rate) VALUES (%s, 'EUR', 'BRL', %s)
                   ON CONFLICT (rate_date, base, quote) DO UPDATE SET rate = EXCLUDED.rate""",
                (e.entry_on, fx_rate),
            )
    return conn.execute(
        """INSERT INTO savings_entries (goal_id, person, amount, currency, amount_eur_sent, fx_rate, entry_on, note)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s) RETURNING id""",
        (goal_id, e.person, round(e.amount, 2), currency, eur_sent, fx_rate, e.entry_on,
         (e.note or "").strip() or None),
    ).fetchone()["id"]


def list_entries(conn: psycopg.Connection, goal_id: int) -> list[dict]:
    rows = conn.execute(
        """SELECT id, person, amount, currency, amount_eur_sent, fx_rate, entry_on, note
           FROM savings_entries WHERE goal_id = %s ORDER BY entry_on DESC, id DESC""",
        (goal_id,),
    ).fetchall()
    return [_row_floats(r) for r in rows]


def delete_entry(conn: psycopg.Connection, entry_id: int) -> bool:
    return conn.execute("DELETE FROM savings_entries WHERE id = %s", (entry_id,)).rowcount > 0


# ---------- monthly money summary ----------


def money_summary(conn: psycopg.Connection, month: str) -> dict:
    start, end = month_bounds(month)
    rows = {
        r["currency"].strip(): _row_floats(r)
        for r in conn.execute("SELECT * FROM v_month_summary WHERE month = %s", (start,))
    }
    empty = {"income": 0.0, "spent": 0.0, "saved": 0.0, "leftover": 0.0}
    eur = {k: rows.get("EUR", empty)[k] for k in empty}
    brl = {k: rows.get("BRL", empty)[k] for k in empty}

    income = eur["income"]
    eur["savings_rate"] = round(eur["saved"] / income, 3) if income > 0 else None
    eur["targets"] = {k: round(income * v, 2) for k, v in SPLIT_TARGETS.items()}

    fixed = conn.execute(
        """SELECT currency, COALESCE(SUM(amount), 0) AS total, COUNT(*) AS bills
           FROM fixed_expenses WHERE active GROUP BY currency"""
    ).fetchall()
    fixed_by_ccy = {r["currency"].strip(): {"total": _num(r["total"]), "bills": r["bills"]} for r in fixed}

    by_person = conn.execute(
        """SELECT person AS label, SUM(amount) AS amount FROM incomes
           WHERE currency = 'EUR' AND received_on >= %s AND received_on < %s
           GROUP BY 1 ORDER BY 2 DESC""",
        (start, end),
    ).fetchall()
    by_source = conn.execute(
        """SELECT source AS label, SUM(amount) AS amount, COUNT(*) AS payments FROM incomes
           WHERE currency = 'EUR' AND received_on >= %s AND received_on < %s
           GROUP BY 1 ORDER BY 2 DESC""",
        (start, end),
    ).fetchall()
    fx = conn.execute(
        "SELECT ROUND(AVG(rate), 4) AS rate FROM fx_rates WHERE rate_date >= %s AND rate_date < %s",
        (start, end),
    ).fetchone()
    # All-time BRL savings per person (each one can have their own BRL goals; the app adds them up).
    brl_people = conn.execute(
        """SELECT COALESCE(person, 'Conjunta') AS label, SUM(amount) AS amount
           FROM savings_entries WHERE currency = 'BRL' GROUP BY 1 ORDER BY 2 DESC"""
    ).fetchall()

    return {
        "month": month,
        "eur": eur,
        "brl": brl,
        "fixed": {
            "eur": fixed_by_ccy.get("EUR", {"total": 0.0, "bills": 0}),
            "brl": fixed_by_ccy.get("BRL", {"total": 0.0, "bills": 0}),
        },
        "income_by_person": [_row_floats(r) for r in by_person],
        "income_by_source": [_row_floats(r) for r in by_source],
        "avg_fx_brl": _num(fx["rate"]) or None,
        "brl_saved_by_person": [_row_floats(r) for r in brl_people],
        "brl_saved_total": round(sum(_num(r["amount"]) for r in brl_people), 2),
    }
