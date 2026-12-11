from datetime import date

from tests.test_api import confirm, scan, tesco_receipt

TODAY = date.today().isoformat()
MONTH = TODAY[:7]


def joint_account(client):
    r = client.post("/api/accounts", json={"name": "Joint Revolut", "owner": "Conjunta", "currency": "EUR"})
    assert r.status_code == 201, r.text
    return r.json()["id"]


def money(client, month=MONTH):
    r = client.get(f"/api/money/summary?month={month}")
    assert r.status_code == 200, r.text
    return r.json()


def test_empty_month_summary(client):
    s = money(client)
    assert s["eur"]["income"] == 0 and s["eur"]["leftover"] == 0
    assert s["eur"]["savings_rate"] is None
    assert s["brl_saved_total"] == 0


def test_weekly_pay_adds_up_and_split_targets(client):
    acc = joint_account(client)
    for amount in (420, 410.5):
        r = client.post("/api/incomes", json={"person": "Guilherme", "source": "Croftville",
                                              "amount": amount, "received_on": TODAY, "account_id": acc})
        assert r.status_code == 201, r.text
    client.post("/api/incomes", json={"person": "Lazia", "source": "Childminding",
                                      "amount": 169.5, "received_on": TODAY})

    s = money(client)
    assert s["eur"]["income"] == 1000.0
    assert s["eur"]["targets"] == {"needs": 500.0, "wants": 300.0, "savings": 200.0}
    assert {p["label"]: p["amount"] for p in s["income_by_person"]} == {"Guilherme": 830.5, "Lazia": 169.5}
    croft = next(x for x in s["income_by_source"] if x["label"] == "Croftville")
    assert croft["payments"] == 2

    incomes = client.get(f"/api/incomes?month={MONTH}").json()
    assert len(incomes) == 3 and incomes[0]["account"] in ("Joint Revolut", None)
    sources = client.get("/api/config").json()["income_sources"]
    assert {"Croftville", "Childminding"} <= {x["source"] for x in sources}

    assert client.delete(f"/api/incomes/{incomes[0]['id']}").status_code == 200
    assert len(client.get(f"/api/incomes?month={MONTH}").json()) == 2


def test_income_validation(client):
    bad_person = {"person": "Stranger", "source": "X", "amount": 10, "received_on": TODAY}
    assert client.post("/api/incomes", json=bad_person).status_code == 422
    zero = {"person": "Lazia", "source": "X", "amount": 0, "received_on": TODAY}
    assert client.post("/api/incomes", json=zero).status_code == 422
    no_account = {"person": "Lazia", "source": "X", "amount": 5, "received_on": TODAY, "account_id": 999}
    assert client.post("/api/incomes", json=no_account).status_code == 422
    assert client.delete("/api/incomes/999").status_code == 404


def test_fixed_bills_crud_and_total(client):
    rent = client.post("/api/fixed-expenses", json={"name": "Rent", "category": "Rent",
                                                    "amount": 1400, "due_day": 1}).json()["id"]
    phone = {"name": "Phone", "category": "Phone & Internet", "amount": 20, "due_day": 15}
    phone_id = client.post("/api/fixed-expenses", json=phone).json()["id"]
    assert money(client)["fixed"]["eur"] == {"total": 1420.0, "bills": 2}

    # Pausing a bill takes it out of the monthly total.
    r = client.put(f"/api/fixed-expenses/{phone_id}", json={**phone, "active": False})
    assert r.status_code == 200
    assert money(client)["fixed"]["eur"]["total"] == 1400.0
    bills = client.get("/api/fixed-expenses").json()
    assert [b["name"] for b in bills] == ["Rent", "Phone"]  # active first

    assert client.post("/api/fixed-expenses", json={**phone, "due_day": 32}).status_code == 422
    assert client.delete(f"/api/fixed-expenses/{rent}").status_code == 200
    assert client.put("/api/fixed-expenses/999", json=phone).status_code == 404


def test_eur_goal_progress_and_monthly_needed(client):
    goal = {"name": "Emergency fund", "target_amount": 6000, "currency": "EUR",
            "deadline": f"{date.today().year + 1}-{date.today().month:02d}-28"}
    gid = client.post("/api/goals", json=goal).json()["id"]
    client.post(f"/api/goals/{gid}/entries", json={"person": "Guilherme", "amount": 200, "entry_on": TODAY})
    client.post(f"/api/goals/{gid}/entries", json={"person": "Lazia", "amount": 100, "entry_on": TODAY})

    g = client.get("/api/goals").json()[0]
    assert g["saved"] == 300 and g["remaining"] == 5700 and g["pct"] == 5.0
    assert g["monthly_needed"] == round(5700 / 13, 2)  # this month through the same month next year
    assert {p["person"]: p["amount"] for p in g["by_person"]} == {"Guilherme": 200, "Lazia": 100}
    assert money(client)["eur"]["saved"] == 300

    zero = client.post(f"/api/goals/{gid}/entries", json={"person": "Lazia", "amount": 0, "entry_on": TODAY})
    assert zero.status_code == 422
    eur_sent = client.post(f"/api/goals/{gid}/entries",
                           json={"person": "Lazia", "amount": 5, "amount_eur_sent": 1, "entry_on": TODAY})
    assert eur_sent.status_code == 422
    assert client.post("/api/goals/999/entries",
                       json={"person": "Lazia", "amount": 5, "entry_on": TODAY}).status_code == 404


def test_brl_goal_counts_euros_sent_as_eur_savings(client):
    client.post("/api/incomes", json={"person": "Guilherme", "source": "Croftville",
                                      "amount": 1000, "received_on": TODAY})
    gid = client.post("/api/goals", json={"name": "Brazil trip", "target_amount": 10000,
                                          "currency": "BRL"}).json()["id"]
    r = client.post(f"/api/goals/{gid}/entries", json={"person": "Guilherme", "amount": 1250,
                                                       "amount_eur_sent": 200, "entry_on": TODAY})
    assert r.status_code == 201, r.text
    # Money already in Brazil (no euros sent) is BRL-only.
    client.post(f"/api/goals/{gid}/entries", json={"person": "Lazia", "amount": 500, "entry_on": TODAY})

    s = money(client)
    assert s["eur"]["saved"] == 200          # euros that left
    assert s["eur"]["leftover"] == 800
    assert s["eur"]["savings_rate"] == 0.2
    assert s["brl"]["saved"] == 500          # BRL that never passed through EUR
    assert s["avg_fx_brl"] == 6.25
    assert s["brl_saved_total"] == 1750
    assert {p["label"]: p["amount"] for p in s["brl_saved_by_person"]} == {"Guilherme": 1250, "Lazia": 500}

    entries = client.get(f"/api/goals/{gid}/entries").json()
    assert len(entries) == 2
    assert client.delete(f"/api/savings-entries/{entries[0]['id']}").status_code == 200
    assert client.delete(f"/api/goals/{gid}").status_code == 200
    assert client.get("/api/goals").json() == []


def test_receipt_counts_as_spending_once(client, reader):
    """A scanned receipt is spending until its card payment is in the ledger; then only the bank line counts."""
    rid = client.post("/api/receipts", json=confirm(scan(client, reader, tesco_receipt()))).json()["id"]
    assert money(client)["eur"]["spent"] == 4.38

    from app.db import connect

    with connect() as conn:
        acc = conn.execute("INSERT INTO accounts (name, owner, currency) VALUES ('Joint', 'Conjunta', 'EUR') "
                           "RETURNING id").fetchone()["id"]
        conn.execute("""INSERT INTO transactions (account_id, occurred_on, description, amount, category, source, receipt_id)
                        VALUES (%s, %s, 'TESCO', -4.38, 'Groceries', 'csv', %s)""", (acc, TODAY, rid))
        # Moving money to our own savings vault is not spending.
        conn.execute("""INSERT INTO transactions (account_id, occurred_on, description, amount, category, source)
                        VALUES (%s, %s, 'To vault', -100, 'Savings', 'csv')""", (acc, TODAY))
    assert money(client)["eur"]["spent"] == 4.38
