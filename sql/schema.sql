-- Household Spend Tracker schema (PostgreSQL / Neon)
-- Idempotent: safe to run on every startup.

CREATE TABLE IF NOT EXISTS stores (
    id          SERIAL PRIMARY KEY,
    name        TEXT NOT NULL UNIQUE,          -- canonical name, e.g. 'Tesco', 'Lidl'
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- One row per canonical product, shared by every store.
--   name         specific product, e.g. 'Semi-skimmed milk 2L'
--   generic_name product group used for analysis, e.g. 'Milk'
CREATE TABLE IF NOT EXISTS products (
    id            SERIAL PRIMARY KEY,
    name          TEXT NOT NULL,
    generic_name  TEXT NOT NULL,
    category      TEXT NOT NULL,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX IF NOT EXISTS products_name_ci ON products (lower(name));

-- How each store writes a product on the receipt ('TESCO SEMI SKMD MLK 2L').
-- This is the normalization memory: once an alias is confirmed, the same
-- receipt line is mapped to the same product automatically next time.
CREATE TABLE IF NOT EXISTS product_aliases (
    id          SERIAL PRIMARY KEY,
    store_id    INTEGER NOT NULL REFERENCES stores(id) ON DELETE CASCADE,
    raw_key     TEXT NOT NULL,
    product_id  INTEGER NOT NULL REFERENCES products(id) ON DELETE CASCADE,
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (store_id, raw_key)
);

CREATE TABLE IF NOT EXISTS receipts (
    id            SERIAL PRIMARY KEY,
    store_id      INTEGER NOT NULL REFERENCES stores(id),
    purchased_on  DATE NOT NULL,
    total         NUMERIC(10, 2) NOT NULL,
    paid_by       TEXT NOT NULL,               -- household member who scanned/paid
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS receipts_purchased_on ON receipts (purchased_on);

CREATE TABLE IF NOT EXISTS receipt_items (
    id           SERIAL PRIMARY KEY,
    receipt_id   INTEGER NOT NULL REFERENCES receipts(id) ON DELETE CASCADE,
    line_no      INTEGER NOT NULL,
    raw_name     TEXT NOT NULL,                -- exactly as printed on the receipt
    product_id   INTEGER REFERENCES products(id),  -- NULL for discount lines
    quantity     NUMERIC(10, 3) NOT NULL DEFAULT 1,
    line_total   NUMERIC(10, 2) NOT NULL,      -- negative for discounts
    is_discount  BOOLEAN NOT NULL DEFAULT FALSE
);
CREATE INDEX IF NOT EXISTS receipt_items_product ON receipt_items (product_id);

-- Flat view for analysis / BI tools (Power BI, notebooks, future dashboard).
CREATE OR REPLACE VIEW v_spending AS
SELECT
    r.id            AS receipt_id,
    r.purchased_on,
    date_trunc('month', r.purchased_on)::date AS month,
    r.paid_by,
    s.name          AS store,
    i.line_no,
    i.raw_name,
    COALESCE(p.name, 'Discount')         AS product,
    COALESCE(p.generic_name, 'Discount') AS generic_name,
    COALESCE(p.category, 'Discounts')    AS category,
    i.quantity,
    i.line_total,
    i.is_discount
FROM receipts r
JOIN stores s        ON s.id = r.store_id
JOIN receipt_items i ON i.receipt_id = r.id
LEFT JOIN products p ON p.id = i.product_id;

-- ======================================================================
-- Household finances: income, fixed bills, bank transactions, savings.
-- Owners/people are the two household members plus the joint account.
-- ======================================================================

CREATE TABLE IF NOT EXISTS accounts (
    id          SERIAL PRIMARY KEY,
    name        TEXT NOT NULL,
    owner       TEXT NOT NULL CHECK (owner IN ('Guilherme', 'Lazia', 'Conjunta')),
    country     CHAR(2) NOT NULL DEFAULT 'IE',
    currency    CHAR(3) NOT NULL CHECK (currency IN ('EUR', 'BRL')),
    kind        TEXT NOT NULL DEFAULT 'corrente' CHECK (kind IN ('corrente', 'poupanca', 'investimento')),
    active      BOOLEAN NOT NULL DEFAULT TRUE,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS incomes (
    id           SERIAL PRIMARY KEY,
    person       TEXT NOT NULL CHECK (person IN ('Guilherme', 'Lazia')),
    source       TEXT NOT NULL,                -- employer / side job, e.g. 'Croftville', 'D2U'
    amount       NUMERIC(12, 2) NOT NULL CHECK (amount >= 0),  -- net pay received
    currency     CHAR(3) NOT NULL DEFAULT 'EUR' CHECK (currency IN ('EUR', 'BRL')),
    received_on  DATE NOT NULL,
    account_id   INTEGER REFERENCES accounts(id),
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS incomes_received_on ON incomes (received_on);

-- Planned recurring bills (rent, phone, gym...). This is the plan, not the
-- money that actually left: real payments arrive as transactions.
CREATE TABLE IF NOT EXISTS fixed_expenses (
    id          SERIAL PRIMARY KEY,
    name        TEXT NOT NULL,
    category    TEXT NOT NULL,
    amount      NUMERIC(12, 2) NOT NULL CHECK (amount >= 0),
    currency    CHAR(3) NOT NULL DEFAULT 'EUR' CHECK (currency IN ('EUR', 'BRL')),
    due_day     SMALLINT CHECK (due_day BETWEEN 1 AND 31),
    account_id  INTEGER REFERENCES accounts(id),
    active      BOOLEAN NOT NULL DEFAULT TRUE,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Money ledger: every movement on an account (manual, bank CSV or receipt).
-- amount < 0 is money out. Category 'Savings' / 'Transfers' is moving money
-- between our own accounts, so it is not counted as spending.
CREATE TABLE IF NOT EXISTS transactions (
    id            SERIAL PRIMARY KEY,
    account_id    INTEGER REFERENCES accounts(id),
    occurred_on   DATE NOT NULL,
    description   TEXT NOT NULL,
    amount        NUMERIC(12, 2) NOT NULL,
    currency      CHAR(3) NOT NULL DEFAULT 'EUR' CHECK (currency IN ('EUR', 'BRL')),
    category      TEXT,
    source        TEXT NOT NULL DEFAULT 'manual' CHECK (source IN ('manual', 'csv', 'receipt')),
    receipt_id    INTEGER REFERENCES receipts(id),  -- set when a bank line is the payment of a scanned receipt
    external_ref  TEXT,                             -- bank's id for the line, avoids importing a CSV twice
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (account_id, external_ref)
);
CREATE INDEX IF NOT EXISTS transactions_occurred_on ON transactions (occurred_on);

CREATE TABLE IF NOT EXISTS budgets (
    id             SERIAL PRIMARY KEY,
    category       TEXT NOT NULL,
    monthly_limit  NUMERIC(12, 2) NOT NULL CHECK (monthly_limit >= 0),
    currency       CHAR(3) NOT NULL DEFAULT 'EUR' CHECK (currency IN ('EUR', 'BRL')),
    UNIQUE (category, currency)
);

CREATE TABLE IF NOT EXISTS savings_goals (
    id             SERIAL PRIMARY KEY,
    name           TEXT NOT NULL,
    target_amount  NUMERIC(12, 2) NOT NULL CHECK (target_amount > 0),
    currency       CHAR(3) NOT NULL CHECK (currency IN ('EUR', 'BRL')),
    deadline       DATE,
    account_id     INTEGER REFERENCES accounts(id),
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Money put into a goal. For BRL goals funded from euros, amount is the BRL
-- that arrived and amount_eur_sent the euros that left (fx_rate = BRL per EUR).
CREATE TABLE IF NOT EXISTS savings_entries (
    id               SERIAL PRIMARY KEY,
    goal_id          INTEGER NOT NULL REFERENCES savings_goals(id) ON DELETE CASCADE,
    person           TEXT CHECK (person IN ('Guilherme', 'Lazia', 'Conjunta')),
    amount           NUMERIC(12, 2) NOT NULL,
    currency         CHAR(3) NOT NULL CHECK (currency IN ('EUR', 'BRL')),
    amount_eur_sent  NUMERIC(12, 2),
    fx_rate          NUMERIC(12, 6),
    entry_on         DATE NOT NULL DEFAULT CURRENT_DATE,
    note             TEXT,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS fx_rates (
    rate_date  DATE NOT NULL,
    base       CHAR(3) NOT NULL DEFAULT 'EUR',
    quote      CHAR(3) NOT NULL DEFAULT 'BRL',
    rate       NUMERIC(12, 6) NOT NULL CHECK (rate > 0),
    PRIMARY KEY (rate_date, base, quote)
);

-- Income − spending − savings = what is left, per month and currency.
-- * Spending = money out of the ledger, except moves to our own savings, plus
--   scanned receipts whose bank payment is not in the ledger yet (so a receipt
--   and its card payment are never counted twice).
-- * Euros sent to a BRL goal count as saved in EUR (that is where they left).
CREATE OR REPLACE VIEW v_month_summary AS
WITH m AS (
    SELECT date_trunc('month', received_on)::date AS month, currency, SUM(amount) AS income
    FROM incomes GROUP BY 1, 2
), s AS (
    SELECT month, currency, SUM(spent) AS spent FROM (
        SELECT date_trunc('month', occurred_on)::date AS month, currency, -amount AS spent
        FROM transactions
        WHERE amount < 0 AND COALESCE(category, '') NOT IN ('Savings', 'Transfers')
        UNION ALL
        SELECT date_trunc('month', r.purchased_on)::date, 'EUR', r.total
        FROM receipts r
        WHERE NOT EXISTS (SELECT 1 FROM transactions t WHERE t.receipt_id = r.id)
    ) x GROUP BY 1, 2
), sv AS (
    SELECT date_trunc('month', entry_on)::date AS month,
           CASE WHEN amount_eur_sent IS NOT NULL THEN 'EUR' ELSE currency END AS currency,
           SUM(COALESCE(amount_eur_sent, amount)) AS saved
    FROM savings_entries GROUP BY 1, 2
)
SELECT
    COALESCE(m.month, s.month, sv.month)          AS month,
    COALESCE(m.currency, s.currency, sv.currency)::CHAR(3) AS currency,
    COALESCE(m.income, 0)                         AS income,
    COALESCE(s.spent, 0)                          AS spent,
    COALESCE(sv.saved, 0)                         AS saved,
    COALESCE(m.income, 0) - COALESCE(s.spent, 0) - COALESCE(sv.saved, 0) AS leftover
FROM m
FULL JOIN s USING (month, currency)
FULL JOIN sv USING (month, currency);

CREATE OR REPLACE VIEW v_goal_progress AS
SELECT
    g.id,
    g.name,
    g.currency,
    g.target_amount,
    g.deadline,
    COALESCE(SUM(e.amount), 0)                  AS saved,
    g.target_amount - COALESCE(SUM(e.amount), 0) AS remaining,
    ROUND(100 * COALESCE(SUM(e.amount), 0) / g.target_amount, 1) AS pct
FROM savings_goals g
LEFT JOIN savings_entries e ON e.goal_id = g.id AND e.currency = g.currency
GROUP BY g.id;

-- ======================================================================
-- Envelope budgeting: every euro that comes in gets a job.
-- Salaries land in personal accounts; each person funds their own
-- envelopes and their share of the joint ones. Weeks run Friday–Thursday.
-- ======================================================================

CREATE TABLE IF NOT EXISTS envelopes (
    id                 SERIAL PRIMARY KEY,
    name               TEXT NOT NULL,
    owner              TEXT NOT NULL CHECK (owner IN ('Guilherme', 'Lazia', 'Conjunta')),
    kind               TEXT NOT NULL DEFAULT 'variable' CHECK (kind IN ('variable', 'bills', 'savings')),
    period             TEXT NOT NULL DEFAULT 'weekly' CHECK (period IN ('weekly', 'monthly')),
    goal_id            INTEGER REFERENCES savings_goals(id) ON DELETE SET NULL,
    receives_receipts  BOOLEAN NOT NULL DEFAULT FALSE,  -- scanned receipts are spent from this envelope
    active             BOOLEAN NOT NULL DEFAULT TRUE,
    sort               SMALLINT NOT NULL DEFAULT 0,
    created_at         TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- How much each person puts in per period (weekly or monthly, as the envelope).
CREATE TABLE IF NOT EXISTS envelope_plans (
    envelope_id  INTEGER NOT NULL REFERENCES envelopes(id) ON DELETE CASCADE,
    person       TEXT NOT NULL CHECK (person IN ('Guilherme', 'Lazia')),
    amount       NUMERIC(12, 2) NOT NULL CHECK (amount >= 0),
    PRIMARY KEY (envelope_id, person)
);

-- Money actually put into an envelope on payday. Not spending: the money only
-- gets a job. Allocations to a savings envelope also create a savings entry.
CREATE TABLE IF NOT EXISTS allocations (
    id                SERIAL PRIMARY KEY,
    envelope_id       INTEGER NOT NULL REFERENCES envelopes(id) ON DELETE CASCADE,
    person            TEXT NOT NULL CHECK (person IN ('Guilherme', 'Lazia')),
    amount            NUMERIC(12, 2) NOT NULL,
    week_start        DATE NOT NULL,                  -- the Friday that starts the week
    savings_entry_id  INTEGER REFERENCES savings_entries(id) ON DELETE SET NULL,
    created_at        TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS allocations_week ON allocations (week_start);

ALTER TABLE fixed_expenses ADD COLUMN IF NOT EXISTS owner TEXT NOT NULL DEFAULT 'Conjunta'
    CHECK (owner IN ('Guilherme', 'Lazia', 'Conjunta'));
ALTER TABLE fixed_expenses ADD COLUMN IF NOT EXISTS envelope_id INTEGER REFERENCES envelopes(id) ON DELETE SET NULL;

ALTER TABLE transactions ADD COLUMN IF NOT EXISTS envelope_id INTEGER REFERENCES envelopes(id) ON DELETE SET NULL;
ALTER TABLE transactions ADD COLUMN IF NOT EXISTS spent_by TEXT;
ALTER TABLE transactions ADD COLUMN IF NOT EXISTS fixed_expense_id INTEGER REFERENCES fixed_expenses(id) ON DELETE SET NULL;
CREATE INDEX IF NOT EXISTS transactions_envelope ON transactions (envelope_id);

-- A bill or expense split 50/50 is stored as two halves; the second points to the first.
ALTER TABLE transactions ADD COLUMN IF NOT EXISTS split_of INTEGER REFERENCES transactions(id) ON DELETE CASCADE;

-- Bills can also be purchases paid in installments:
--   paylater: Revolut Pay Later, 3 payments (purchase day, +30 and +60 days)
--   card:     Brazilian credit card, N monthly installments
-- `amount` is one installment; the bill ends by itself after the last one.
ALTER TABLE fixed_expenses ADD COLUMN IF NOT EXISTS pay_method TEXT NOT NULL DEFAULT 'recurring'
    CHECK (pay_method IN ('recurring', 'paylater', 'card'));
ALTER TABLE fixed_expenses ADD COLUMN IF NOT EXISTS installments SMALLINT CHECK (installments BETWEEN 2 AND 48);
ALTER TABLE fixed_expenses ADD COLUMN IF NOT EXISTS installments_before SMALLINT NOT NULL DEFAULT 0;  -- paid before it was added here
ALTER TABLE fixed_expenses ADD COLUMN IF NOT EXISTS purchase_total NUMERIC(12, 2);
ALTER TABLE fixed_expenses ADD COLUMN IF NOT EXISTS next_due_start DATE;  -- due date of the first installment paid through the app
ALTER TABLE fixed_expenses ADD COLUMN IF NOT EXISTS finished_on DATE;
