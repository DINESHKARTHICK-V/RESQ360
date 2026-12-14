/* Shared helpers for RESQ360 frontend */

async function apiFetch(url, options = {}) {
  const { timeoutMs = 8000, ...rest } = options;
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
    throw new Error("Unable to reach server. Please check your connection and try again.");
  } finally {
    if (timerId) clearTimeout(timerId);
  }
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

function roleHomePath(role) {
  if (role === "admin") return "/admin";
  if (role === "driver") return "/driver";
  if (role === "hospital") return "/hospital";
  if (role === "police") return "/police";
  if (role === "fire") return "/fire";
  return "/user";
}

async function doLogout() {
  try {
    await apiFetch("/api/logout", { method: "POST" });
  } catch {
    // ignore errors and go to login
  }
  window.location.href = "/login";
}

function playAlertBeep() {
  try {
    const AudioCtx = window.AudioContext || window.webkitAudioContext;
    if (!AudioCtx) return;
    const ctx = new AudioCtx();
    [0, 0.25, 0.5].forEach((offset) => {
      const osc = ctx.createOscillator();
      const gain = ctx.createGain();
      osc.type = "square";
      osc.frequency.setValueAtTime(880, ctx.currentTime + offset);
      gain.gain.setValueAtTime(0.25, ctx.currentTime + offset);
      gain.gain.exponentialRampToValueAtTime(0.001, ctx.currentTime + offset + 0.18);
      osc.connect(gain);
      gain.connect(ctx.destination);
      osc.start(ctx.currentTime + offset);
      osc.stop(ctx.currentTime + offset + 0.19);
    });
  } catch {
    // Browser autoplay policies may block sound before interaction
  }
}

function priorityBadgeHtml(severity, label) {
  const sev = Number(severity) || 2;
  return `<span class="badge sev-${sev}">Sev ${sev} (${escapeHtml(label)})</span>`;
}
