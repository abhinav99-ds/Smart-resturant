/* Counter and kitchen board. The server decides everything; this script shows the
   result and sends button clicks. All text is drawn with textContent (never innerHTML).
   Live nudges arrive over Socket.IO; the board also refreshes every 15 seconds. */
(function () {
  "use strict";

  const board = document.getElementById("board");
  if (!board) return;

  const mode = board.dataset.mode;
  const apiUrl = board.dataset.api;
  const statusUrl = board.dataset.statusUrl;
  const alertStatus = board.dataset.alertStatus;
  const currency = board.dataset.currency || "NPR";
  const csrf = (document.querySelector('meta[name="csrf-token"]') || {}).content || "";
  const $ = (id) => document.getElementById(id);
  const liveLine = $("live-line");
  const msgBox = $("board-msg");
  const soundBtn = $("sound-toggle");
  const baseTitle = document.title;

  const LABELS = { received: "New", accepted: "Accepted", preparing: "Preparing", ready: "Ready" };
  const BADGES = { received: "warning", accepted: "info", preparing: "info", ready: "success" };

  let soundOn = false;
  let audio = null;
  let firstLoad = true;
  let knownAlerts = new Set();
  let loading = false;
  let reloadAgain = false;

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

  function ageMinutes(iso) {
    return Math.max(0, Math.floor((Date.now() - Date.parse(iso)) / 60000));
  }

  function ageText(iso) {
    const mins = ageMinutes(iso);
    if (mins < 1) return "just now";
    if (mins < 60) return mins + " min ago";
    return Math.floor(mins / 60) + " h " + (mins % 60) + " min ago";
  }

  function showMessage(text, tone) {
    msgBox.hidden = !text;
    msgBox.textContent = text || "";
    msgBox.className = "board-msg alert alert--" + (tone || "danger");
  }

  function setLive(isLive) {
    liveLine.textContent = isLive
      ? "Live: new orders appear instantly."
      : "Live connection is off. The board refreshes every 15 seconds.";
    liveLine.className = "live-line" + (isLive ? " is-live" : "");
  }

  // ---------- Sound (a generated beep: no audio file needed) ----------
  function beep() {
    if (!soundOn || !audio) return;
    try {
      [880, 1175].forEach(function (freq, i) {
        const osc = audio.createOscillator();
        const gain = audio.createGain();
        osc.frequency.value = freq;
        osc.connect(gain);
        gain.connect(audio.destination);
        const t = audio.currentTime + i * 0.2;
        gain.gain.setValueAtTime(0.0001, t);
        gain.gain.exponentialRampToValueAtTime(0.3, t + 0.02);
        gain.gain.exponentialRampToValueAtTime(0.0001, t + 0.18);
        osc.start(t);
        osc.stop(t + 0.2);
      });
    } catch (e) { /* sound is optional */ }
  }

  soundBtn.addEventListener("click", function () {
    if (!soundOn) {
      try {
        audio = audio || new (window.AudioContext || window.webkitAudioContext)();
        if (audio.resume) audio.resume();
      } catch (e) { audio = null; }
      soundOn = !!audio;
      soundBtn.textContent = soundOn ? "Sound on (click to mute)" : "Sound not available";
      beep();
    } else {
      soundOn = false;
      soundBtn.textContent = "Turn sound on";
    }
  });

  // ---------- Talking to the server ----------
  async function request(url, options) {
    try {
      const response = await fetch(url, Object.assign({
        credentials: "same-origin",
        headers: { "Accept": "application/json", "Content-Type": "application/json", "X-CSRFToken": csrf },
      }, options || {}));
      if (response.redirected || response.status === 401) {
        return { ok: false, message: "Your session has expired. Please sign in again." };
      }
      let data = null;
      try { data = await response.json(); } catch (e) { data = null; }
      return data || { ok: false, message: "Unexpected reply from the server. Please refresh the page." };
    } catch (e) {
      return { ok: false, message: "Cannot reach the server. Check the connection." };
    }
  }

  // ---------- Buttons ----------
  function actionsFor(order) {
    if (mode === "kitchen") {
      if (order.status === "accepted") return [{ label: "Start preparing", status: "preparing", cls: "btn--primary" }];
      if (order.status === "preparing") return [{ label: "Mark ready", status: "ready", cls: "btn--primary" }];
      return [];
    }
    if (order.status === "received") {
      return [{ label: "Accept", status: "accepted", cls: "btn--primary" },
              { label: "Reject", status: "cancelled", cls: "btn--danger", cancel: true }];
    }
    if (order.status === "accepted") {
      return [{ label: "Start preparing", status: "preparing", cls: "btn--primary" },
              { label: "Cancel", status: "cancelled", cls: "btn--secondary", cancel: true }];
    }
    if (order.status === "preparing") {
      return [{ label: "Mark ready", status: "ready", cls: "btn--primary" },
              { label: "Cancel", status: "cancelled", cls: "btn--secondary", cancel: true }];
    }
    if (order.status === "ready") {
      return [{ label: "Mark served", status: "served", cls: "btn--primary" },
              { label: "Cancel", status: "cancelled", cls: "btn--secondary", cancel: true }];
    }
    return [];
  }

  async function doAction(order, action, card) {
    const body = { status: action.status };
    if (action.cancel) {
      const reason = window.prompt("Reason for cancelling order #" + order.number + " (optional):", "");
      if (reason === null) return;           // staff changed their mind
      body.reason = reason;
    }
    card.querySelectorAll("button").forEach(function (b) { b.disabled = true; });
    const result = await request(statusUrl.replace(/\/0\/status$/, "/" + order.id + "/status"),
                                 { method: "POST", body: JSON.stringify(body) });
    showMessage(result.ok ? "" : (result.message || "That change could not be made."), "danger");
    refresh();
  }

  // ---------- Drawing ----------
  function buildCard(order, isNew) {
    const card = el("article", "ocard ocard--" + order.status + (isNew ? " is-new" : ""));

    const head = el("div", "ocard__head");
    head.append(el("span", "ocard__title", "#" + order.number + " \u00b7 Table " + order.table),
                el("span", "badge badge--" + (BADGES[order.status] || "neutral"), LABELS[order.status] || order.status));

    const meta = el("div", "ocard__meta", order.placed_label + " \u00b7 " + ageText(order.placed_at));
    meta.dataset.placed = order.placed_at;
    meta.dataset.label = order.placed_label;
    meta.dataset.status = order.status;
    if (ageMinutes(order.placed_at) >= 15 && order.status !== "ready") card.classList.add("ocard--late");

    const list = el("ul", "ocard__items");
    for (const item of order.items) {
      const li = el("li", null, item.qty + " \u00d7 " + item.name);
      if (item.note) li.append(el("div", "ocard__note", "Note: " + item.note));
      list.append(li);
    }

    card.append(head, meta, list);
    if (typeof order.total_paisa === "number") card.append(el("div", "ocard__total", money(order.total_paisa)));

    const actions = actionsFor(order);
    if (actions.length) {
      const row = el("div", "ocard__actions");
      for (const action of actions) {
        const button = el("button", "btn btn--sm " + action.cls, action.label);
        button.type = "button";
        button.addEventListener("click", function () { doAction(order, action, card); });
        row.append(button);
      }
      card.append(row);
    } else if (mode === "kitchen" && order.status === "ready") {
      card.append(el("div", "ocard__wait", "Ready. Waiting for service."));
    }
    return card;
  }

  function render(data) {
    const orders = data.orders || [];

    const alertIds = new Set(orders.filter((o) => o.status === alertStatus).map((o) => o.id));
    const freshIds = new Set();
    if (!firstLoad) alertIds.forEach(function (id) { if (!knownAlerts.has(id)) freshIds.add(id); });
    if (freshIds.size > 0) beep();
    knownAlerts = alertIds;
    firstLoad = false;
    document.title = alertIds.size > 0 ? "(" + alertIds.size + ") " + baseTitle : baseTitle;

    document.querySelectorAll(".board-col").forEach(function (col) {
      const statuses = col.dataset.statuses.split(",");
      const mine = orders.filter((o) => statuses.indexOf(o.status) !== -1);
      const listBox = col.querySelector(".board-col__list");
      listBox.replaceChildren();
      if (mine.length === 0) listBox.append(el("div", "board-empty", "Nothing here."));
      for (const order of mine) listBox.append(buildCard(order, freshIds.has(order.id)));
      col.querySelector("[data-col-count]").textContent = String(mine.length);
    });

    if (data.counts) {
      document.querySelectorAll("[data-count]").forEach(function (node) {
        const value = data.counts[node.dataset.count];
        if (value !== undefined) node.textContent = String(value);
      });
    }

    const strip = $("tables-strip");
    if (strip && data.tables) {
      strip.replaceChildren();
      if (data.tables.length === 0) strip.append(el("span", "text-muted", "No active tables."));
            for (const table of data.tables) {
        const chip = el(table.session_id ? "a" : "div", "tchip tchip--" + table.state);
        if (table.session_id) {
          chip.href = "/counter/sessions/" + table.session_id;
          chip.style.textDecoration = "none";
          chip.title = "Open the bill for table " + table.number;
        }
        chip.append(el("strong", null, "Table " + table.number), el("small", null, table.label));
        strip.append(chip);
      }
    }
  }

  async function refresh() {
    if (loading) { reloadAgain = true; return; }
    loading = true;
    const data = await request(apiUrl, { method: "GET" });
    loading = false;
    if (data.ok) {
      showMessage("");
      render(data);
    } else {
      showMessage(data.message || "Could not update the board.", "danger");
    }
    if (reloadAgain) { reloadAgain = false; refresh(); }
  }

  // Keep "x min ago" fresh without asking the server.
  setInterval(function () {
    document.querySelectorAll(".ocard__meta[data-placed]").forEach(function (node) {
      node.textContent = node.dataset.label + " \u00b7 " + ageText(node.dataset.placed);
    });
  }, 30000);

  // ---------- Live connection, with polling as the safety net ----------
  function startLive() {
    if (!window.io) { setLive(false); return; }
    const socket = window.io({ transports: ["websocket", "polling"] });
    socket.on("connect", function () { setLive(true); refresh(); });
    socket.on("disconnect", function () { setLive(false); });
    socket.on("connect_error", function () { setLive(false); });
    socket.on("orders_changed", function () { refresh(); });
  }

  setInterval(refresh, 15000);
  document.addEventListener("visibilitychange", function () { if (!document.hidden) refresh(); });

  setLive(false);
  liveLine.textContent = "Connecting...";
  refresh();
  startLive();
})();