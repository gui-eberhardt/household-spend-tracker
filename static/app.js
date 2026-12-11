"use strict";

const $ = (sel) => document.querySelector(sel);
const euro = (n) => (Number(n) < 0 ? "-€" : "€") + Math.abs(Number(n || 0)).toFixed(2);
const BADGES = {
  alias: "known",
  fuzzy_alias: "known",
  catalogue: "matched",
  new: "new",
  discount: "discount",
};

const state = { config: null, draft: null, tab: "scan" };

// ---------- API ----------

async function api(path, options = {}) {
  const res = await fetch(path, { credentials: "same-origin", ...options });
  if (res.status === 401) {
    showLogin();
    throw new Error("Please log in");
  }
  const body = res.headers.get("content-type")?.includes("json") ? await res.json() : null;
  if (!res.ok) {
    const detail = body?.detail;
    throw new Error(typeof detail === "string" ? detail : "Something went wrong");
  }
  return body;
}

const postJson = (path, data) =>
  api(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(data) });

function toast(message) {
  const el = $("#toast");
  el.textContent = message;
  el.hidden = false;
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => (el.hidden = true), 3500);
}

// ---------- login ----------

function showLogin() {
  $("#app-view").hidden = true;
  $("#login-view").hidden = false;
}

$("#login-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  try {
    await postJson("/api/login", { password: $("#password").value });
    $("#login-error").hidden = true;
    await start();
  } catch (err) {
    $("#login-error").textContent = err.message;
    $("#login-error").hidden = false;
  }
});

// ---------- start ----------

async function loadConfig() {
  state.config = await api("/api/config");
  $("#store-list").innerHTML = state.config.stores.map((s) => `<option value="${esc(s)}">`).join("");
  $("#product-list").innerHTML = state.config.products.map((p) => `<option value="${esc(p.name)}">`).join("");
  const last = localStorageGet("paidBy");
  $("#r-paid-by").innerHTML = state.config.members
    .map((m) => `<option ${m === last ? "selected" : ""}>${esc(m)}</option>`)
    .join("");
  fillMoneySelects();
}

async function start() {
  await loadConfig();
  $("#login-view").hidden = true;
  $("#app-view").hidden = false;
  if (!$("#month").value) $("#month").value = new Date().toISOString().slice(0, 7);
  showTab(state.tab);
}

// ---------- tabs ----------

document.querySelectorAll(".tabbar button").forEach((btn) =>
  btn.addEventListener("click", () => showTab(btn.dataset.tab))
);
$("#month").addEventListener("change", () => showTab(state.tab));

function showTab(tab) {
  state.tab = tab;
  document.querySelectorAll(".tabbar button").forEach((b) => b.classList.toggle("active", b.dataset.tab === tab));
  ["scan", "receipts", "summary", "money"].forEach((t) => ($(`#tab-${t}`).hidden = t !== tab));
  $("#month").style.visibility = tab === "scan" ? "hidden" : "visible";
  if (tab === "receipts") loadReceipts().catch((e) => toast(e.message));
  if (tab === "summary") loadSummary().catch((e) => toast(e.message));
  if (tab === "money") loadMoney().catch((e) => toast(e.message));
}

// ---------- scan ----------

$("#photo").addEventListener("change", onPhoto);
$("#photo-gallery").addEventListener("change", onPhoto);

async function onPhoto(e) {
  const file = e.target.files[0];
  e.target.value = "";
  if (!file) return;
  setScanStep("loading");
  try {
    const blob = await shrinkImage(file);
    const form = new FormData();
    form.append("image", blob, "receipt.jpg");
    const draft = await api("/api/receipts/scan", { method: "POST", body: form });
    renderReview(draft);
    setScanStep("review");
  } catch (err) {
    toast(err.message);
    setScanStep("start");
  }
}

function setScanStep(step) {
  $("#scan-start").hidden = step !== "start";
  $("#scan-loading").hidden = step !== "loading";
  $("#review").hidden = step !== "review";
}

// Resize big phone photos before upload (faster, cheaper, enough for OCR).
async function shrinkImage(file, maxSide = 2000) {
  try {
    const bitmap = await createImageBitmap(file);
    const scale = Math.min(1, maxSide / Math.max(bitmap.width, bitmap.height));
    const canvas = document.createElement("canvas");
    canvas.width = Math.round(bitmap.width * scale);
    canvas.height = Math.round(bitmap.height * scale);
    canvas.getContext("2d").drawImage(bitmap, 0, 0, canvas.width, canvas.height);
    return await new Promise((resolve) => canvas.toBlob(resolve, "image/jpeg", 0.85));
  } catch {
    return file; // browser can't decode it; let the server try
  }
}

function renderReview(draft) {
  state.draft = draft;
  $("#r-store").value = draft.store;
  $("#r-date").value = draft.purchased_on || new Date().toISOString().slice(0, 10);
  $("#r-total").value = draft.total.toFixed(2);
  const dup = $("#duplicate-warning");
  dup.hidden = !draft.possible_duplicate_of;
  dup.textContent = "This looks like a receipt that was already saved (same store, date and total).";
  const missing = [
    draft.total_missing && "the total (using the sum of the lines)",
    draft.date_missing && "the date (using today)",
  ].filter(Boolean);
  const miss = $("#missing-warning");
  miss.hidden = missing.length === 0;
  miss.textContent = `Couldn't see ${missing.join(" or ")} on the photo. Check it, or retake the photo with the whole receipt.`;
  $("#r-items").innerHTML = "";
  draft.items.forEach(addItemRow);
  updateSumCheck();
}

function addItemRow(item) {
  const li = $("#item-template").content.firstElementChild.cloneNode(true);
  const source = item.match_source || "new";
  li.classList.toggle("discount", item.is_discount);
  li.dataset.raw = item.raw_name;
  li.dataset.discount = item.is_discount ? "1" : "";
  li.dataset.quantity = item.quantity ?? 1;
  li.dataset.generic = item.generic_name || "";
  li.querySelector(".raw").textContent = item.raw_name;
  const badge = li.querySelector(".badge");
  badge.textContent = BADGES[source];
  badge.className = `badge ${source}`;

  const category = li.querySelector(".category");
  category.innerHTML = state.config.categories.map((c) => `<option>${esc(c)}</option>`).join("");
  category.value = item.category || "Other";

  const product = li.querySelector(".product");
  product.value = item.product_name || "";
  product.addEventListener("change", () => {
    const known = state.config.products.find((p) => p.name.toLowerCase() === product.value.trim().toLowerCase());
    if (known) {
      category.value = known.category;
      li.dataset.generic = known.generic_name;
    } else {
      li.dataset.generic = product.value.trim();
    }
  });

  const amount = li.querySelector(".amount");
  amount.value = Number(item.line_total).toFixed(2);
  amount.addEventListener("input", updateSumCheck);
  li.querySelector(".remove").addEventListener("click", () => {
    li.remove();
    updateSumCheck();
  });
  $("#r-items").appendChild(li);
}

$("#add-item").addEventListener("click", () => {
  const name = prompt("Line text (as on the receipt):");
  if (!name) return;
  addItemRow({ raw_name: name, product_name: name, line_total: 0, is_discount: false, match_source: "new" });
});

$("#r-total").addEventListener("input", updateSumCheck);

function updateSumCheck() {
  const sum = [...document.querySelectorAll("#r-items .amount")].reduce((acc, el) => acc + Number(el.value || 0), 0);
  const total = Number($("#r-total").value || 0);
  const diff = Math.abs(sum - total);
  const el = $("#sum-check");
  el.textContent =
    diff < 0.05 ? `✓ Lines add up to ${euro(sum)}` : `⚠ Lines add up to ${euro(sum)}, total is ${euro(total)}`;
  el.className = diff < 0.05 ? "muted" : "warning";
}

$("#cancel-review").addEventListener("click", () => setScanStep("start"));

$("#review").addEventListener("submit", async (e) => {
  e.preventDefault();
  const items = [...document.querySelectorAll("#r-items .item")].map((li) => ({
    raw_name: li.dataset.raw,
    quantity: Number(li.dataset.quantity || 1),
    line_total: Number(li.querySelector(".amount").value || 0),
    is_discount: li.dataset.discount === "1",
    product_name: li.querySelector(".product").value.trim() || null,
    generic_name: li.dataset.generic || null,
    category: li.querySelector(".category").value,
  }));
  if (!items.length) return toast("Add at least one line");
  const sum = items.reduce((acc, i) => acc + i.line_total, 0);
  const total = Number($("#r-total").value || 0);
  if (Math.abs(sum - total) >= 0.05 &&
      !confirm(`Lines add up to ${euro(sum)} but the total is ${euro(total)}. Save anyway?`)) return;
  const paidBy = $("#r-paid-by").value;
  try {
    await postJson("/api/receipts", {
      store: $("#r-store").value.trim(),
      purchased_on: $("#r-date").value,
      total: Number($("#r-total").value),
      paid_by: paidBy,
      items,
    });
    localStorageSet("paidBy", paidBy);
    toast("Receipt saved ✓");
    setScanStep("start");
    await loadConfig(); // new products/stores for autocomplete
  } catch (err) {
    toast(err.message);
  }
});

// ---------- receipts ----------

const PALETTE = ["#2dd4bf", "#a78bfa", "#fbbf24", "#38bdf8", "#fb7185", "#a3e635", "#f97316", "#e879f9"];
const STORE_COLORS = {
  Tesco: "#38bdf8", Lidl: "#fbbf24", Aldi: "#60a5fa", "Dunnes Stores": "#a3e635",
  SuperValu: "#fb7185", Centra: "#2dd4bf", Spar: "#f87171",
};
function colorFor(label) {
  if (STORE_COLORS[label]) return STORE_COLORS[label];
  let h = 0;
  for (const ch of String(label)) h = (h * 31 + ch.charCodeAt(0)) >>> 0;
  return PALETTE[h % PALETTE.length];
}
const initials = (name) => String(name).split(/\s+/).map((w) => w[0]).join("").slice(0, 2).toUpperCase();

async function loadReceipts() {
  const receipts = await api(`/api/receipts?month=${$("#month").value}`);
  $("#no-receipts").hidden = receipts.length > 0;
  $("#receipt-list").innerHTML = receipts
    .map(
      (r) => `
      <li><details>
        <summary>
          <span class="store-icon" style="background:${colorFor(r.store)}">${esc(initials(r.store))}</span>
          <div class="info"><strong>${esc(r.store)}</strong><div class="meta">${fmtDate(r.purchased_on)} · ${esc(r.paid_by)} · ${r.items.length} lines</div></div>
          <span class="total">${euro(r.total)}</span>
        </summary>
        <table>${r.items
          .map((i) => `<tr><td>${esc(i.product)}<div class="meta">${esc(i.category)}</div></td><td class="num">${euro(i.line_total)}</td></tr>`)
          .join("")}</table>
        <button class="btn delete" data-id="${r.id}">Delete receipt</button>
      </details></li>`
    )
    .join("");
  document.querySelectorAll("#receipt-list .delete").forEach((btn) =>
    btn.addEventListener("click", async () => {
      if (!confirm("Delete this receipt?")) return;
      try {
        await api(`/api/receipts/${btn.dataset.id}`, { method: "DELETE" });
        toast("Receipt deleted");
        loadReceipts();
      } catch (err) {
        toast(err.message);
      }
    })
  );
}

// ---------- summary ----------

async function loadSummary() {
  const month = $("#month").value;
  const s = await api(`/api/summary?month=${month}`);
  $("#s-total").textContent = euro(s.total);
  $("#s-count").textContent = s.receipts;
  $("#s-per-receipt").textContent = s.receipts ? `${euro(s.total / s.receipts)} per receipt` : "—";
  $("#s-avg").textContent = euro(s.monthly_average);

  const diff = $("#s-diff");
  if (s.monthly_average > 0) {
    const pct = ((s.total - s.monthly_average) / s.monthly_average) * 100;
    diff.textContent = `${pct >= 0 ? "▲" : "▼"} ${Math.abs(pct).toFixed(0)}%`;
    diff.className = `chip ${pct > 0.5 ? "up" : pct < -0.5 ? "down" : ""}`;
  } else {
    diff.textContent = "—";
    diff.className = "chip";
  }

  renderColumns(s.monthly, month);
  renderSplit("#s-person", s.by_person);
  renderBars("#s-store", s.by_store);
  renderBars("#s-category", s.by_category);
  renderBars("#s-products", s.top_products);
}

// Last 6 months as columns; the selected month is highlighted.
function renderColumns(monthly, current) {
  const byMonth = Object.fromEntries(monthly.map((m) => [m.month, Number(m.amount)]));
  const [y, m] = current.split("-").map(Number);
  const months = [];
  for (let i = 5; i >= 0; i--) {
    const d = new Date(y, m - 1 - i, 1);
    const key = `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}`;
    months.push({ key, label: d.toLocaleDateString("en", { month: "short" }), amount: byMonth[key] || 0 });
  }
  const max = Math.max(...months.map((x) => x.amount), 0.01);
  $("#s-monthly").innerHTML = months
    .map(
      (x) => `<div class="col ${x.key === current ? "current" : ""}" title="${x.label}: ${euro(x.amount)}">
        <div class="bar" style="height:${Math.max((x.amount / max) * 100, 4)}%"></div><span>${x.label}</span></div>`
    )
    .join("");
}

function renderSplit(sel, rows) {
  const total = rows.reduce((a, r) => a + Number(r.amount), 0);
  if (!rows.length || total <= 0) {
    $(sel).innerHTML = `<p class="muted small">No data</p>`;
    return;
  }
  const colors = [ "#2dd4bf", "#a78bfa", "#fbbf24", "#38bdf8" ];
  $(sel).innerHTML = `
    <div class="track">${rows.map((r, i) => `<div style="width:${(Number(r.amount) / total) * 100}%;background:${colors[i % colors.length]}"></div>`).join("")}</div>
    <div class="legend">${rows
      .map((r, i) => `<span><i style="background:${colors[i % colors.length]}"></i>${esc(r.label)} <b>${euro(r.amount)}</b>
        <span class="muted">${Math.round((Number(r.amount) / total) * 100)}%</span></span>`)
      .join("")}</div>`;
}

function renderBars(sel, rows) {
  const max = Math.max(...rows.map((r) => Math.abs(Number(r.amount))), 0.01);
  $(sel).innerHTML = rows.length
    ? rows
        .map((r) => {
          const negative = Number(r.amount) < 0;
          const color = negative ? "#fb7185" : colorFor(r.label);
          return `<li><span>${esc(r.label)}</span><span class="amount">${euro(r.amount)}</span>
            <div class="track"><div class="fill" style="width:${(Math.abs(Number(r.amount)) / max) * 100}%;background:${color}"></div></div></li>`;
        })
        .join("")
    : `<li class="muted small">No data</li>`;
}

// ---------- money: envelopes, payday, bills, goals ----------

const OWNERS = ["Guilherme", "Lazia", "Conjunta"];
const ownerLabel = (o) => (o === "Conjunta" ? "Joint" : o);
const money = (n, ccy = "EUR") => {
  const v = Number(n || 0);
  const sign = v < 0 ? "-" : "";
  return `${sign}${ccy === "BRL" ? "R$" : "€"}${Math.abs(v).toLocaleString("en-IE", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
};
const today = () => {
  const d = new Date();
  return new Date(d.getTime() - d.getTimezoneOffset() * 60000).toISOString().slice(0, 10);
};
state.owner = localStorageGet("owner") || "Conjunta";
state.envelopes = [];
state.goals = [];

const isJoint = () => state.owner === "Conjunta";
// Who is paying when the joint view is open: the last person used on this phone.
const defaultPerson = () =>
  isJoint() ? localStorageGet("paidBy") || state.config.members[0] : state.owner;

function fillMoneySelects() {
  const c = state.config;
  document.querySelectorAll(".member-select").forEach((sel) => {
    sel.innerHTML = c.members.map((m) => `<option>${esc(m)}</option>`).join("");
  });
  document.querySelectorAll(".paidby-select").forEach((sel) => {
    sel.innerHTML = c.members.map((m) => `<option value="${esc(m)}">${esc(m)}</option>`).join("") +
      `<option value="Split">Split 50/50</option>`;
  });
  const accounts = `<option value="">—</option>` +
    c.accounts.map((a) => `<option value="${a.id}">${esc(a.name)} (${esc(a.currency)})</option>`).join("");
  document.querySelectorAll(".account-select").forEach((sel) => (sel.innerHTML = accounts));
  $("#fixed-category").innerHTML = c.fixed_categories.map((x) => `<option>${esc(x)}</option>`).join("");
  $("#source-list").innerHTML = [...new Set(c.income_sources.map((x) => x.source))]
    .map((x) => `<option value="${esc(x)}">`).join("");
  $("#env-owner").innerHTML = [...c.members, "Conjunta"].map((o) => `<option value="${o}">${ownerLabel(o)}</option>`).join("");
  document.querySelectorAll("#income-form [name=received_on]").forEach((el) => (el.value ||= today()));
  renderOwnerSwitch();
  updateFixedMethod();
}

function renderOwnerSwitch() {
  const owners = ["Conjunta", ...state.config.members];
  $("#owner-switch").innerHTML = owners
    .map((o) => `<button type="button" role="tab" data-owner="${o}" class="${o === state.owner ? "active" : ""}">${ownerLabel(o)}</button>`)
    .join("");
  document.querySelectorAll("#owner-switch button").forEach((b) =>
    b.addEventListener("click", () => {
      state.owner = b.dataset.owner;
      localStorageSet("owner", state.owner);
      renderOwnerSwitch();
      loadMoney().catch((e) => toast(e.message));
    }));
}

// Form → JSON: empty strings become null, numbers become numbers.
function formData(form, numeric = []) {
  const data = {};
  for (const [k, v] of new FormData(form).entries()) {
    const val = String(v).trim();
    data[k] = val === "" ? null : numeric.includes(k) ? Number(val) : val;
  }
  return data;
}

async function loadMoney() {
  const month = $("#month").value;
  const t = today();
  const view = isJoint() ? "joint" : "person";
  document.querySelectorAll("#tab-money [data-view]").forEach((el) => (el.hidden = el.dataset.view !== view));

  const requests = [
    api(`/api/envelopes?on=${t}`),
    api(`/api/spending?on=${t}`),
    api("/api/fixed-expenses"),
    api("/api/goals"),
    isJoint() ? api(`/api/money/summary?month=${month}`) : api(`/api/week?person=${state.owner}&on=${t}`),
    isJoint() ? null : api(`/api/incomes?month=${month}`),
  ];
  const [envData, spending, fixed, goals, extra, incomes] = await Promise.all(requests);
  state.envelopes = envData.envelopes;
  state.goals = goals;

  renderEnvelopes(envData);
  renderSpending(spending);
  renderFixed(fixed);
  renderGoals(goals);
  fillEnvelopeSelects();
  if (isJoint()) {
    renderMoneySummary(extra);
    renderContrib(envData.envelopes);
  } else {
    renderPayday(extra);
    renderIncomes(incomes);
  }
}

// ----- envelopes -----

const shortDate = (iso) => new Date(iso + "T00:00:00").toLocaleDateString("en-IE", { weekday: "short", day: "numeric", month: "short" });

async function renderEnvelopes(data) {
  $("#env-title").textContent = `${ownerLabel(state.owner)} · ${shortDate(data.week_start)} – ${shortDate(data.week_end)}`;
  const none = data.envelopes.length === 0;
  $("#env-setup").hidden = !none;
  $("#env-week").hidden = none;
  if (none) {
    const suggested = await api("/api/envelopes/suggested");
    $("#env-suggested").innerHTML = suggested.map((e) => `
      <li><div><strong>${esc(e.name)}</strong><div class="muted small">${ownerLabel(e.owner)} · per ${e.period === "weekly" ? "week" : "month"}</div></div>
      <span class="amount">${Object.entries(e.plans).map(([p, v]) => `${p[0]} ${money(v)}`).join(" + ")}</span></li>`).join("");
    return;
  }

  const mine = data.envelopes.filter((e) => e.owner === state.owner);
  $("#env-grid").innerHTML = mine.length
    ? mine.map(envCard).join("")
    : `<p class="muted small">No envelopes for ${ownerLabel(state.owner)} yet.</p>`;
  document.querySelectorAll("#env-grid [data-env]").forEach((card) =>
    card.addEventListener("click", () => openEnvDialog(state.envelopes.find((e) => e.id === Number(card.dataset.env)))));
}

function envCard(e) {
  const per = e.period === "weekly" ? "wk" : "mo";
  const planTotal = Object.values(e.plans).reduce((a, b) => a + b, 0);
  let fill, color, sub;
  if (e.kind === "savings") {
    const pct = e.goal_id ? e.goal_pct : null;
    fill = pct ?? (e.balance > 0 ? 100 : 0);
    color = "var(--teal)";
    sub = e.goal_id ? `${Math.round(pct)}% of ${money(e.goal_target)}` : `plan ${money(planTotal)}/${per}`;
  } else {
    const available = e.balance + e.spent_week;
    fill = available > 0 ? Math.max(0, (e.balance / available) * 100) : 0;
    color = e.balance < 0 ? "var(--rose)" : fill < 25 ? "var(--amber)" : "var(--teal)";
    sub = `${money(e.spent_week)} spent · plan ${money(planTotal)}/${per}`;
  }
  const who = isJoint() && Object.keys(e.allocated_week_by_person).length
    ? `<span class="muted small">${Object.entries(e.allocated_week_by_person).map(([p, v]) => `${p} ${money(v)}`).join(" · ")}</span>`
    : "";
  return `
    <button type="button" class="env-card kind-${e.kind}" data-env="${e.id}">
      <span class="env-name">${esc(e.name)}${e.receives_receipts ? ' <i class="tag">receipts</i>' : ""}</span>
      <span class="env-left ${e.balance < 0 ? "negative" : ""}">${money(e.balance)}</span>
      <span class="muted small">${e.kind === "savings" ? "saved" : "left"}</span>
      <div class="track"><div class="fill" style="width:${Math.min(100, fill)}%;background:${color}"></div></div>
      <span class="muted small">${sub}</span>
      ${who}
    </button>`;
}

function fillEnvelopeSelects() {
  const groups = [state.owner, ...OWNERS.filter((o) => o !== state.owner)];
  $("#spend-envelope").innerHTML = groups
    .map((o) => {
      const list = state.envelopes.filter((e) => e.owner === o && e.kind !== "savings");
      return list.length
        ? `<optgroup label="${ownerLabel(o)}">${list.map((e) => `<option value="${e.id}">${esc(e.name)}</option>`).join("")}</optgroup>`
        : "";
    })
    .join("");
  const bills = state.envelopes.filter((e) => e.owner === state.owner);
  $("#fixed-envelope").innerHTML = `<option value="">—</option>` +
    bills.sort((a, b) => (a.kind === "bills" ? -1 : 0) - (b.kind === "bills" ? -1 : 0))
      .map((e) => `<option value="${e.id}">${esc(e.name)}</option>`).join("");
  $("#env-goal").innerHTML = `<option value="">—</option>` +
    state.goals.filter((g) => g.currency === "EUR").map((g) => `<option value="${g.id}">${esc(g.name)}</option>`).join("");
}

$("#env-setup-btn").addEventListener("click", async () => {
  try {
    await postJson("/api/envelopes/setup", {});
    toast("Envelopes ready ✓");
    loadMoney();
  } catch (err) {
    toast(err.message);
  }
});

// ----- envelope dialog (new / edit) -----

function renderPlanInputs(owner, plans = {}) {
  const people = owner === "Conjunta" ? state.config.members : [owner];
  $("#env-plans").innerHTML = people
    .map((p) => `<label>${people.length > 1 ? `${esc(p)} puts in` : "Amount"} (€)
      <input type="number" step="0.01" min="0" inputmode="decimal" data-plan="${esc(p)}" value="${plans[p] ?? ""}"></label>`)
    .join("");
}

function currentPlans() {
  const plans = {};
  document.querySelectorAll("#env-plans [data-plan]").forEach((el) => {
    if (el.value !== "") plans[el.dataset.plan] = Number(el.value);
  });
  return plans;
}

function openEnvDialog(e) {
  const f = $("#env-form");
  f.reset();
  $("#env-dialog-title").textContent = e ? e.name : "New envelope";
  f.id.value = e?.id ?? "";
  f.name.value = e?.name ?? "";
  f.owner.value = e?.owner ?? state.owner;
  f.kind.value = e?.kind ?? "variable";
  f.period.value = e?.period ?? "weekly";
  f.goal_id.value = e?.goal_id ?? "";
  f.receives_receipts.checked = !!e?.receives_receipts;
  renderPlanInputs(f.owner.value, e?.plans);
  $("#env-archive").hidden = !e;
  $("#env-dialog").showModal();
}

$("#env-new").addEventListener("click", () => openEnvDialog(null));
$("#env-owner").addEventListener("change", (ev) => renderPlanInputs(ev.target.value, currentPlans()));

$("#env-form").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  const f = ev.target;
  const body = {
    name: f.name.value.trim(),
    owner: f.owner.value,
    kind: f.kind.value,
    period: f.period.value,
    goal_id: f.goal_id.value ? Number(f.goal_id.value) : null,
    receives_receipts: f.receives_receipts.checked,
    plans: currentPlans(),
  };
  try {
    if (f.id.value) {
      await api(`/api/envelopes/${f.id.value}`, {
        method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
      });
    } else {
      await postJson("/api/envelopes", body);
    }
    $("#env-dialog").close();
    toast("Saved ✓");
    loadMoney();
  } catch (err) {
    toast(err.message);
  }
});

$("#env-archive").addEventListener("click", async () => {
  const f = $("#env-form");
  if (!confirm(`Archive "${f.name.value}"? Its past spending is kept.`)) return;
  try {
    await api(`/api/envelopes/${f.id.value}`, { method: "DELETE" });
    $("#env-dialog").close();
    loadMoney();
  } catch (err) {
    toast(err.message);
  }
});

document.querySelectorAll("dialog [data-close]").forEach((b) =>
  b.addEventListener("click", () => b.closest("dialog").close()));

// ----- expenses -----

$("#spend-open").addEventListener("click", () => {
  const f = $("#spend-form");
  f.reset();
  f.occurred_on.value = today();
  f.spent_by.value = isJoint() ? "Split" : state.owner;
  $("#spend-dialog").showModal();
  f.amount.focus();
});

$("#spend-form").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  try {
    const body = formData(ev.target, ["amount", "envelope_id"]);
    await postJson("/api/spending", body);
    if (body.spent_by !== "Split") localStorageSet("paidBy", body.spent_by);
    $("#spend-dialog").close();
    toast("Expense saved ✓");
    loadMoney();
  } catch (err) {
    toast(err.message);
  }
});

function renderSpending(lines) {
  const mine = lines.filter((l) => l.owner === state.owner);
  $("#spend-list").innerHTML = mine.length
    ? mine.map((l) => `
      <li>
        <div><strong>${esc(l.description)}</strong><div class="muted small">${esc(l.envelope)} · ${esc(l.spent_by || "")} · ${fmtDate(l.occurred_on)}${l.source === "receipt" ? " · receipt" : ""}${l.is_split || l.split_of ? ' · <span class="tag">split</span>' : ""}</div></div>
        <span class="amount">${money(-l.amount)}</span>
        ${l.source === "manual" ? `<button type="button" class="icon-btn" data-del-spend="${l.id}" aria-label="Delete">✕</button>` : `<span class="icon-btn"></span>`}
      </li>`).join("")
    : `<li class="muted small">Nothing spent from these envelopes this week.</li>`;
  document.querySelectorAll("[data-del-spend]").forEach((b) =>
    b.addEventListener("click", () => removeThing(`/api/spending/${b.dataset.delSpend}`, "Delete this expense?")));
}

// ----- payday -----

function renderPayday(w) {
  $("#pd-income").textContent = money(w.income);
  $("#pd-allocated").textContent = money(w.allocated);
  const avail = $("#pd-available");
  avail.textContent = money(w.available);
  avail.classList.toggle("negative", w.available < 0);

  $("#pd-lines").innerHTML = w.suggestions.length
    ? w.suggestions.map((s) => `
      <li>
        <div><strong>${esc(s.envelope)}</strong><div class="muted small">${ownerLabel(s.owner)}${s.kind === "savings" ? " · savings" : ""}</div></div>
        <input class="alloc-input" type="number" step="0.01" inputmode="decimal" data-env="${s.envelope_id}" value="${s.amount.toFixed(2)}" aria-label="Amount for ${esc(s.envelope)}">
      </li>`).join("")
    : `<li class="muted small">${w.allocations.length ? "Everything planned for this week has a job ✓" : "No plans to split yet — set amounts in your envelopes."}</li>`;
  $("#pd-submit").hidden = w.suggestions.length === 0;
  const total = w.suggestions.reduce((a, s) => a + s.amount, 0);
  $("#pd-submit").textContent = `Split ${money(total)} by plan`;
  document.querySelectorAll("#pd-lines .alloc-input").forEach((el) =>
    el.addEventListener("input", () => {
      const sum = [...document.querySelectorAll("#pd-lines .alloc-input")].reduce((a, i) => a + Number(i.value || 0), 0);
      $("#pd-submit").textContent = `Split ${money(sum)}`;
    }));

  $("#pd-done").innerHTML = w.allocations.map((a) => `
    <li>
      <div><strong>${esc(a.envelope)}</strong><div class="muted small">${ownerLabel(a.owner)} · split this week</div></div>
      <span class="amount">${money(a.amount)}</span>
      <button type="button" class="icon-btn" data-del-alloc="${a.id}" aria-label="Undo">✕</button>
    </li>`).join("");
  document.querySelectorAll("[data-del-alloc]").forEach((b) =>
    b.addEventListener("click", () => removeThing(`/api/allocations/${b.dataset.delAlloc}`, "Undo this split?")));
}

$("#payday-form").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  const lines = [...document.querySelectorAll("#pd-lines .alloc-input")]
    .map((el) => ({ envelope_id: Number(el.dataset.env), amount: Number(el.value || 0) }))
    .filter((l) => l.amount !== 0);
  if (!lines.length) return;
  try {
    await postJson("/api/allocations", { person: state.owner, on: today(), lines });
    toast("Money split ✓");
    loadMoney();
  } catch (err) {
    toast(err.message);
  }
});

function renderContrib(envelopes) {
  const totals = {};
  envelopes.filter((e) => e.owner === "Conjunta").forEach((e) =>
    Object.entries(e.allocated_week_by_person).forEach(([p, v]) => (totals[p] = (totals[p] || 0) + v)));
  renderSplit("#contrib-split", Object.entries(totals).map(([label, amount]) => ({ label, amount })));
}

// ----- monthly summary (joint view) -----

function renderMoneySummary(s) {
  const e = s.eur;
  const left = $("#m-leftover");
  left.textContent = money(e.leftover);
  left.classList.toggle("negative", e.leftover < 0);
  $("#m-income").textContent = money(e.income);
  $("#m-spent").textContent = money(e.spent);
  $("#m-saved").textContent = money(e.saved);

  const rate = e.savings_rate;
  $("#m-rate").textContent = rate == null ? "—" : `${Math.round(rate * 100)}%`;
  const bar = $("#m-rate-bar");
  bar.style.width = `${Math.min(100, Math.max(0, (rate || 0) / 0.2) * 100)}%`;
  bar.style.background = (rate || 0) >= 0.2 ? "var(--teal)" : "var(--amber)";

  $("#m-fixed").textContent = money(s.fixed.eur.total);
  $("#m-fixed-count").textContent = `${s.fixed.eur.bills} bill${s.fixed.eur.bills === 1 ? "" : "s"} per month`;
  $("#m-brl").textContent = money(s.brl_saved_total, "BRL");
  $("#m-fx").textContent = s.avg_fx_brl ? `avg rate this month R$${s.avg_fx_brl.toFixed(2)}/€` : "all goals";

  if (e.income <= 0) {
    $("#m-split").innerHTML = `<p class="muted small">Add this month's pay in each person's tab to see the plan.</p>`;
  } else {
    const t = e.targets;
    const parts = [
      ["Essentials 50%", t.needs, "#38bdf8"],
      ["Everything else 30%", t.wants, "#a78bfa"],
      ["Savings 20%", t.savings, "#2dd4bf"],
    ];
    $("#m-split").innerHTML = `
      <div class="track">${parts.map(([, v, c]) => `<div style="width:${(v / e.income) * 100}%;background:${c}"></div>`).join("")}</div>
      <div class="legend">${parts.map(([l, v, c]) => `<span><i style="background:${c}"></i>${l} <b>${money(v)}</b></span>`).join("")}</div>
      <p class="muted small note">Fixed bills use ${Math.round((s.fixed.eur.total / e.income) * 100)}% of this income.</p>`;
  }
}

// ----- income (personal views) -----

function renderIncomes(incomes) {
  const mine = incomes.filter((i) => i.person === state.owner);
  $("#income-form [name=person]").value = state.owner;
  $("#m-incomes").innerHTML = mine.length
    ? mine.map((i) => `
      <li>
        <div><strong>${esc(i.source)}</strong><div class="muted small">${fmtDate(i.received_on)}${i.account ? " · " + esc(i.account) : ""}</div></div>
        <span class="amount">${money(i.amount, i.currency)}</span>
        <button type="button" class="icon-btn" data-del-income="${i.id}" aria-label="Delete">✕</button>
      </li>`).join("")
    : `<li class="muted small">No pay recorded this month.</li>`;
  document.querySelectorAll("[data-del-income]").forEach((b) =>
    b.addEventListener("click", () => removeThing(`/api/incomes/${b.dataset.delIncome}`, "Delete this pay?")));
}

// ----- fixed bills -----

function renderFixed(all) {
  const bills = all.filter((f) => f.owner === state.owner);
  $("#fixed-form [name=owner]").value = state.owner;
  $("#m-fixed-list").innerHTML = bills.length
    ? bills.map((f) => {
        const inst = f.pay_method !== "recurring" && f.installments;
        const method = f.pay_method === "paylater" ? "Pay Later" : "card";
        const meta = inst
          ? `${method} · ${f.paid_count}/${f.installments} paid · next ${fmtDate(f.next_due)} · ${money(f.remaining_amount, f.currency)} left`
          : `${f.due_day ? `day ${f.due_day}` : esc(f.category)}${f.paid_on ? ` · <span class="ok">paid ${fmtDate(f.paid_on)}</span>` : ""}`;
        const canPay = f.active && (inst ? f.next_no : !f.paid_on);
        return `
      <li class="${f.active ? "" : "paused"}">
        <div><strong>${esc(f.name)}</strong><div class="muted small">${meta}${f.envelope ? " · " + esc(f.envelope) : ""}${f.active ? "" : " · paused"}</div></div>
        <span class="amount">${money(inst ? f.next_amount : f.amount, f.currency)}</span>
        ${canPay ? `<button type="button" class="chip-btn" data-pay-fixed="${f.id}">${inst ? `Pay ${f.next_no}/${f.installments}` : "Pay"}</button>` : ""}
        ${inst ? "" : `<button type="button" class="icon-btn" data-toggle-fixed="${f.id}" aria-label="${f.active ? "Pause" : "Resume"}">${f.active ? "❚❚" : "▶"}</button>`}
        <button type="button" class="icon-btn" data-del-fixed="${f.id}" aria-label="Delete">✕</button>
      </li>`;
      }).join("")
    : `<li class="muted small">No bills yet — add rent, phone, subscriptions…</li>`;

  document.querySelectorAll("[data-pay-fixed]").forEach((b) =>
    b.addEventListener("click", () => openPayDialog(bills.find((x) => x.id === Number(b.dataset.payFixed)))));
  document.querySelectorAll("[data-toggle-fixed]").forEach((b) =>
    b.addEventListener("click", async () => {
      const f = bills.find((x) => x.id === Number(b.dataset.toggleFixed));
      const body = {
        name: f.name, category: f.category, amount: f.amount, currency: f.currency, due_day: f.due_day,
        account_id: f.account_id, active: !f.active, owner: f.owner, envelope_id: f.envelope_id,
      };
      try {
        await api(`/api/fixed-expenses/${f.id}`, {
          method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
        });
        loadMoney();
      } catch (err) {
        toast(err.message);
      }
    }));
  document.querySelectorAll("[data-del-fixed]").forEach((b) =>
    b.addEventListener("click", () => removeThing(`/api/fixed-expenses/${b.dataset.delFixed}`, "Delete this bill?")));
}

function openPayDialog(bill) {
  const f = $("#pay-form");
  f.reset();
  const inst = bill.pay_method !== "recurring" && bill.installments;
  $("#pay-title").textContent = inst ? `Pay ${bill.name} ${bill.next_no}/${bill.installments}` : `Pay ${bill.name}`;
  f.id.value = bill.id;
  f.amount.value = Number(inst ? bill.next_amount : bill.amount).toFixed(2);
  f.paid_on.value = today();
  f.paid_by.value = bill.owner === "Conjunta" ? "Split" : bill.owner;
  $("#pay-hint").textContent = bill.envelope
    ? `Comes out of the ${bill.envelope} envelope. Split 50/50 records half for each of you.`
    : "This bill isn't linked to an envelope, so no envelope balance changes.";
  $("#pay-dialog").showModal();
}

$("#pay-form").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  const f = ev.target;
  try {
    await postJson(`/api/fixed-expenses/${f.id.value}/pay`, {
      paid_on: f.paid_on.value, paid_by: f.paid_by.value, amount: Number(f.amount.value),
    });
    $("#pay-dialog").close();
    toast("Marked as paid ✓");
    loadMoney();
  } catch (err) {
    toast(err.message);
  }
});

// ----- goals -----

function renderGoals(goals) {
  const list = $("#m-goals");
  list.innerHTML = goals.length ? "" : `<li class="muted small">No goals yet. Start with an emergency fund (3–6 months of costs).</li>`;
  for (const g of goals) {
    const li = $("#goal-template").content.firstElementChild.cloneNode(true);
    li.querySelector(".g-name").textContent = g.name;
    const meta = [`${money(g.saved, g.currency)} of ${money(g.target_amount, g.currency)}`];
    if (g.deadline) meta.push(`by ${new Date(g.deadline + "T00:00:00").toLocaleDateString("en-IE", { month: "short", year: "numeric" })}`);
    if (g.monthly_needed) meta.push(`${money(g.monthly_needed, g.currency)}/month to make it`);
    li.querySelector(".g-meta").textContent = meta.join(" · ");
    li.querySelector(".g-pct").textContent = `${Math.round(g.pct)}%`;
    const fill = li.querySelector(".fill");
    fill.style.width = `${Math.min(100, Math.max(0, g.pct))}%`;
    fill.style.background = g.currency === "BRL" ? "var(--amber)" : "var(--teal)";
    li.querySelector(".g-people").textContent = g.by_person.map((p) => `${ownerLabel(p.person)} ${money(p.amount, g.currency)}`).join(" · ");

    const form = li.querySelector(".entry-form");
    form.querySelector(".owner-select").innerHTML = OWNERS.map((o) => `<option value="${o}">${ownerLabel(o)}</option>`).join("");
    form.querySelector(".owner-select").value = state.owner;
    form.querySelector("[name=entry_on]").value = today();
    form.querySelector("[name=amount]").placeholder = g.currency === "BRL" ? "R$ that arrived" : "€";
    li.querySelector(".eur-sent").hidden = g.currency !== "BRL";
    form.addEventListener("submit", async (ev) => {
      ev.preventDefault();
      const body = formData(form, ["amount", "amount_eur_sent"]);
      if (g.currency !== "BRL") delete body.amount_eur_sent;
      try {
        await postJson(`/api/goals/${g.id}/entries`, body);
        toast("Saved ✓");
        loadMoney();
      } catch (err) {
        toast(err.message);
      }
    });

    const details = li.querySelector("details");
    details.addEventListener("toggle", async () => {
      if (!details.open) return;
      const entries = await api(`/api/goals/${g.id}/entries`).catch(() => []);
      const ul = li.querySelector(".g-entries");
      ul.innerHTML = entries.map((e) => `
        <li>
          <div><strong>${ownerLabel(e.person || "Conjunta")}</strong><div class="muted small">${fmtDate(e.entry_on)}${e.amount_eur_sent ? ` · ${money(e.amount_eur_sent)} sent @ ${Number(e.fx_rate).toFixed(2)}` : ""}${e.note ? " · " + esc(e.note) : ""}</div></div>
          <span class="amount">${money(e.amount, e.currency)}</span>
          <button type="button" class="icon-btn" data-del-entry="${e.id}" aria-label="Delete">✕</button>
        </li>`).join("");
      ul.querySelectorAll("[data-del-entry]").forEach((b) =>
        b.addEventListener("click", () => removeThing(`/api/savings-entries/${b.dataset.delEntry}`, "Delete this entry?")));
    });
    li.querySelector(".g-delete").addEventListener("click", () =>
      removeThing(`/api/goals/${g.id}`, `Delete the goal "${g.name}" and all its entries?`));
    list.appendChild(li);
  }
}

async function removeThing(path, question) {
  if (!confirm(question)) return;
  try {
    await api(path, { method: "DELETE" });
    toast("Done");
    loadMoney();
  } catch (err) {
    toast(err.message);
  }
}

function moneyForm(selector, path, numeric, afterReset) {
  $(selector).addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const form = ev.target;
    try {
      await postJson(path, formData(form, numeric));
      form.reset();
      afterReset?.();
      form.closest("details").open = false;
      toast("Saved ✓");
      await loadConfig(); // new sources / accounts for the dropdowns
      loadMoney();
    } catch (err) {
      toast(err.message);
    }
  });
}

// Bill form: show the fields for the chosen payment method.
const METHOD_HINTS = {
  recurring: "",
  paylater: "Split into 3 payments: today, +30 and +60 days. The first one is recorded now; it disappears after the third.",
  card: "Split into equal monthly installments. It disappears after the last one is paid.",
};
function updateFixedMethod() {
  const f = $("#fixed-form");
  const method = f.pay_method.value;
  f.querySelectorAll("[data-for]").forEach((label) => {
    const show = label.dataset.for.split(" ").includes(method);
    label.hidden = !show;
    label.querySelectorAll("input, select").forEach((el) => (el.disabled = !show));
  });
  $("#first-due-label").textContent = method === "card" ? "Next installment on" : "Purchase date";
  if (method !== "recurring" && !f.first_due.value) f.first_due.value = today();
  f.currency.value = method === "card" ? "BRL" : "EUR";
  if (method === "paylater") f.first_paid_by.value = defaultPerson();
  $("#fixed-hint").textContent = METHOD_HINTS[method];
}
$("#fixed-method").addEventListener("change", updateFixedMethod);

// Hidden fields (person / owner) are filled from the open tab right before sending.
$("#income-form").addEventListener("submit", (ev) => (ev.target.person.value = state.owner), true);
$("#fixed-form").addEventListener("submit", (ev) => (ev.target.owner.value = state.owner), true);
moneyForm("#income-form", "/api/incomes", ["amount"]);
moneyForm("#fixed-form", "/api/fixed-expenses",
  ["amount", "due_day", "envelope_id", "purchase_total", "installments", "installments_before"], updateFixedMethod);
moneyForm("#goal-form", "/api/goals", ["target_amount", "account_id"]);

// ---------- helpers ----------

function esc(value) {
  return String(value ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
}

function fmtDate(iso) {
  return new Date(iso + "T00:00:00").toLocaleDateString(undefined, { day: "numeric", month: "short" });
}

function localStorageGet(key) {
  try { return localStorage.getItem(key); } catch { return null; }
}
function localStorageSet(key, value) {
  try { localStorage.setItem(key, value); } catch { /* private mode */ }
}

start().catch(() => showLogin());
