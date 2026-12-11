from datetime import date, timedelta

from app.installments import add_months, split_amount

TODAY = date.today()


def bills(client):
    return {b["name"]: b for b in client.get("/api/fixed-expenses").json()}


def test_month_maths():
    assert add_months(date(2026, 1, 31), 1) == date(2026, 2, 28)
    assert add_months(date(2026, 11, 15), 3) == date(2027, 2, 15)
    assert split_amount(100, 3) == 33.33


def test_paylater_pays_first_now_and_ends_after_third(client):
    client.post("/api/envelopes/setup")
    free = next(e for e in client.get("/api/envelopes").json()["envelopes"]
                if e["owner"] == "Guilherme" and e["name"] == "Free money")
    r = client.post("/api/fixed-expenses", json={
        "name": "Headphones", "category": "Other", "currency": "EUR", "owner": "Guilherme",
        "envelope_id": free["id"], "pay_method": "paylater", "purchase_total": 100,
        "first_due": str(TODAY), "first_paid_by": "Guilherme"})
    assert r.status_code == 201, r.text
    hid = r.json()["id"]

    h = bills(client)["Headphones"]
    assert h["installments"] == 3 and h["paid_count"] == 1  # first payment left today
    assert h["next_no"] == 2 and h["next_due"] == str(TODAY + timedelta(days=30))
    assert h["next_amount"] == 33.33 and h["remaining_amount"] == 66.67
    lines = client.get(f"/api/spending?on={TODAY}").json()
    assert [(l["description"], l["amount"]) for l in lines] == [("Headphones 1/3", -33.33)]

    pay = {"paid_on": str(TODAY), "paid_by": "Guilherme"}
    assert client.post(f"/api/fixed-expenses/{hid}/pay", json=pay).status_code == 201
    assert bills(client)["Headphones"]["next_due"] == str(TODAY + timedelta(days=60))
    assert client.post(f"/api/fixed-expenses/{hid}/pay", json=pay).status_code == 201

    assert "Headphones" not in bills(client)  # finished: gone from the list
    paid = [l for l in client.get(f"/api/spending?on={TODAY}").json() if l["description"].startswith("Headphones")]
    assert round(sum(-l["amount"] for l in paid), 2) == 100.0  # last installment takes the odd cent
    assert client.post(f"/api/fixed-expenses/{hid}/pay", json=pay).status_code == 422


def test_card_installments_monthly_with_some_already_paid(client):
    first = date(2027, 1, 10)
    r = client.post("/api/fixed-expenses", json={
        "name": "GTA VI", "category": "Other", "currency": "BRL", "owner": "Guilherme",
        "pay_method": "card", "installments": 4, "installments_before": 1,
        "purchase_total": 549.88, "first_due": str(first)})
    assert r.status_code == 201, r.text
    gid = r.json()["id"]
    g = bills(client)["GTA VI"]
    assert g["paid_count"] == 1 and g["next_no"] == 2 and g["next_due"] == str(first)
    assert g["amount"] == 137.47 and g["remaining_amount"] == 412.41
    assert client.get("/api/spending").json() == []  # nothing paid yet through the app

    pay = {"paid_on": str(first), "paid_by": "Guilherme"}
    client.post(f"/api/fixed-expenses/{gid}/pay", json=pay)
    assert bills(client)["GTA VI"]["next_due"] == "2027-02-10"
    client.post(f"/api/fixed-expenses/{gid}/pay", json=pay)
    client.post(f"/api/fixed-expenses/{gid}/pay", json=pay)
    assert "GTA VI" not in bills(client)


def test_installment_validation(client):
    base = {"name": "X", "category": "Other", "owner": "Guilherme"}
    assert client.post("/api/fixed-expenses", json={**base, "pay_method": "card", "purchase_total": 50}).status_code == 422
    assert client.post("/api/fixed-expenses", json={**base, "pay_method": "card", "installments": 3,
                                                    "installments_before": 3, "purchase_total": 50}).status_code == 422
    assert client.post("/api/fixed-expenses", json={**base, "pay_method": "paylater"}).status_code == 422
    # Normal recurring bills are unchanged
    assert client.post("/api/fixed-expenses", json={**base, "amount": 9.99, "due_day": 3}).status_code == 201
