from datetime import date, timedelta

from app.envelopes import week_bounds, weekly_amount
from tests.test_api import confirm, scan, tesco_receipt

TODAY = date.today()
FRIDAY, _ = week_bounds(TODAY)


def by_name(client, owner="Conjunta"):
    data = client.get(f"/api/envelopes?on={TODAY}").json()
    return {e["name"]: e for e in data["envelopes"] if e["owner"] == owner}


def pay(client, person, amount, on=TODAY):
    r = client.post("/api/incomes", json={"person": person, "source": "Work", "amount": amount,
                                          "received_on": str(on)})
    assert r.status_code == 201, r.text


def test_week_runs_friday_to_thursday():
    assert week_bounds(date(2026, 12, 11)) == (date(2026, 12, 11), date(2026, 12, 18))  # Friday
    assert week_bounds(date(2026, 12, 17))[0] == date(2026, 12, 11)  # Thursday
    assert week_bounds(date(2026, 12, 14))[0] == date(2026, 12, 11)  # Monday
    assert weekly_amount(48, "monthly") == 11.08
    assert weekly_amount(70, "weekly") == 70


def test_setup_creates_joint_and_personal_envelopes_once(client):
    client.post("/api/fixed-expenses", json={"name": "Rent", "category": "Rent", "amount": 1200, "due_day": 1})
    client.post("/api/fixed-expenses", json={"name": "Spotify", "category": "Subscriptions", "amount": 11,
                                             "owner": "Guilherme"})
    assert client.post("/api/envelopes/setup").json()["created"] == 10
    assert client.post("/api/envelopes/setup").json()["created"] == 0

    joint = by_name(client)
    assert joint["Groceries"]["plans"] == {"Guilherme": 70, "Lazia": 70}
    assert joint["Groceries"]["receives_receipts"] is True
    assert joint["Home bills"]["plans"] == {"Guilherme": 600, "Lazia": 600}  # half the joint bills each
    assert by_name(client, "Guilherme")["Transport"]["plans"] == {"Guilherme": 48}
    assert by_name(client, "Lazia")["Transport"]["plans"] == {"Lazia": 96}
    assert by_name(client, "Guilherme")["Subscriptions"]["plans"] == {"Guilherme": 11}

    bills = {b["name"]: b for b in client.get("/api/fixed-expenses").json()}
    assert bills["Rent"]["envelope"] == "Home bills"
    assert bills["Spotify"]["envelope"] == "Subscriptions" and bills["Spotify"]["owner"] == "Guilherme"


def test_payday_distribution_by_plan(client):
    client.post("/api/envelopes/setup")
    pay(client, "Guilherme", 500)

    week = client.get(f"/api/week?person=Guilherme&on={TODAY}").json()
    assert week["income"] == 500 and week["available"] == 500
    assert week["week_start"] == str(FRIDAY)
    sugg = {(s["owner"], s["envelope"]): s["amount"] for s in week["suggestions"]}
    assert sugg[("Conjunta", "Groceries")] == 70
    assert sugg[("Guilherme", "Transport")] == 11.08
    assert ("Lazia", "Transport") not in sugg  # her envelopes are not his to fund

    lines = [{"envelope_id": s["envelope_id"], "amount": s["amount"]} for s in week["suggestions"]]
    r = client.post("/api/allocations", json={"person": "Guilherme", "on": str(TODAY), "lines": lines})
    assert r.status_code == 201, r.text

    week = client.get(f"/api/week?person=Guilherme&on={TODAY}").json()
    assert week["suggestions"] == []  # everything planned is funded
    assert week["available"] == round(500 - sum(l["amount"] for l in lines), 2)
    groceries = by_name(client)["Groceries"]
    assert groceries["balance"] == 70 and groceries["allocated_week_by_person"] == {"Guilherme": 70}


def test_cannot_fund_someone_elses_envelope(client):
    client.post("/api/envelopes/setup")
    lazia_free = by_name(client, "Lazia")["Free money"]["id"]
    r = client.post("/api/allocations", json={"person": "Guilherme", "on": str(TODAY),
                                              "lines": [{"envelope_id": lazia_free, "amount": 10}]})
    assert r.status_code == 422


def test_spending_receipts_and_bills_come_out_of_envelopes(client, reader):
    client.post("/api/envelopes/setup")
    joint = by_name(client)
    gro, bills_env = joint["Groceries"]["id"], joint["Home bills"]["id"]
    client.post("/api/allocations", json={"person": "Lazia", "on": str(TODAY), "lines": [
        {"envelope_id": gro, "amount": 70}, {"envelope_id": bills_env, "amount": 300}]})

    # A scanned receipt is spent from Groceries automatically...
    rid = client.post("/api/receipts", json=confirm(scan(client, reader, tesco_receipt()), paid_by="Lazia")).json()["id"]
    # ...and a card payment without a receipt is a quick manual line.
    r = client.post("/api/spending", json={"envelope_id": gro, "amount": 5.62, "description": "Bread",
                                           "spent_by": "Guilherme", "occurred_on": str(TODAY)})
    assert r.status_code == 201
    assert by_name(client)["Groceries"]["balance"] == 60.0
    assert by_name(client)["Groceries"]["spent_week"] == 10.0

    # The receipt is counted once in the monthly summary.
    assert client.get(f"/api/money/summary?month={TODAY:%Y-%m}").json()["eur"]["spent"] == 10.0

    rent = client.post("/api/fixed-expenses", json={"name": "Rent", "category": "Rent", "amount": 250,
                                                    "envelope_id": bills_env}).json()["id"]
    assert client.post(f"/api/fixed-expenses/{rent}/pay",
                       json={"paid_on": str(TODAY), "paid_by": "Lazia"}).status_code == 201
    assert by_name(client)["Home bills"]["balance"] == 50
    assert next(b for b in client.get("/api/fixed-expenses").json() if b["id"] == rent)["paid_on"] == str(TODAY)

    lines = client.get(f"/api/spending?on={TODAY}").json()
    assert {l["source"] for l in lines} == {"receipt", "manual"}
    receipt_line = next(l for l in lines if l["source"] == "receipt")
    assert client.delete(f"/api/spending/{receipt_line['id']}").status_code == 404  # delete the receipt instead
    assert client.delete(f"/api/receipts/{rid}").status_code == 200
    assert by_name(client)["Groceries"]["balance"] == 64.38


def test_leftover_rolls_over_to_next_week(client):
    client.post("/api/envelopes/setup")
    gro = by_name(client)["Groceries"]["id"]
    last_week = FRIDAY - timedelta(days=7)
    client.post("/api/allocations", json={"person": "Guilherme", "on": str(last_week),
                                          "lines": [{"envelope_id": gro, "amount": 70}]})
    client.post("/api/spending", json={"envelope_id": gro, "amount": 50, "description": "Lidl",
                                       "spent_by": "Guilherme", "occurred_on": str(last_week)})
    g = by_name(client)["Groceries"]
    assert g["balance"] == 20 and g["allocated_week"] == 0 and g["spent_week"] == 0


def test_savings_envelope_feeds_its_goal(client):
    gid = client.post("/api/goals", json={"name": "Emergency fund", "target_amount": 3000,
                                          "currency": "EUR"}).json()["id"]
    eid = client.post("/api/envelopes", json={"name": "Emergency fund", "owner": "Conjunta", "kind": "savings",
                                              "goal_id": gid, "plans": {"Guilherme": 25, "Lazia": 25}}).json()["id"]
    ids = client.post("/api/allocations", json={"person": "Lazia", "on": str(TODAY),
                                                "lines": [{"envelope_id": eid, "amount": 25}]}).json()["ids"]
    assert client.get("/api/goals").json()[0]["saved"] == 25
    client.delete(f"/api/allocations/{ids[0]}")
    assert client.get("/api/goals").json()[0]["saved"] == 0


def test_edit_and_archive_envelope(client):
    eid = client.post("/api/envelopes", json={"name": "Gym", "owner": "Lazia", "period": "monthly",
                                              "plans": {"Lazia": 40, "Guilherme": 99}}).json()["id"]
    assert by_name(client, "Lazia")["Gym"]["plans"] == {"Lazia": 40}  # personal: only the owner funds it
    body = {"name": "Gym", "owner": "Lazia", "period": "monthly", "plans": {"Lazia": 45}}
    assert client.put(f"/api/envelopes/{eid}", json=body).status_code == 200
    assert by_name(client, "Lazia")["Gym"]["weekly_plan"] == weekly_amount(45, "monthly")
    assert client.delete(f"/api/envelopes/{eid}").status_code == 200
    assert "Gym" not in by_name(client, "Lazia")
    assert client.get("/api/week?person=Stranger").status_code == 422


def test_split_expense_and_bill(client):
    client.post("/api/envelopes/setup")
    joint = by_name(client)
    gro, bills_env = joint["Groceries"]["id"], joint["Home bills"]["id"]

    # Joint envelope: both halves come from the joint pot, one per person.
    r = client.post("/api/spending", json={"envelope_id": gro, "amount": 10.01, "description": "Takeaway",
                                           "spent_by": "Split", "occurred_on": str(TODAY)})
    assert r.status_code == 201, r.text
    lines = client.get(f"/api/spending?on={TODAY}").json()
    assert sorted((l["spent_by"], l["amount"]) for l in lines) == [("Guilherme", -5.01), ("Lazia", -5.0)]
    assert by_name(client)["Groceries"]["balance"] == -10.01

    # Deleting one half removes both.
    assert client.delete(f"/api/spending/{lines[0]['id']}").status_code == 200
    assert client.get(f"/api/spending?on={TODAY}").json() == []

    # Personal envelope: the other half comes from the other person's envelope with the same name.
    g_transport = by_name(client, "Guilherme")["Transport"]["id"]
    client.post("/api/spending", json={"envelope_id": g_transport, "amount": 30, "description": "Taxi",
                                       "spent_by": "Split", "occurred_on": str(TODAY)})
    assert by_name(client, "Guilherme")["Transport"]["balance"] == -15
    assert by_name(client, "Lazia")["Transport"]["balance"] == -15

    g_subs_free = client.post("/api/envelopes", json={"name": "Gym", "owner": "Guilherme",
                                                      "plans": {"Guilherme": 10}}).json()["id"]
    r = client.post("/api/spending", json={"envelope_id": g_subs_free, "amount": 30, "description": "Gym",
                                           "spent_by": "Split", "occurred_on": str(TODAY)})
    assert r.status_code == 422 and "Lazia has no" in r.json()["detail"]

    # Bills can be split too.
    rent = client.post("/api/fixed-expenses", json={"name": "Rent", "category": "Rent", "amount": 1300,
                                                    "envelope_id": bills_env}).json()["id"]
    assert client.post(f"/api/fixed-expenses/{rent}/pay",
                       json={"paid_on": str(TODAY), "paid_by": "Split"}).status_code == 201
    rent_lines = [l for l in client.get(f"/api/spending?on={TODAY}").json() if l["description"] == "Rent"]
    assert sorted(l["spent_by"] for l in rent_lines) == ["Guilherme", "Lazia"]
    assert {l["amount"] for l in rent_lines} == {-650}
    assert by_name(client)["Home bills"]["balance"] == -1300
