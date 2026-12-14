/* "My bill" sheet and the final-bill request form. The server decides everything;
   this script shows the result. All text is drawn with textContent (never innerHTML). */
(function () {
  "use strict";

  const sheet = document.getElementById("bill-sheet");
  const openBtn = document.getElementById("bill-open");
  if (!sheet || !openBtn) return;

  const $ = (id) => document.getElementById(id);
  const overlay = $("bill-overlay");
  const body = $("bill-body");
  const msg = $("bill-msg");
  const requestOpen = $("bill-request-open");
  const form = $("bill-form");
  const nameInput = $("bill-name");
  const phoneInput = $("bill-phone");
  const nameErr = $("bill-name-error");
  const phoneErr = $("bill-phone-error");
  const submitBtn = $("bill-submit");
  const csrf = (document.querySelector('meta[name="csrf-token"]') || {}).content || "";

  const TONES = { received: "warning", accepted: "info", preparing: "info",
                  ready: "success", served: "neutral", cancelled: "danger" };
  let currency = "NPR";
  let timer = null;
  let sending = false;

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = text;
    return node;
  }

  function money(paisa) {
    const rupees = Math.floor(paisa / 100).toLocaleString("en-US");
    const rest = paisa % 100;
    return currency + " " + rupees + (rest ? "." + String(rest).padStart(2, "0") : "");
  }

  function setMessage(text, tone) {
    msg.hidden = !text;
    msg.textContent = text || "";
    msg.className = "order-msg order-msg--" + (tone || "info");
  }

  async function call(url, options) {
    try {
      const response = await fetch(url, Object.assign({
        credentials: "same-origin",
        headers: { "Accept": "application/json", "Content-Type": "application/json", "X-CSRFToken": csrf },
      }, options));
      let data = null;
      try { data = await response.json(); } catch (e) { data = null; }
      return data || { ok: false, message: "Something went wrong. Please refresh the page." };
    } catch (e) {
      return { ok: false, message: "Could not reach the server. Check your connection." };
    }
  }

  function row(label, value, total) {
    const node = el("div", "bill-row" + (total ? " bill-row--total" : ""));
    node.append(el("span", null, label), el("span", null, value));
    return node;
  }

  function render(data) {
    currency = data.currency || currency;
    body.replaceChildren();

    if (data.empty) {
      body.append(el("p", "text-muted", data.message));
      requestOpen.hidden = true;
      form.hidden = true;
      return;
    }

    for (const order of data.orders) {
      const box = el("div", "bill-order" + (order.cancelled ? " bill-order--cancelled" : ""));
      const head = el("div", "bill-order__head");
      head.append(el("span", null, "Order #" + order.number + " \u00b7 " + order.placed_label),
                  el("span", "badge badge--" + (TONES[order.status] || "neutral"), order.status_label));
      box.append(head);
      for (const item of order.items) {
        const line = el("div", "bill-line");
        line.append(el("span", null, item.qty + " \u00d7 " + item.name + " @ " + money(item.unit_price_paisa)),
                    el("span", null, money(item.line_total_paisa)));
        box.append(line);
        if (item.note) box.append(el("div", "bill-note", "Note: " + item.note));
      }
      body.append(box);
    }

    const t = data.totals;
    const sums = el("div", "bill-estimate");
    sums.append(row("Subtotal", money(t.subtotal_paisa)));
    if (t.discount_paisa > 0) sums.append(row("Discount", "-" + money(t.discount_paisa)));
    if (t.service_charge_paisa > 0) sums.append(row("Service charge (" + t.service_charge_bp / 100 + "%)", money(t.service_charge_paisa)));
    if (t.tax_paisa > 0) sums.append(row("Tax (" + t.tax_bp / 100 + "%)", money(t.tax_paisa)));
        const fb = data.final_bill;
    sums.append(row(fb ? "Total" : "Estimated total", money(t.grand_total_paisa), true));
    if (fb) {
      for (const p of fb.payments) sums.append(row("Paid: " + p.method, money(p.amount_paisa)));
      if (fb.status === "paid") {
        sums.append(row("Payment status", "PAID"));
      } else {
        sums.append(row("Paid so far", money(fb.paid_paisa)));
        sums.append(row("Balance due", money(fb.due_paisa)));
      }
    }
    body.append(sums);
    if (fb) {
      body.append(el("div", "order-msg order-msg--info", fb.status === "paid"
        ? "Thank you! Your bill " + fb.number + " is paid."
        : "Your bill " + fb.number + " is ready. Please pay at the counter. Staff record your payment."));
      if (data.receipt_url) {
        const link = el("a", "btn btn--secondary btn--block", "View receipt");
        link.href = data.receipt_url;
        link.target = "_blank";
        link.rel = "noopener";
        body.append(link);
      }
    } else {
      body.append(el("p", "form-help", "This is an estimate. Staff confirm the final bill. Cancelled orders are not counted."));
    }

     if (data.bill_request && !fb) { 
      body.append(el("div", "order-msg order-msg--info",
        "Bill requested (" + data.bill_request.code + "). A member of staff will bring your bill. " +
        "You can still order more, and it will be added."));
    }
    if (!data.can_request) form.hidden = true;
    requestOpen.hidden = !(data.can_request && form.hidden);
  }

  async function refresh() {
    const data = await call(sheet.dataset.url, { method: "GET" });
    if (data.ok) { setMessage(""); render(data); }
    else setMessage(data.message || "Could not load your bill.", "error");
  }

  function openSheet() {
    overlay.hidden = false;
    sheet.hidden = false;
    $("bill-close").focus();
    refresh();
    timer = setInterval(refresh, 8000);   // keeps order statuses fresh
  }

  function closeSheet() {
    clearInterval(timer);
    timer = null;
    sheet.hidden = true;
    overlay.hidden = true;
    openBtn.focus();
  }

  openBtn.addEventListener("click", openSheet);
  $("bill-close").addEventListener("click", closeSheet);
  overlay.addEventListener("click", closeSheet);
  document.addEventListener("keydown", function (event) {
    if (event.key === "Escape" && !sheet.hidden) closeSheet();
  });

  requestOpen.addEventListener("click", function () {
    form.hidden = false;
    requestOpen.hidden = true;
    nameInput.focus();
  });

  form.addEventListener("submit", async function (event) {
    event.preventDefault();
    if (sending) return;
    nameErr.textContent = "";
    phoneErr.textContent = "";
    setMessage("");
    sending = true;
    submitBtn.disabled = true;
    const data = await call(sheet.dataset.requestUrl, {
      method: "POST",
      body: JSON.stringify({ name: nameInput.value, phone: phoneInput.value }),
    });
    sending = false;
    submitBtn.disabled = false;

    if (data.ok) {
      form.hidden = true;
      refresh();
      return;
    }
    if (data.errors) {
      nameErr.textContent = data.errors.name || "";
      phoneErr.textContent = data.errors.phone || "";
    }
    if (!data.errors || (!data.errors.name && !data.errors.phone)) {
      setMessage(data.message || "Could not request the bill.", "error");
    }
  });
})();