"""Envelope budgeting: on payday each person splits the money that came in
between envelopes (their own and their share of the joint ones). Spending,
bill payments and scanned receipts come out of an envelope, and whatever is
left rolls over to the next week. Weeks run Friday to Thursday."""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal

import psycopg

from app.schemas import AllocationIn, EnvelopeIn, PayBillIn, SpendIn

WEEK_STARTS_ON = 4  # Friday (Monday = 0)
WEEKS_PER_MONTH = 52 / 12


def week_bounds(on: date) -> tuple[date, date]:
    start = on - timedelta(days=(on.weekday() - WEEK_STARTS_ON) % 7)
    return start, start + timedelta(days=7)


def weekly_amount(amount: float, period: str) -> float:
    return round(float(amount) if period == "weekly" else float(amount) / WEEKS_PER_MONTH, 2)


def _f(value) -> float:
    return float(value) if isinstance(value, Decimal) else float(value or 0)


# ---------- envelopes ----------


def get_envelope(conn: psycopg.Connection, envelope_id: int) -> dict | None:
    return conn.execute(
        "SELECT id, name, owner, kind, period, goal_id, active FROM envelopes WHERE id = %s", (envelope_id,)
    ).fetchone()


def list_envelopes(conn: psycopg.Connection, on: date | None = None) -> list[dict]:
    on = on or date.today()
    start, end = week_bounds(on)
    envelopes = conn.execute(
        """SELECT e.id, e.name, e.owner, e.kind, e.period, e.goal_id, e.receives_receipts, e.sort,
                  COALESCE((SELECT SUM(amount) FROM allocations a WHERE a.envelope_id = e.id), 0)
                + COALESCE((SELECT SUM(amount) FROM transactions t WHERE t.envelope_id = e.id), 0) AS balance,
                  COALESCE((SELECT -SUM(amount) FROM transactions t
                             WHERE t.envelope_id = e.id AND t.amount < 0
                               AND t.occurred_on >= %(s)s AND t.occurred_on < %(e)s), 0) AS spent_week,
                  g.saved AS goal_saved, g.target_amount AS goal_target, g.pct AS goal_pct, g.name AS goal_name
           FROM envelopes e
           LEFT JOIN v_goal_progress g ON g.id = e.goal_id
           WHERE e.active
           ORDER BY CASE e.owner WHEN 'Conjunta' THEN 0 ELSE 1 END, e.owner, e.sort, e.id""",
        {"s": start, "e": end},
    ).fetchall()
    plans = conn.execute("SELECT envelope_id, person, amount FROM envelope_plans").fetchall()
    week_alloc = conn.execute(
        """SELECT envelope_id, person, SUM(amount) AS amount FROM allocations
           WHERE week_start = %s GROUP BY 1, 2""",
        (start,),
    ).fetchall()

    out = []
    for e in envelopes:
        e = {k: _f(v) if isinstance(v, Decimal) else v for k, v in e.items()}
        e["plans"] = {p["person"]: _f(p["amount"]) for p in plans if p["envelope_id"] == e["id"]}
        e["weekly_plan"] = round(sum(weekly_amount(v, e["period"]) for v in e["plans"].values()), 2)
        e["allocated_week_by_person"] = {
            a["person"]: _f(a["amount"]) for a in week_alloc if a["envelope_id"] == e["id"]
        }
        e["allocated_week"] = round(sum(e["allocated_week_by_person"].values()), 2)
        out.append(e)
    return out


def _save_plans(conn: psycopg.Connection, envelope_id: int, env: EnvelopeIn) -> None:
    conn.execute("DELETE FROM envelope_plans WHERE envelope_id = %s", (envelope_id,))
    for person, amount in env.plans.items():
        # A personal envelope is only funded by its owner.
        if env.owner not in ("Conjunta", person) or amount is None:
            continue
        conn.execute(
            "INSERT INTO envelope_plans (envelope_id, person, amount) VALUES (%s, %s, %s)",
            (envelope_id, person, round(max(amount, 0), 2)),
        )


def _only_one_receipt_envelope(conn: psycopg.Connection, envelope_id: int, env: EnvelopeIn) -> None:
    if env.receives_receipts:
        conn.execute("UPDATE envelopes SET receives_receipts = FALSE WHERE id <> %s", (envelope_id,))


def create_envelope(conn: psycopg.Connection, env: EnvelopeIn) -> int:
    envelope_id = conn.execute(
        """INSERT INTO envelopes (name, owner, kind, period, goal_id, receives_receipts, sort)
           VALUES (%s, %s, %s, %s, %s, %s,
                   (SELECT COALESCE(MAX(sort), 0) + 1 FROM envelopes WHERE owner = %s))
           RETURNING id""",
        (env.name.strip(), env.owner, env.kind, env.period, env.goal_id, env.receives_receipts, env.owner),
    ).fetchone()["id"]
    _save_plans(conn, envelope_id, env)
    _only_one_receipt_envelope(conn, envelope_id, env)
    return envelope_id


def update_envelope(conn: psycopg.Connection, envelope_id: int, env: EnvelopeIn) -> bool:
    updated = conn.execute(
        """UPDATE envelopes SET name = %s, owner = %s, kind = %s, period = %s, goal_id = %s,
                  receives_receipts = %s
           WHERE id = %s AND active""",
        (env.name.strip(), env.owner, env.kind, env.period, env.goal_id, env.receives_receipts, envelope_id),
    ).rowcount > 0
    if updated:
        _save_plans(conn, envelope_id, env)
        _only_one_receipt_envelope(conn, envelope_id, env)
    return updated


def archive_envelope(conn: psycopg.Connection, envelope_id: int) -> bool:
    """Envelopes are archived, not deleted, so past spending keeps its label."""
    return conn.execute(
        "UPDATE envelopes SET active = FALSE, receives_receipts = FALSE WHERE id = %s AND active",
        (envelope_id,),
    ).rowcount > 0


def suggested_envelopes(conn: psycopg.Connection) -> list[EnvelopeIn]:
    def bills(owner: str) -> float:
        row = conn.execute(
            "SELECT COALESCE(SUM(amount), 0) AS t FROM fixed_expenses WHERE active AND currency = 'EUR' AND owner = %s",
            (owner,),
        ).fetchone()
        return _f(row["t"])

    joint_bills = round(bills("Conjunta") / 2, 2)
    return [
        EnvelopeIn(name="Groceries", owner="Conjunta", period="weekly", receives_receipts=True,
                   plans={"Guilherme": 70, "Lazia": 70}),
        EnvelopeIn(name="Home bills", owner="Conjunta", kind="bills", period="monthly",
                   plans={"Guilherme": joint_bills, "Lazia": joint_bills}),
        EnvelopeIn(name="Fun together", owner="Conjunta", period="weekly", plans={"Guilherme": 15, "Lazia": 15}),
        EnvelopeIn(name="Emergency fund", owner="Conjunta", kind="savings", period="weekly",
                   plans={"Guilherme": 25, "Lazia": 25}),
        EnvelopeIn(name="Transport", owner="Guilherme", period="monthly", plans={"Guilherme": 48}),
        EnvelopeIn(name="Free money", owner="Guilherme", period="weekly", plans={"Guilherme": 20}),
        EnvelopeIn(name="Subscriptions", owner="Guilherme", kind="bills", period="monthly",
                   plans={"Guilherme": bills("Guilherme")}),
        EnvelopeIn(name="Transport", owner="Lazia", period="monthly", plans={"Lazia": 96}),
        EnvelopeIn(name="Free money", owner="Lazia", period="weekly", plans={"Lazia": 20}),
        EnvelopeIn(name="Subscriptions", owner="Lazia", kind="bills", period="monthly",
                   plans={"Lazia": bills("Lazia")}),
    ]


def setup_defaults(conn: psycopg.Connection) -> int:
    """Create the suggested envelopes once; does nothing if any envelope exists."""
    if conn.execute("SELECT 1 FROM envelopes LIMIT 1").fetchone():
        return 0
    created = [create_envelope(conn, env) for env in suggested_envelopes(conn)]
    # Link existing bills to the bills envelope of their owner.
    conn.execute(
        """UPDATE fixed_expenses f SET envelope_id = e.id FROM envelopes e
           WHERE f.envelope_id IS NULL AND e.kind = 'bills' AND e.owner = f.owner AND e.id = ANY(%s)""",
        (created,),
    )
    return len(created)


# ---------- payday: distribute the week's money ----------


def week_status(conn: psycopg.Connection, person: str, on: date) -> dict:
    start, end = week_bounds(on)
    income = conn.execute(
        """SELECT COALESCE(SUM(amount), 0) AS t FROM incomes
           WHERE person = %s AND currency = 'EUR' AND received_on >= %s AND received_on < %s""",
        (person, start, end),
    ).fetchone()["t"]
    allocations = conn.execute(
        """SELECT a.id, a.envelope_id, e.name AS envelope, e.owner, a.amount
           FROM allocations a JOIN envelopes e ON e.id = a.envelope_id
           WHERE a.person = %s AND a.week_start = %s ORDER BY a.id""",
        (person, start),
    ).fetchall()
    allocations = [{k: _f(v) if isinstance(v, Decimal) else v for k, v in a.items()} for a in allocations]
    allocated = round(sum(a["amount"] for a in allocations), 2)

    done: dict[int, float] = {}
    for a in allocations:
        done[a["envelope_id"]] = done.get(a["envelope_id"], 0) + a["amount"]
    suggestions = []
    for e in list_envelopes(conn, on):
        if e["owner"] not in ("Conjunta", person) or e["plans"].get(person, 0) <= 0:
            continue
        missing = round(weekly_amount(e["plans"][person], e["period"]) - done.get(e["id"], 0), 2)
        if missing > 0:
            suggestions.append({"envelope_id": e["id"], "envelope": e["name"], "owner": e["owner"],
                                "kind": e["kind"], "amount": missing})

    return {
        "person": person,
        "week_start": start,
        "week_end": end - timedelta(days=1),
        "income": _f(income),
        "allocated": allocated,
        "available": round(_f(income) - allocated, 2),
        "allocations": allocations,
        "suggestions": suggestions,
    }


def allocate(conn: psycopg.Connection, body: AllocationIn) -> list[int]:
    start, _ = week_bounds(body.on)
    ids = []
    for line in body.lines:
        amount = round(line.amount, 2)
        if amount == 0:
            continue
        env = get_envelope(conn, line.envelope_id)
        if not env or not env["active"]:
            raise ValueError("Unknown envelope")
        if env["owner"] not in ("Conjunta", body.person):
            raise ValueError(f"{env['name']} belongs to {env['owner']}")

        entry_id = None
        if env["kind"] == "savings" and env["goal_id"]:
            goal = conn.execute("SELECT currency FROM savings_goals WHERE id = %s", (env["goal_id"],)).fetchone()
            if goal and goal["currency"].strip() == "EUR":
                entry_id = conn.execute(
                    """INSERT INTO savings_entries (goal_id, person, amount, currency, entry_on, note)
                       VALUES (%s, %s, %s, 'EUR', %s, %s) RETURNING id""",
                    (env["goal_id"], body.person, amount, body.on, f"Envelope: {env['name']}"),
                ).fetchone()["id"]
        ids.append(conn.execute(
            """INSERT INTO allocations (envelope_id, person, amount, week_start, savings_entry_id)
               VALUES (%s, %s, %s, %s, %s) RETURNING id""",
            (env["id"], body.person, amount, start, entry_id),
        ).fetchone()["id"])
    return ids


def delete_allocation(conn: psycopg.Connection, allocation_id: int) -> bool:
    row = conn.execute(
        "DELETE FROM allocations WHERE id = %s RETURNING savings_entry_id", (allocation_id,)
    ).fetchone()
    if not row:
        return False
    if row["savings_entry_id"]:
        conn.execute("DELETE FROM savings_entries WHERE id = %s", (row["savings_entry_id"],))
    return True


# ---------- spending ----------


def spend(conn: psycopg.Connection, body: SpendIn) -> int:
    env = get_envelope(conn, body.envelope_id)
    if not env or not env["active"]:
        raise ValueError("Unknown envelope")
    return conn.execute(
        """INSERT INTO transactions (occurred_on, description, amount, currency, category, source, envelope_id, spent_by)
           VALUES (%s, %s, %s, 'EUR', %s, 'manual', %s, %s) RETURNING id""",
        (body.occurred_on, body.description.strip(), -round(body.amount, 2), env["name"], env["id"], body.spent_by),
    ).fetchone()["id"]


def list_spending(conn: psycopg.Connection, on: date) -> list[dict]:
    start, end = week_bounds(on)
    rows = conn.execute(
        """SELECT t.id, t.occurred_on, t.description, t.amount, t.source, t.spent_by, t.receipt_id,
                  t.envelope_id, e.name AS envelope, e.owner
           FROM transactions t JOIN envelopes e ON e.id = t.envelope_id
           WHERE t.occurred_on >= %s AND t.occurred_on < %s
           ORDER BY t.occurred_on DESC, t.id DESC""",
        (start, end),
    ).fetchall()
    return [{k: _f(v) if isinstance(v, Decimal) else v for k, v in r.items()} for r in rows]


def delete_spending(conn: psycopg.Connection, transaction_id: int) -> bool:
    """Only manual lines; a receipt's line goes away when the receipt is deleted."""
    return conn.execute(
        "DELETE FROM transactions WHERE id = %s AND source = 'manual'", (transaction_id,)
    ).rowcount > 0


def pay_bill(conn: psycopg.Connection, fixed_id: int, body: PayBillIn) -> int | None:
    bill = conn.execute(
        "SELECT id, name, amount, currency, envelope_id FROM fixed_expenses WHERE id = %s", (fixed_id,)
    ).fetchone()
    if not bill:
        return None
    amount = round(body.amount if body.amount else _f(bill["amount"]), 2)
    return conn.execute(
        """INSERT INTO transactions (occurred_on, description, amount, currency, category, source,
                                     envelope_id, spent_by, fixed_expense_id)
           VALUES (%s, %s, %s, %s, 'Bills', 'manual', %s, %s, %s) RETURNING id""",
        (body.paid_on, bill["name"], -amount, bill["currency"], bill["envelope_id"], body.paid_by, bill["id"]),
    ).fetchone()["id"]


def record_receipt(conn: psycopg.Connection, receipt_id: int, store: str, purchased_on: date,
                   total: float, paid_by: str) -> int | None:
    """A saved receipt is spent from the groceries envelope (if one is set)."""
    env = conn.execute(
        "SELECT id FROM envelopes WHERE active AND receives_receipts ORDER BY id LIMIT 1"
    ).fetchone()
    if not env:
        return None
    return conn.execute(
        """INSERT INTO transactions (occurred_on, description, amount, currency, category, source,
                                     receipt_id, envelope_id, spent_by)
           VALUES (%s, %s, %s, 'EUR', 'Groceries', 'receipt', %s, %s, %s) RETURNING id""",
        (purchased_on, store, -round(total, 2), receipt_id, env["id"], paid_by),
    ).fetchone()["id"]
