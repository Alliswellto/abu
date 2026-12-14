const names = {
  buy: "买入", sell: "卖出", open_long: "开多", open_short: "开空",
  close_long: "平多", close_short: "平空",
};
const actions = {spot: ["buy", "sell"], perp: ["open_long", "open_short", "close_long", "close_short"]};
const money = new Intl.NumberFormat("zh-CN", {minimumFractionDigits: 2, maximumFractionDigits: 2});
const units = new Intl.NumberFormat("zh-CN", {maximumFractionDigits: 8});
const pendingKey = "abu.paper.pending-order.v1";
let root, form, quantity, account, current, busy = false, pending = null, revision = 0;
let action = "buy";
const field = id => root.querySelector("#ticket-" + id);
const say = message => { field("message").textContent = message; };

function init() {
  root = document.getElementById("paper");
  root.innerHTML = `
    <header class="ticket-head"><h2>模拟交易</h2><span id="ticket-pair"></span></header>
    <form id="ticket-form">
      <div id="ticket-entry"><div id="ticket-actions" role="group" aria-label="交易方向"></div>
      <label for="ticket-qty">数量</label>
      <div class="qty-box"><input id="ticket-qty" placeholder="0.00" inputmode="decimal"
        autocomplete="off" required maxlength="21" pattern="[0-9]{1,12}([.][0-9]{1,8})?">
        <b id="ticket-unit"></b></div>
      <dl class="ticket-values"><div><dt id="ticket-estimate-label">预估金额</dt><dd id="ticket-estimate"></dd></div>
        <div><dt>可用模拟资金</dt><dd id="ticket-cash">—</dd></div>
        <div><dt id="ticket-held-label"></dt><dd id="ticket-held">—</dd></div></dl>
      <button id="ticket-submit" type="submit" disabled></button></div>
      <p id="ticket-pending" role="status" hidden></p>
      <button id="ticket-retry" type="button" hidden>重试此笔模拟订单</button>
      <p id="ticket-message" role="status"></p>
      <p id="ticket-account-error" role="status" hidden>暂时无法读取账户，正在重试。</p>
    </form>
    <details class="ticket-history"><summary>最近模拟成交</summary><ol id="ticket-fills"></ol></details>
    <p class="ticket-note" id="ticket-note"></p>`;
  form = field("form");
  quantity = field("qty");
  try {
    pending = JSON.parse(sessionStorage.getItem(pendingKey));
  } catch {
    // Submission also checks storage availability before sending any order.
    pending = null;
  }
  quantity.addEventListener("input", () => { say(""); update(); });
  form.addEventListener("submit", submit);
  field("retry").addEventListener("click", () => {
    if (current?.tradable && !root.hidden && pending && !busy) sendOrder(pending);
  });
  loadAccount();
  setInterval(() => { if (!document.hidden && !busy && root.offsetWidth) loadAccount(); }, 15000);
}

async function loadAccount() {
  const seq = ++revision;
  try {
    const response = await fetch("/api/account", {cache: "no-store"});
    if (!response.ok) throw Error();
    const next = await response.json();
    if (seq !== revision) return;
    account = next;
    field("account-error").hidden = true;
    const confirmed = pending && account.fills.find(fill => fill.id === pending.id);
    if (confirmed) finishOrder(confirmed);
    field("fills").replaceChildren(...account.fills.map(fill => {
      const li = document.createElement("li");
      const stamp = new Date(fill.ts).toLocaleString("zh-CN", {hour12: false});
      li.textContent = `${stamp} · ${names[fill.action]} ${units.format(fill.quantity)} ${fill.symbol} @ ${money.format(fill.price)}`;
      return li;
    }));
    if (!account.fills.length) field("fills").textContent = "暂无模拟成交";
  } catch {
    if (seq !== revision) return;
    account = null;
    field("account-error").hidden = false;
  }
  update();
}

function chooseAction(value) {
  action = value;
  say("");
  update();
}

function update() {
  if (!current) return;
  const {market, symbol, quote} = current;
  const fresh = quote?.price > 0 && Date.now() - quote.ts <= 60000;
  const amount = Number(quantity.value);
  const opening = action.startsWith("open_");
  const side = market === "spot" ? "spot" : action.split("_")[1];
  const position = account?.positions[side + ":" + symbol];
  field("cash").textContent = account ? money.format(account.cash) + " USDT" : "—";
  field("held-label").textContent = {spot: "现货持仓", long: "合约多仓", short: "合约空仓"}[side];
  field("held").textContent = account ? units.format(position?.qty || 0) + " " + symbol : "—";
  field("estimate-label").textContent = opening ? "预估保证金（1×）" : "预估成交金额";
  field("estimate").textContent = fresh && amount > 0 ? money.format(amount * quote.price) + " USDT" : "—";
  const submitButton = field("submit");
  submitButton.textContent = busy ? "正在提交…" : "模拟" + names[action] + " " + symbol;
  field("entry").hidden = !current.tradable;
  field("note").hidden = !current.tradable;
  submitButton.disabled = !current.tradable || busy || !!pending || !account || !fresh || !quantity.validity.valid || !(amount > 0);
  field("retry").hidden = !current.tradable || !pending || busy;
  field("pending").hidden = !pending || busy;
  if (pending) {
    field("pending").textContent = `上笔模拟订单待确认 · ${names[pending.action]} ${pending.quantity} ${pending.symbol}`;
  }
  quantity.disabled = busy;
  for (const button of field("actions").children) {
    button.setAttribute("aria-pressed", String(button.value === action));
    button.disabled = busy;
  }
}

function clearPending() {
  sessionStorage.removeItem(pendingKey);
  pending = null;
}

function finishOrder(fill) {
  clearPending();
  if (fill.market === current?.market && fill.symbol === current?.symbol) quantity.value = "";
  say(`模拟成交 · ${names[fill.action]} ${units.format(fill.quantity)} ${fill.symbol}，成交价 ${money.format(fill.price)} USDT`);
}

function submit(event) {
  event.preventDefault();
  if (!current.tradable || root.hidden || busy || pending || field("submit").disabled) return;
  const {market, symbol} = current;
  const order = {id: crypto.randomUUID(), market, symbol, action, quantity: quantity.value};
  try {
    sessionStorage.setItem(pendingKey, JSON.stringify(order));
  } catch {
    say("浏览器无法保存订单编号，请允许此页面使用会话存储后重试。");
    return;
  }
  pending = order;
  sendOrder(order);
}

async function sendOrder(order) {
  busy = true;
  ++revision;
  say("");
  update();
  try {
    const response = await fetch("/api/orders", {
      method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(order),
    });
    const result = await response.json();
    if (!response.ok) {
      if (response.status === 400) clearPending();
      throw Error(result.error || "提交失败，请重试。");
    }
    finishOrder(result);
    await loadAccount();
  } catch (error) {
    if (!pending) say(error.message);
  } finally {
    busy = false;
    update();
  }
}

export function renderTicket(selection) {
  if (!root) init();
  const changed = !current || selection.market !== current.market || selection.symbol !== current.symbol;
  current = selection;
  if (changed) {
    const {market, symbol} = selection;
    action = actions[market][0];
    quantity.value = "";
    field("unit").textContent = symbol;
    field("pair").textContent = symbol + " · " + (market === "spot" ? "现货" : "永续合约");
    field("actions").replaceChildren(...actions[market].map(value => {
      const button = document.createElement("button");
      button.type = "button";
      button.value = value;
      button.textContent = names[value];
      button.addEventListener("click", () => chooseAction(value));
      return button;
    }));
    field("note").textContent = market === "spot"
      ? "使用本机模拟资金按最新成交价撮合，免手续费。"
      : "1× 逐仓模拟，按最新成交价结算，亏损以对应保证金为限。未计手续费、资金费和自动强平。";
    say("");
  }
  update();
}
