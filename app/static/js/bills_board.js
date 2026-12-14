/* The counter's "Bill requests" card. Separate from board.js on purpose.
   Text is drawn with textContent only. Refreshes on live nudges and every 15 seconds. */
(function () {
  "use strict";

  const box = document.getElementById("bill-requests");
  if (!box) return;

  const list = document.getElementById("br-list");
  const countBadge = document.getElementById("br-count");
  const soundBtn = document.getElementById("sound-toggle");
  const csrf = (document.querySelector('meta[name="csrf-token"]') || {}).content || "";
  let audio = null;
  let known = new Set();
  let firstLoad = true;
  let loading = false;
  let again = false;

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = text;
    return node;
  }

  // board.js owns the sound switch; we only read its label and create our own audio context.
  if (soundBtn) {
    soundBtn.addEventListener("click", function () {
      try {
        audio = audio || new (window.AudioContext || window.webkitAudioContext)();
        if (audio.resume) audio.resume();
      } catch (e) { audio = null; }
    });
  }
  const soundWanted = () => soundBtn && soundBtn.textContent.indexOf("Sound on") === 0;

  function beep() {
    if (!soundWanted() || !audio) return;
    try {
      [660, 660, 880].forEach(function (freq, i) {
        const osc = audio.createOscillator();
        const gain = audio.createGain();
        osc.frequency.value = freq;
        osc.connect(gain);
        gain.connect(audio.destination);
        const t = audio.currentTime + i * 0.22;
        gain.gain.setValueAtTime(0.0001, t);
        gain.gain.exponentialRampToValueAtTime(0.3, t + 0.02);
        gain.gain.exponentialRampToValueAtTime(0.0001, t + 0.18);
        osc.start(t);
        osc.stop(t + 0.2);
      });
    } catch (e) { /* sound is optional */ }
  }

  function money(paisa, currency) {
    const rupees = Math.floor(paisa / 100).toLocaleString("en-US");
    const rest = paisa % 100;
    return currency + " " + rupees + (rest ? "." + String(rest).padStart(2, "0") : "");
  }

  function render(data) {
    const requests = data.requests || [];
    const fresh = new Set();
    if (!firstLoad) requests.forEach(function (r) { if (!known.has(r.id)) fresh.add(r.id); });
    if (fresh.size > 0) beep();
    known = new Set(requests.map((r) => r.id));
    firstLoad = false;

    countBadge.textContent = String(requests.length);
    list.replaceChildren();
    if (requests.length === 0) {
      list.append(el("div", "board-empty", "No bill requests."));
      return;
    }
    for (const r of requests) {
      const card = el("article", "ocard ocard--ready" + (fresh.has(r.id) ? " is-new" : ""));
      const head = el("div", "ocard__head");
      head.append(el("span", "ocard__title", "Table " + r.table + " \u00b7 " + r.name),
                  el("span", "badge badge--danger", "Bill requested"));
      card.append(head,
        el("div", "ocard__meta", r.phone + " \u00b7 " + r.code + " \u00b7 " + r.requested_label),
        el("div", null, r.order_count + " order(s)"),
        el("div", "ocard__total", "Estimated total " + money(r.estimated_total_paisa, data.currency || "NPR")));
            const open = el("a", "btn btn--primary btn--sm", "Open bill");
      open.href = "/counter/sessions/" + r.session_id;
      card.append(open);
      list.append(card);
    }
  }

  async function refresh() {
    if (loading) { again = true; return; }
    loading = true;
    try {
      const response = await fetch(box.dataset.api, {
        credentials: "same-origin",
        headers: { "Accept": "application/json", "X-CSRFToken": csrf },
      });
      const data = await response.json();
      if (data && data.ok) render(data);
    } catch (e) { /* board.js already shows connection problems */ }
    loading = false;
    if (again) { again = false; refresh(); }
  }

  if (window.io) {
    const socket = window.io({ transports: ["websocket", "polling"] });
    socket.on("connect", refresh);
    socket.on("orders_changed", refresh);
  }
  setInterval(refresh, 15000);
  document.addEventListener("visibilitychange", function () { if (!document.hidden) refresh(); });
  refresh();
})();