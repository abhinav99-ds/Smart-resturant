/* Customer cart and "Place order". Stores only item id, quantity and note in this
   phone's browser. Prices shown in the cart are for display; the server recalculates
   them. Everything is drawn with textContent (never innerHTML). */
(function () {
  "use strict";

  const data = JSON.parse(document.getElementById("menu-data").textContent);
  const MAX_QTY = 20;
  const NOTE_MAX = 255;
  const $ = (id) => document.getElementById(id);
  const csrf = (document.querySelector('meta[name="csrf-token"]') || {}).content || "";
  const panel = $("access-panel");
  const orderUrl = $("place-order").dataset.url;
  const pendingStorageKey = "pending:" + data.cart_key;

  let accessState = panel ? panel.dataset.state : "verified";
  let sending = false;
  let dropped = 0;

  function money(paisa) {
    const sign = paisa < 0 ? "-" : "";
    const abs = Math.abs(paisa);
    const rupees = Math.floor(abs / 100).toLocaleString("en-US");
    const rest = abs % 100;
    return data.currency + " " + sign + rupees + (rest ? "." + String(rest).padStart(2, "0") : "");
  }

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = text;
    return node;
  }

  // ---------- Cart data ----------
  function loadCart() {
    const byId = new Map();
    try {
      const parsed = JSON.parse(localStorage.getItem(data.cart_key) || "[]");
      if (Array.isArray(parsed)) {
        for (const line of parsed) {
          const id = String(line && line.id);
          const qty = Math.floor(Number(line && line.qty));
          if (!(qty >= 1)) continue;
          if (!data.items[id]) { dropped += 1; continue; }   // hidden or unavailable now
          if (byId.has(id)) continue;
          byId.set(id, { id: id, qty: Math.min(qty, MAX_QTY), note: String((line && line.note) || "").slice(0, NOTE_MAX) });
        }
      }
    } catch (e) { /* storage blocked or corrupt: start with an empty cart */ }
    return Array.from(byId.values());
  }

  let cart = loadCart();

  function saveCart() {
    try { localStorage.setItem(data.cart_key, JSON.stringify(cart)); } catch (e) { /* ignore */ }
  }

  const findLine = (id) => cart.find((l) => l.id === id);
  const lineTotal = (line) => data.items[line.id].price_paisa * line.qty;
  const subtotal = () => cart.reduce((sum, l) => sum + lineTotal(l), 0);
  const itemCount = () => cart.reduce((sum, l) => sum + l.qty, 0);

  function changeQty(id, delta) {
    const line = findLine(id);
    if (!line) {
      if (delta > 0 && data.items[id]) cart.push({ id: id, qty: 1, note: "" });
    } else {
      line.qty = Math.min(line.qty + delta, MAX_QTY);
      if (line.qty < 1) cart = cart.filter((l) => l.id !== id);
    }
    saveCart();
    render();
  }

  function removeLine(id) {
    cart = cart.filter((l) => l.id !== id);
    saveCart();
    render();
  }

  // ---------- Retry key (this is what prevents duplicate orders) ----------
  // One random key per cart. If the reply to an order is lost, tapping again sends the
  // SAME key and the server hands back the first order instead of making a second.
  // If the cart changes, the fingerprint changes and a new key is made.
  let pending = null;
  try { pending = JSON.parse(localStorage.getItem(pendingStorageKey) || "null"); } catch (e) { pending = null; }

  function randomKey() {
    const bytes = new Uint8Array(16);
    if (window.crypto && window.crypto.getRandomValues) window.crypto.getRandomValues(bytes);
    else for (let i = 0; i < bytes.length; i++) bytes[i] = Math.floor(Math.random() * 256);
    return Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join("");
  }

  function fingerprint() {
    return JSON.stringify(cart.map((l) => [l.id, l.qty, l.note.trim()]).sort());
  }

  function keyForCart() {
    const fp = fingerprint();
    if (!(pending && pending.fp === fp && typeof pending.key === "string")) {
      pending = { fp: fp, key: randomKey() };
      try { localStorage.setItem(pendingStorageKey, JSON.stringify(pending)); } catch (e) { /* ignore */ }
    }
    return pending.key;
  }

  function forgetKey() {
    pending = null;
    try { localStorage.removeItem(pendingStorageKey); } catch (e) { /* ignore */ }
  }

  // ---------- Drawing ----------
  function stepper(id, qty) {
    const wrap = el("div", "stepper");
    const minus = el("button", null, "\u2212");
    minus.type = "button"; minus.dataset.action = "dec"; minus.dataset.id = id;
    minus.setAttribute("aria-label", "Decrease quantity");
    const plus = el("button", null, "+");
    plus.type = "button"; plus.dataset.action = "inc"; plus.dataset.id = id;
    plus.setAttribute("aria-label", "Increase quantity");
    wrap.append(minus, el("span", "stepper__qty", String(qty)), plus);
    return wrap;
  }

  function renderActions() {
    document.querySelectorAll(".item__action").forEach((node) => {
      const id = node.dataset.id;
      const line = findLine(id);
      node.replaceChildren();
      if (!data.items[id]) return;                 // removed because it became unavailable
      if (!line) {
        const add = el("button", "btn btn--primary btn--sm", "Add");
        add.type = "button"; add.dataset.action = "inc"; add.dataset.id = id;
        node.append(add);
      } else {
        node.append(stepper(id, line.qty));
      }
    });
  }

  function renderBar() {
    const bar = $("cart-bar");
    bar.hidden = cart.length === 0;
    $("cart-count").textContent = String(itemCount());
    $("cart-total").textContent = money(subtotal());
  }

  function renderSheet() {
    const box = $("cart-lines");
    box.replaceChildren();
    if (cart.length === 0) {
      box.append(el("p", "text-muted", "Your cart is empty."));
    }
    for (const line of cart) {
      const item = data.items[line.id];
      const row = el("div", "cart-line");

      const top = el("div", "cart-line__top");
      top.append(el("span", null, item.name), el("span", null, money(lineTotal(line))));

      const controls = el("div", "cart-line__controls");
      const left = el("div");
      left.append(el("div", "cart-line__unit", money(item.price_paisa) + " each"));
      const right = el("div");
      right.style.display = "flex"; right.style.alignItems = "center"; right.style.gap = "8px";
      const remove = el("button", "link-btn", "Remove");
      remove.type = "button"; remove.dataset.action = "remove"; remove.dataset.id = line.id;
      right.append(stepper(line.id, line.qty), remove);
      controls.append(left, right);

      const note = el("input", "note-input");
      note.type = "text"; note.maxLength = NOTE_MAX; note.value = line.note;
      note.placeholder = "Special instructions (optional)";
      note.dataset.id = line.id;
      note.setAttribute("aria-label", "Special instructions for " + item.name);

      row.append(top, controls, note);
      box.append(row);
    }
    $("cart-subtotal").textContent = money(subtotal());
  }

  function updateButton() {
    const button = $("place-order");
    button.disabled = sending || cart.length === 0 || accessState !== "verified";
    button.textContent = sending ? "Sending your order..." : "Place order";
    $("order-hint").hidden = accessState === "verified";
  }

  function render() {
    renderActions();
    renderBar();
    updateButton();
    if (!$("cart-sheet").hidden) renderSheet();
  }

  function setMessage(message, tone) {
    const box = $("order-msg");
    box.hidden = !message;
    box.textContent = message || "";
    box.className = "order-msg order-msg--" + (tone || "info");
    $("order-refresh").hidden = true;
  }

  // ---------- Cart sheet and confirmation sheet ----------
  function openSheet() {
    setMessage("");
    renderSheet();
    updateButton();
    $("cart-overlay").hidden = false;
    $("cart-sheet").hidden = false;
    $("cart-close").focus();
  }
  function closeSheet() {
    $("cart-sheet").hidden = true;
    $("cart-overlay").hidden = true;
    const bar = $("cart-bar");
    if (!bar.hidden) bar.focus();
  }

  function showConfirmation(result) {
    const order = result.order;
    $("confirm-title").textContent = result.replayed ? "Order already received" : "Order received";
    $("confirm-meta").textContent = "Order #" + order.number + " \u00b7 Table " + result.table;

    const box = $("confirm-lines");
    box.replaceChildren();
    for (const item of order.items) {
      const row = el("div", "cart-line");
      const top = el("div", "cart-line__top");
      top.append(el("span", null, item.qty + " \u00d7 " + item.name),
                 el("span", null, money(item.line_total_paisa)));
      row.append(top);
      if (item.note) row.append(el("div", "cart-line__unit", "Note: " + item.note));
      box.append(row);
    }
    $("confirm-total").textContent = money(order.total_paisa);
    $("confirm-overlay").hidden = false;
    $("confirm-sheet").hidden = false;
    $("confirm-close").focus();
  }
  function closeConfirmation() {
    $("confirm-sheet").hidden = true;
    $("confirm-overlay").hidden = true;
    window.scrollTo({ top: 0, behavior: "smooth" });
  }

  // ---------- Placing the order ----------
  function dropUnavailable(ids) {
    for (const raw of ids) {
      if (!Number.isInteger(raw)) continue;
      const id = String(raw);
      cart = cart.filter((l) => l.id !== id);
      delete data.items[id];
      const slot = document.querySelector('.item__action[data-id="' + id + '"]');
      const card = slot && slot.closest(".item");
      if (card) card.hidden = true;
    }
    saveCart();
    render();
  }

  function handleFailure(response, result) {
    if (!result) {
      // No usable reply, so the order may or may not have been saved. Keep the key:
      // tapping again cannot create a duplicate.
      setMessage("We could not confirm your order. Check your connection and tap Place order " +
                 "again. It will not be duplicated.", "error");
      return;
    }
    const message = result.message || "Something went wrong. Please try again.";
    switch (result.code) {
      case "items_unavailable":
        forgetKey();
        dropUnavailable(result.unavailable_ids || []);
        setMessage(message + " The unavailable items were removed from your cart.", "error");
        break;
      case "not_verified":
        closeSheet();
        document.dispatchEvent(new CustomEvent("access-set", {
          detail: { state: result.state, message: message },
        }));
        if (panel) panel.scrollIntoView({ behavior: "smooth", block: "center" });
        break;
      case "key_conflict":
      case "bad_key":
        forgetKey();
        setMessage(message, "error");
        break;
      case "error":      // expired page (CSRF) or too many requests
        setMessage(message, "error");
        if (response && response.status === 400) $("order-refresh").hidden = false;
        break;
      default:
        setMessage(message, "error");
    }
  }

  async function placeOrder() {
    if (sending || cart.length === 0) return;
    if (accessState !== "verified") {
      setMessage("Please verify your location first (at the top of the page).", "error");
      return;
    }
    sending = true;
    updateButton();
    setMessage("Sending your order...", "info");

    let response = null;
    let result = null;
    try {
      response = await fetch(orderUrl, {
        method: "POST",
        credentials: "same-origin",
        headers: { "Content-Type": "application/json", "X-CSRFToken": csrf },
        body: JSON.stringify({
          // Only ids, quantities and notes. Prices are never sent.
          items: cart.map((l) => ({ id: Number(l.id), qty: l.qty, note: l.note })),
          idempotency_key: keyForCart(),
        }),
      });
      try { result = await response.json(); } catch (e) { result = null; }
    } catch (e) {
      response = null;       // network failure
    }
    sending = false;

    if (result && result.ok && result.order) {
      forgetKey();
      cart = [];
      saveCart();
      setMessage("");
      render();
      closeSheet();
      showConfirmation(result);
      return;
    }
    handleFailure(response, result);
    updateButton();
  }

  // ---------- Events ----------
  document.addEventListener("click", (event) => {
    if (sending) return;                           // the cart cannot change while an order is in flight
    const target = event.target.closest("[data-action]");
    if (!target) return;
    const id = target.dataset.id;
    if (target.dataset.action === "inc") changeQty(id, 1);
    else if (target.dataset.action === "dec") changeQty(id, -1);
    else if (target.dataset.action === "remove") removeLine(id);
  });

  document.addEventListener("input", (event) => {
    if (!event.target.matches(".note-input")) return;
    const line = findLine(event.target.dataset.id);
    if (line) { line.note = event.target.value.slice(0, NOTE_MAX); saveCart(); }
  });

  document.addEventListener("access-changed", (event) => {
    accessState = event.detail.state;
    updateButton();
  });

  $("cart-bar").addEventListener("click", openSheet);
  $("cart-close").addEventListener("click", closeSheet);
  $("cart-overlay").addEventListener("click", closeSheet);
  $("place-order").addEventListener("click", placeOrder);
  $("order-refresh").addEventListener("click", () => window.location.reload());
  $("confirm-close").addEventListener("click", closeConfirmation);
  $("confirm-overlay").addEventListener("click", closeConfirmation);
  document.addEventListener("keydown", (event) => {
    if (event.key !== "Escape") return;
    if (!$("confirm-sheet").hidden) closeConfirmation();
    else if (!$("cart-sheet").hidden) closeSheet();
  });

  if (dropped > 0) {
    $("cart-notice").hidden = false;
    saveCart();
  }
  render();
})();