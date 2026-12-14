/* Customer access check: cafe Wi-Fi (silent) or GPS (on request), then the optional PIN.
   The server makes every decision. This script only shows the result.
   Messages are drawn with textContent, never raw HTML. */
(function () {
  "use strict";

  const panel = document.getElementById("access-panel");
  if (!panel) return;

  const csrf = (document.querySelector('meta[name="csrf-token"]') || {}).content || "";
  const base = panel.dataset.url;
  const text = document.getElementById("access-text");
  const locationBtn = document.getElementById("btn-location");
  const pinForm = document.getElementById("pin-form");
  const pinInput = document.getElementById("pin-input");

  const NEUTRAL = "To place an order we need to confirm you are at the cafe. " +
                  "Connect to the cafe Wi-Fi, or share your location.";

  function show(state, message, tone) {
    panel.dataset.state = state;
    panel.className = "access-panel access-panel--" + tone;
    text.textContent = message;
    locationBtn.hidden = state !== "needs_location";
    pinForm.hidden = state !== "needs_pin";
    locationBtn.disabled = false;
    locationBtn.textContent = "Verify my location";
    document.dispatchEvent(new CustomEvent("access-changed", { detail: { state: state } }));
  }

  async function post(path, body) {
    try {
      const response = await fetch(base + path, {
        method: "POST",
        credentials: "same-origin",
        headers: { "Content-Type": "application/json", "X-CSRFToken": csrf },
        body: JSON.stringify(body || {}),
      });
      return await response.json();
    } catch (error) {
      return { ok: false, code: "error",
               message: "Could not reach the server. Check your connection and try again." };
    }
  }

  function apply(result) {
    // code "error" = network, expired page or rate limit: keep showing the current step.
    const state = result.code === "error" ? panel.dataset.state : (result.state || "needs_location");
    let tone = "error";
    if (result.ok) tone = state === "verified" ? "ok" : "info";
    show(state, result.message || "Something went wrong. Please try again.", tone);
  }

  function describeGeoError(error) {
    if (error && error.code === 1) {
      return "Location permission was denied. You can still browse the menu. Connect to the " +
             "cafe Wi-Fi, or allow location for this site in your browser settings and try again.";
    }
    if (error && error.code === 3) {
      return "Finding your location took too long. Move near a window or connect to the " +
             "cafe Wi-Fi, then try again.";
    }
    return "Your phone could not find your location. Connect to the cafe Wi-Fi or ask a member of staff.";
  }

  locationBtn.addEventListener("click", function () {
    if (!window.isSecureContext) {
      show("needs_location", "Location sharing needs a secure (https) page. Connect to the " +
           "cafe Wi-Fi or ask a member of staff.", "error");
      return;
    }
    if (!navigator.geolocation) {
      show("needs_location", "This browser cannot share a location. Connect to the cafe " +
           "Wi-Fi or ask a member of staff.", "error");
      return;
    }
    locationBtn.disabled = true;
    locationBtn.textContent = "Checking...";
    navigator.geolocation.getCurrentPosition(
      async function (position) {
        apply(await post("/access", {
          latitude: position.coords.latitude,
          longitude: position.coords.longitude,
          accuracy: position.coords.accuracy,
        }));
      },
      function (error) { show("needs_location", describeGeoError(error), "error"); },
      { enableHighAccuracy: true, timeout: 15000, maximumAge: 0 }
    );
  });

  pinForm.addEventListener("submit", async function (event) {
    event.preventDefault();
    const pin = pinInput.value.trim();
    if (!/^[0-9]{6}$/.test(pin)) {
      show("needs_pin", "Enter the 6-digit PIN shown inside the cafe.", "error");
      return;
    }
    const result = await post("/pin", { pin: pin });
    pinInput.value = "";
    apply(result);
  });

  // The order code sends this when the server says "not verified" (for example the
  // approval expired). We show the problem, and quietly retry the Wi-Fi check.
  document.addEventListener("access-set", function (event) {
    const detail = event.detail || {};
    const state = detail.state === "needs_pin" ? "needs_pin" : "needs_location";
    show(state, detail.message || NEUTRAL, "error");
    if (state === "needs_location") {
      post("/access", {}).then(function (result) { if (result.ok) apply(result); });
    }
  });

  // ---- Start ----
  const initial = panel.dataset.state;
  if (initial === "verified") {
    show("verified", "Ordering unlocked. You are verified.", "ok");
  } else if (initial === "needs_pin") {
    show("needs_pin", "Enter today's PIN, shown inside the cafe, to start ordering.", "info");
  } else {
    show("needs_location", NEUTRAL, "info");
    // Silent Wi-Fi check: no permission prompt. If we are on the cafe Wi-Fi this unlocks ordering.
    post("/access", {}).then(function (result) { if (result.ok) apply(result); });
  }
})();