from datetime import date
from typing import Literal

from pydantic import BaseModel, Field

# ---------- What the OCR model returns ----------


class ExtractedItem(BaseModel):
    raw_name: str = Field(description="Item text exactly as printed on the receipt")
    quantity: float = Field(default=1, description="Units or kg; 1 if not shown")
    line_total: float = Field(description="Final amount for the line in EUR; negative for discounts")
    is_discount: bool = Field(default=False, description="True for discount/offer/voucher lines")
    suggested_name: str = Field(
        description="Clean English product name with brand-free description and pack size, e.g. 'Semi-skimmed milk 2L'"
    )
    generic_name: str = Field(description="Short product group, e.g. 'Milk', 'Bananas', 'Chicken breast'")
    category: str = Field(description="One of the allowed categories")


class ExtractedReceipt(BaseModel):
    store_name: str
    purchase_date: str | None = Field(default=None, description="YYYY-MM-DD if printed")
    total: float | None = Field(
        default=None, description="Total paid in EUR exactly as printed; null if the total is not visible"
    )
    items: list[ExtractedItem]


# ---------- Draft sent to the phone for review ----------

MatchSource = Literal["alias", "fuzzy_alias", "catalogue", "new", "discount"]


class DraftItem(BaseModel):
    line_no: int
    raw_name: str
    quantity: float
    line_total: float
    is_discount: bool
    product_name: str | None
    generic_name: str | None
    category: str | None
    match_source: MatchSource
    match_score: float | None = None


class ReceiptDraft(BaseModel):
    store: str
    purchased_on: date | None
    total: float
    items: list[DraftItem]
    items_sum: float
    total_missing: bool = False  # total not visible on the photo; using the sum of the lines
    date_missing: bool = False  # date not visible on the photo
    possible_duplicate_of: int | None = None


# ---------- Confirmed receipt sent back to be saved ----------


class ConfirmItem(BaseModel):
    raw_name: str = Field(min_length=1)
    quantity: float = 1
    line_total: float
    is_discount: bool = False
    product_name: str | None = None
    generic_name: str | None = None
    category: str | None = None


class ConfirmReceipt(BaseModel):
    store: str = Field(min_length=1)
    purchased_on: date
    total: float
    paid_by: str
    items: list[ConfirmItem] = Field(min_length=1)


class LoginRequest(BaseModel):
    password: str


# ---------- Household finances ----------

Currency = Literal["EUR", "BRL"]
Owner = Literal["Guilherme", "Lazia", "Conjunta"]
AccountKind = Literal["corrente", "poupanca", "investimento"]


class AccountIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    owner: Owner
    country: Literal["IE", "BR"] = "IE"
    currency: Currency
    kind: AccountKind = "corrente"


class IncomeIn(BaseModel):
    person: str
    source: str = Field(min_length=1, max_length=80)
    amount: float = Field(gt=0)
    currency: Currency = "EUR"
    received_on: date
    account_id: int | None = None


class FixedExpenseIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    category: str = Field(min_length=1, max_length=40)
    amount: float = Field(default=0, ge=0, description="Monthly amount, or one installment")
    currency: Currency = "EUR"
    due_day: int | None = Field(default=None, ge=1, le=31)
    account_id: int | None = None
    active: bool = True
    owner: Owner = "Conjunta"
    envelope_id: int | None = None
    # Installment purchases (ignored for normal recurring bills)
    pay_method: Literal["recurring", "paylater", "card"] = "recurring"
    installments: int | None = Field(default=None, ge=2, le=48)
    installments_before: int = Field(default=0, ge=0, description="Already paid before adding it here")
    purchase_total: float | None = Field(default=None, gt=0)
    first_due: date | None = Field(default=None, description="Purchase date (Pay Later) or next installment date (card)")
    first_paid_by: Literal["Guilherme", "Lazia", "Split"] | None = None


class GoalIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    target_amount: float = Field(gt=0)
    currency: Currency
    deadline: date | None = None
    account_id: int | None = None


class SavingsEntryIn(BaseModel):
    person: Owner
    amount: float = Field(description="In the goal's currency; negative to take money out")
    amount_eur_sent: float | None = Field(default=None, gt=0, description="Euros that left, for BRL goals")
    entry_on: date
    note: str | None = Field(default=None, max_length=200)


# ---------- Envelopes ----------

Member = Literal["Guilherme", "Lazia"]


class EnvelopeIn(BaseModel):
    name: str = Field(min_length=1, max_length=60)
    owner: Owner
    kind: Literal["variable", "bills", "savings"] = "variable"
    period: Literal["weekly", "monthly"] = "weekly"
    goal_id: int | None = None
    receives_receipts: bool = False
    plans: dict[Member, float] = Field(default_factory=dict, description="Amount per period for each person")


class AllocationLine(BaseModel):
    envelope_id: int
    amount: float


class AllocationIn(BaseModel):
    person: Member
    on: date = Field(description="Any day of the week being funded")
    lines: list[AllocationLine] = Field(min_length=1)


PaidBy = Literal["Guilherme", "Lazia", "Split"]  # Split = 50/50 between both


class SpendIn(BaseModel):
    envelope_id: int
    amount: float = Field(gt=0, description="Positive number; stored as money out")
    description: str = Field(min_length=1, max_length=120)
    spent_by: PaidBy
    occurred_on: date


class PayBillIn(BaseModel):
    paid_on: date
    paid_by: PaidBy
    amount: float | None = Field(default=None, gt=0, description="Defaults to the bill amount")
