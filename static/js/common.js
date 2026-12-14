/* RESQ360 Shared JS Utilities — Relative API calls only, reusable UI helpers */

const RESQ_BACKOFF_STEPS_MS = [2000, 4000, 8000, 10000];
let resqLastSyncAt = null;
let resqRedirecting401 = false;
const resqActiveLoops = new Map();

function _ensureGlobalNetBanner() {
  let banner = document.getElementById("resqGlobalNetBanner");
  if (banner) return banner;
  banner = document.createElement("div");
  banner.id = "resqGlobalNetBanner";
  banner.className = "alert alert-warning small fw-semibold mb-0 py-2 px-3 rounded-0 text-center hidden";
  banner.setAttribute("role", "status");
  banner.style.position = "sticky";
  banner.style.top = "0";
  banner.style.zIndex = "1025";
  const topbar = document.querySelector(".app-topbar");
  if (topbar && topbar.parentNode) {
    topbar.parentNode.insertBefore(banner, topbar.nextSibling);
  } else {
    document.body.prepend(banner);
  }
  return banner;
}

function setConnectionState(isLive) {
  const pill = document.getElementById("connPill");
  const label = document.getElementById("connLabel");
  if (isLive) {
    resqLastSyncAt = new Date();
  }
  if (pill && label) {
    if (isLive) {
      pill.classList.remove("reconnecting");
      label.textContent = "Live";
    } else {
      pill.classList.add("reconnecting");
      label.textContent = "Reconnecting";
    }
  }
  const banner = document.getElementById("resqGlobalNetBanner") || (!isLive ? _ensureGlobalNetBanner() : null);
  if (banner) {
    if (isLive) {
      banner.classList.add("hidden");
    } else {
      const syncText = resqLastSyncAt ? ` Last synced: ${formatClockIST(resqLastSyncAt)}.` : "";
      const isDriver = document.body && document.body.dataset && document.body.dataset.bgTheme === "driver";
      const driverNote = isDriver ? " You appear offline to dispatch until the connection returns." : "";
      banner.textContent = `Connection lost. Reconnecting...${syncText}${driverNote}`;
      banner.classList.remove("hidden");
    }
  }
}

function isTransientNetworkError(err) {
  if (!err) return false;
  if (err.isNetworkError || err.name === "AbortError" || err.name === "TypeError") return true;
  return [502, 503, 504].includes(err.status);
}

function _sleepMs(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

async function apiFetch(url, options = {}) {
  const {
    timeoutMs = 8000,
    retry,
    maxRetries = 2,
    ...rest
  } = options;
  const method = String(rest.method || "GET").toUpperCase();
  const allowRetry = retry !== undefined ? Boolean(retry) : method === "GET";
  const attempts = allowRetry ? Math.max(0, maxRetries) + 1 : 1;

  for (let attempt = 0; attempt < attempts; attempt++) {
    const controller = timeoutMs ? new AbortController() : null;
    const timerId = controller ? setTimeout(() => controller.abort(), timeoutMs) : null;
    const opts = {
      credentials: "same-origin",
      headers: { "Content-Type": "application/json", ...(rest.headers || {}) },
      ...(controller ? { signal: controller.signal } : {}),
      ...rest,
    };

    let resp;
    try {
      resp = await fetch(url, opts);
    } catch {
      if (timerId) clearTimeout(timerId);
      setConnectionState(false);
      if (attempt < attempts - 1) {
        const delay = RESQ_BACKOFF_STEPS_MS[Math.min(attempt, RESQ_BACKOFF_STEPS_MS.length - 1)];
        await _sleepMs(delay);
        continue;
      }
      const netErr = new Error("Connection lost. Reconnecting...");
      netErr.isNetworkError = true;
      throw netErr;
    } finally {
      if (timerId) clearTimeout(timerId);
    }

    if (resp.status === 401) {
      if (!resqRedirecting401) {
        resqRedirecting401 = true;
        window.location.href = "/login?reason=session_expired";
      }
      const authErr = new Error("Your session expired. Please sign in again.");
      authErr.status = 401;
      throw authErr;
    }

    if ([502, 503, 504].includes(resp.status)) {
      setConnectionState(false);
      if (attempt < attempts - 1) {
        const delay = RESQ_BACKOFF_STEPS_MS[Math.min(attempt, RESQ_BACKOFF_STEPS_MS.length - 1)];
        await _sleepMs(delay);
        continue;
      }
      const gwErr = new Error("Connection lost. Reconnecting...");
      gwErr.status = resp.status;
      gwErr.isNetworkError = true;
      throw gwErr;
    }

    setConnectionState(true);

    let data = {};
    try {
      data = await resp.json();
    } catch {
      data = {};
    }

    if (!resp.ok) {
      const err = new Error(data.message || data.error || `Request failed (${resp.status})`);
      err.status = resp.status;
      err.data = data;
      throw err;
    }
    return data;
  }
}

function createPollingLoop({ name, intervalMs, task, onReconnect }) {
  if (resqActiveLoops.has(name)) {
    resqActiveLoops.get(name).stop();
  }

  let stopped = false;
  let inFlight = false;
  let timerId = null;
  let failCount = 0;
  let wasDisconnected = false;

  async function runCycle() {
    if (stopped || inFlight || resqRedirecting401) return;
    if (timerId) {
      clearTimeout(timerId);
      timerId = null;
    }
    if (typeof navigator !== "undefined" && navigator.onLine === false) {
      wasDisconnected = true;
      setConnectionState(false);
      const delay = RESQ_BACKOFF_STEPS_MS[Math.min(failCount, RESQ_BACKOFF_STEPS_MS.length - 1)];
      failCount += 1;
      timerId = setTimeout(runCycle, delay);
      return;
    }

    inFlight = true;
    let nextDelay = intervalMs;
    try {
      await task();
      const recovered = wasDisconnected;
      failCount = 0;
      wasDisconnected = false;
      if (recovered && typeof onReconnect === "function") {
        Promise.resolve(onReconnect()).catch(() => {});
      }
    } catch (err) {
      if (err && err.status === 401) {
        stopped = true;
        inFlight = false;
        return;
      }
      if (isTransientNetworkError(err)) {
        wasDisconnected = true;
        setConnectionState(false);
        nextDelay = RESQ_BACKOFF_STEPS_MS[Math.min(failCount, RESQ_BACKOFF_STEPS_MS.length - 1)];
        failCount += 1;
      }
    } finally {
      inFlight = false;
      if (!stopped && !resqRedirecting401) {
        timerId = setTimeout(runCycle, nextDelay);
      }
    }
  }

  function triggerNow() {
    if (stopped || resqRedirecting401) return;
    failCount = 0;
    if (timerId) {
      clearTimeout(timerId);
      timerId = null;
    }
    runCycle();
  }

  function onOnline() {
    triggerNow();
  }

  function onOffline() {
    wasDisconnected = true;
    setConnectionState(false);
  }

  function onVisibility() {
    if (document.visibilityState === "visible") {
      triggerNow();
    }
  }

  window.addEventListener("online", onOnline);
  window.addEventListener("offline", onOffline);
  document.addEventListener("visibilitychange", onVisibility);

  const handle = {
    triggerNow,
    stop() {
      stopped = true;
      if (timerId) clearTimeout(timerId);
      window.removeEventListener("online", onOnline);
      window.removeEventListener("offline", onOffline);
      document.removeEventListener("visibilitychange", onVisibility);
      resqActiveLoops.delete(name);
    },
  };

  resqActiveLoops.set(name, handle);
  runCycle();
  return handle;
}

function escapeHtml(value) {
  if (value === null || value === undefined) return "";
  return String(value)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function haversineKm(lat1, lng1, lat2, lng2) {
  const toRad = (deg) => (deg * Math.PI) / 180;
  const R = 6371.0;
  const dLat = toRad(lat2 - lat1);
  const dLng = toRad(lng2 - lng1);
  const a =
    Math.sin(dLat / 2) ** 2 +
    Math.cos(toRad(lat1)) * Math.cos(toRad(lat2)) * Math.sin(dLng / 2) ** 2;
  return 2 * R * Math.atan2(Math.sqrt(a), Math.sqrt(1 - a));
}

function estimateEtaMinutes(distanceKm, avgSpeedKmh = 35) {
  return Math.max(1, Math.round((distanceKm / avgSpeedKmh) * 60));
}

function showToast(message, type = "info") {
  let stack = document.getElementById("toastStack");
  if (!stack) {
    stack = document.createElement("div");
    stack.id = "toastStack";
    stack.className = "toast-stack";
    document.body.appendChild(stack);
  }
  const el = document.createElement("div");
  el.className = `resq-toast ${type}`;
  el.textContent = message;
  stack.appendChild(el);
  setTimeout(() => {
    el.remove();
  }, 3500);
}

function openConfirmModal({ title, message, confirmText = "Confirm", onConfirm }) {
  closeConfirmModal();
  const backdrop = document.createElement("div");
  backdrop.id = "resqModalBackdrop";
  backdrop.className = "resq-modal-backdrop";
  backdrop.innerHTML = `
    <div class="resq-modal" role="dialog" aria-modal="true">
      <h5 class="fw-bold mb-2">${escapeHtml(title)}</h5>
      <p class="text-muted-resq mb-3">${escapeHtml(message)}</p>
      <div class="d-flex justify-content-end gap-2">
        <button type="button" class="btn btn-outline-secondary btn-sm" id="resqModalCancel">Back</button>
        <button type="button" class="btn btn-danger btn-sm" id="resqModalConfirm">${escapeHtml(confirmText)}</button>
      </div>
    </div>
  `;
  document.body.appendChild(backdrop);
  document.getElementById("resqModalCancel").onclick = closeConfirmModal;
  document.getElementById("resqModalConfirm").onclick = async () => {
    closeConfirmModal();
    if (onConfirm) await onConfirm();
  };
}

function closeConfirmModal() {
  const existing = document.getElementById("resqModalBackdrop");
  if (existing) existing.remove();
}

function priorityBadgeHtml(severity, label) {
  const sev = Number(severity) || 2;
  return `<span class="status-badge sev-badge-${sev}">Est. Priority: Sev ${sev} (${escapeHtml(label)})</span>`;
}

function statusBadgeHtml(status) {
  const s = String(status || "");
  if (s === "Closed") return `<span class="status-badge st-badge-closed">${escapeHtml(s)}</span>`;
  if (s === "Cancelled") return `<span class="status-badge st-badge-cancelled">${escapeHtml(s)}</span>`;
  if (["Assigned", "On the way", "Reached", "Hospital"].includes(s)) {
    return `<span class="status-badge st-badge-assigned">${escapeHtml(s)}</span>`;
  }
  return `<span class="status-badge st-badge-active">${escapeHtml(s)}</span>`;
}

const IST_DATETIME_FORMATTER = new Intl.DateTimeFormat("en-IN", {
  timeZone: "Asia/Kolkata",
  day: "numeric",
  month: "short",
  year: "numeric",
  hour: "numeric",
  minute: "2-digit",
  hour12: true,
});

const IST_CLOCK_FORMATTER = new Intl.DateTimeFormat("en-IN", {
  timeZone: "Asia/Kolkata",
  hour: "numeric",
  minute: "2-digit",
  second: "2-digit",
  hour12: true,
});

function formatDateTime(isoStr) {
  if (!isoStr) return "-";
  const d = new Date(isoStr);
  if (Number.isNaN(d.getTime())) return isoStr;
  return `${IST_DATETIME_FORMATTER.format(d).replace(/\b(am|pm)\b/gi, (m) => m.toUpperCase())} IST`;
}

function formatClockIST(dateObj = new Date()) {
  return `${IST_CLOCK_FORMATTER.format(dateObj).replace(/\b(am|pm)\b/gi, (m) => m.toUpperCase())} IST`;
}

function formatDurationSec(sec) {
  if (sec === null || sec === undefined) return "N/A";
  if (sec < 60) return `${sec}s`;
  const mins = Math.floor(sec / 60);
  const rem = sec % 60;
  return `${mins}m ${rem}s`;
}

async function doLogout() {
  try {
    await apiFetch("/api/logout", { method: "POST" });
  } catch {
    // ignore errors
  }
  window.location.href = "/login";
}

function animateCount(el, targetValue, suffix = "") {
  if (!el) return;
  const target = Number(targetValue);
  if (Number.isNaN(target)) {
    el.textContent = `${targetValue}${suffix}`;
    return;
  }
  const reduced =
    window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  const prev = Number(el.dataset.countVal);
  if (reduced || Number.isNaN(prev)) {
    el.dataset.countVal = String(target);
    el.textContent = `${target}${suffix}`;
    return;
  }
  if (prev === target) return;
  const t0 = performance.now();
  const dur = 420;
  const step = (now) => {
    const p = Math.min(1, (now - t0) / dur);
    const val = Math.round(prev + (target - prev) * p);
    el.textContent = `${val}${suffix}`;
    if (p < 1) {
      requestAnimationFrame(step);
    } else {
      el.dataset.countVal = String(target);
      el.textContent = `${target}${suffix}`;
    }
  };
  requestAnimationFrame(step);
}

// Non-blocking tap ripple on .btn elements
document.addEventListener("pointerdown", (e) => {
  if (window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches) return;
  const btn = e.target.closest(".btn");
  if (!btn || btn.disabled) return;
  const rect = btn.getBoundingClientRect();
  const size = Math.max(rect.width, rect.height);
  const ink = document.createElement("span");
  ink.className = "btn-ripple-ink";
  ink.style.width = `${size}px`;
  ink.style.height = `${size}px`;
  ink.style.left = `${e.clientX - rect.left - size / 2}px`;
  ink.style.top = `${e.clientY - rect.top - size / 2}px`;
  btn.appendChild(ink);
  setTimeout(() => ink.remove(), 500);
});
