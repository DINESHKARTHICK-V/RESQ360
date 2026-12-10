/* Shared Live Map Visuals & Smooth Animation Engine for RESQ360 */

const RESQ_REDUCED_MOTION =
  typeof window !== "undefined" &&
  window.matchMedia &&
  window.matchMedia("(prefers-reduced-motion: reduce)").matches;

function buildAmbulanceSvg() {
  return `
    <svg viewBox="0 0 64 64" width="40" height="40" aria-hidden="true">
      <!-- Top-down ambulance body (front faces UP / 0 deg) -->
      <rect x="16" y="6" width="32" height="52" rx="9" fill="#FFFFFF" stroke="#1E293B" stroke-width="2.5"/>
      <!-- Windshield -->
      <path d="M20 14 Q32 10 44 14 L42 22 H22 Z" fill="#1E293B"/>
      <!-- Red hood & side stripes -->
      <rect x="17" y="25" width="4" height="28" fill="#E53935"/>
      <rect x="43" y="25" width="4" height="28" fill="#E53935"/>
      <rect x="26" y="7" width="12" height="3.5" rx="1.5" fill="#E53935"/>
      <!-- Roof red cross -->
      <rect x="29.5" y="33" width="5" height="15" rx="1" fill="#E53935"/>
      <rect x="24.5" y="38" width="15" height="5" rx="1" fill="#E53935"/>
      <!-- Blue/Red light bar -->
      <rect x="20" y="24" width="11" height="4.5" rx="1.5" fill="#2563EB"/>
      <rect x="33" y="24" width="11" height="4.5" rx="1.5" fill="#E53935"/>
    </svg>
  `;
}

function createAmbulanceDivIcon(statusClass = "") {
  return L.divIcon({
    className: "",
    iconSize: [44, 44],
    iconAnchor: [22, 22],
    html: `<div class="amb-icon-wrap ${statusClass}"><div class="amb-svg-rotator">${buildAmbulanceSvg()}</div></div>`,
  });
}

function createUserPulseIcon() {
  return L.divIcon({
    className: "",
    iconSize: [28, 28],
    iconAnchor: [14, 14],
    html: `<div class="user-pulse-wrap"><span class="user-pulse-ring"></span><span class="user-pulse-dot"></span></div>`,
  });
}

function createIncidentPulseIcon(colorHex, size = 28) {
  const dot = Math.max(12, Math.round(size * 0.5));
  return L.divIcon({
    className: "",
    iconSize: [size, size],
    iconAnchor: [size / 2, size / 2],
    html: `
      <div class="inc-pulse-wrap" style="width:${size}px;height:${size}px;">
        <span class="inc-pulse-ring" style="background:${colorHex};width:${size}px;height:${size}px;"></span>
        <span class="inc-pulse-dot" style="background:${colorHex};width:${dot}px;height:${dot}px;"></span>
      </div>`,
  });
}

function computeBearingDeg(lat1, lng1, lat2, lng2) {
  const toRad = (d) => (d * Math.PI) / 180;
  const toDeg = (r) => (r * 180) / Math.PI;
  const phi1 = toRad(lat1);
  const phi2 = toRad(lat2);
  const dLambda = toRad(lng2 - lng1);
  const y = Math.sin(dLambda) * Math.cos(phi2);
  const x = Math.cos(phi1) * Math.sin(phi2) - Math.sin(phi1) * Math.cos(phi2) * Math.cos(dLambda);
  return (toDeg(Math.atan2(y, x)) + 360) % 360;
}

function easeInOutCubic(t) {
  return t < 0.5 ? 4 * t * t * t : 1 - Math.pow(-2 * t + 2, 3) / 2;
}

class LiveAmbulanceMarker {
  constructor(map, lat, lng, options = {}) {
    this.map = map;
    this.lat = lat;
    this.lng = lng;
    this.bearing = 0;
    this.rafId = null;
    this.trail = [[lat, lng]];
    this.trailLine = options.showTrail
      ? L.polyline(this.trail, { color: "#2563EB", weight: 3, opacity: 0.28 }).addTo(map)
      : null;

    this.marker = L.marker([lat, lng], {
      icon: createAmbulanceDivIcon(options.statusClass || ""),
      zIndexOffset: 600,
    }).addTo(map);
    if (options.popup) this.marker.bindPopup(options.popup);
  }

  setStatusClass(statusClass) {
    const el = this.marker.getElement();
    if (!el) return;
    const wrap = el.querySelector(".amb-icon-wrap");
    if (wrap) {
      wrap.className = `amb-icon-wrap ${statusClass}`;
    }
  }

  _applyRotation(deg) {
    const el = this.marker.getElement();
    if (!el) return;
    const rot = el.querySelector(".amb-svg-rotator");
    if (rot) {
      rot.style.transform = `rotate(${deg.toFixed(1)}deg)`;
    }
  }

  moveTo(newLat, newLng, headingDeg = null, durationMs = 1700) {
    if (newLat === null || newLng === null) return;
    const movedDist = haversineKm(this.lat, this.lng, newLat, newLng);

    // Update bearing (shortest-arc unwrap to prevent 359 -> 0 spin)
    let targetBearing = null;
    if (typeof headingDeg === "number" && !Number.isNaN(headingDeg)) {
      targetBearing = ((headingDeg % 360) + 360) % 360;
    } else if (movedDist > 0.003) {
      targetBearing = computeBearingDeg(this.lat, this.lng, newLat, newLng);
    }

    if (targetBearing !== null) {
      const currentNorm = ((this.bearing % 360) + 360) % 360;
      const delta = ((targetBearing - currentNorm + 540) % 360) - 180;
      this.bearing = this.bearing + delta;
      this._applyRotation(this.bearing);
    }

    if (movedDist < 0.0005) return;

    // Append to fading trail (max 8 points)
    this.trail.push([newLat, newLng]);
    if (this.trail.length > 8) this.trail.shift();
    if (this.trailLine) this.trailLine.setLatLngs(this.trail);

    // Cancel any active glide animation
    if (this.rafId !== null) {
      cancelAnimationFrame(this.rafId);
      this.rafId = null;
    }

    if (RESQ_REDUCED_MOTION) {
      this.lat = newLat;
      this.lng = newLng;
      this.marker.setLatLng([newLat, newLng]);
      return;
    }

    const startLat = this.lat;
    const startLng = this.lng;
    const startTime = performance.now();

    const step = (now) => {
      const elapsed = now - startTime;
      const progress = Math.min(1, elapsed / durationMs);
      const eased = easeInOutCubic(progress);
      const curLat = startLat + (newLat - startLat) * eased;
      const curLng = startLng + (newLng - startLng) * eased;
      this.lat = curLat;
      this.lng = curLng;
      this.marker.setLatLng([curLat, curLng]);
      this._applyRotation(this.bearing);

      if (progress < 1) {
        this.rafId = requestAnimationFrame(step);
      } else {
        this.rafId = null;
      }
    };
    this.rafId = requestAnimationFrame(step);
  }

  destroy() {
    if (this.rafId !== null) {
      cancelAnimationFrame(this.rafId);
      this.rafId = null;
    }
    this.map.removeLayer(this.marker);
    if (this.trailLine) this.map.removeLayer(this.trailLine);
  }
}

class LiveRouteController {
  constructor(map, options = {}) {
    this.map = map;
    this.routeLine = null;
    this.lastOrigin = null;
    this.lastDest = null;
    this.inFlight = false;
    this.etaBox = options.etaBox || null;
    this.curDistKm = null;
    this.curEtaMin = null;
    this.etaRaf = null;
  }

  async updateRoute(ambLat, ambLng, patLat, patLng) {
    if (ambLat === null || ambLng === null || patLat === null || patLng === null) return;

    const directKm = haversineKm(ambLat, ambLng, patLat, patLng);
    const estMin = estimateEtaMinutes(directKm);
    this._animateEtaNumbers(directKm, estMin);

    const movedSinceRouteKm = this.lastOrigin
      ? haversineKm(this.lastOrigin[0], this.lastOrigin[1], ambLat, ambLng)
      : 999;
    const destChanged =
      !this.lastDest ||
      haversineKm(this.lastDest[0], this.lastDest[1], patLat, patLng) > 0.05;

    if (this.routeLine && movedSinceRouteKm < 0.15 && !destChanged) {
      return;
    }
    if (this.inFlight) return;

    this.inFlight = true;
    this.lastOrigin = [ambLat, ambLng];
    this.lastDest = [patLat, patLng];

    // Draw/keep immediate fallback straight dashed line while OSRM resolves
    if (!this.routeLine) {
      this._drawCoords([[ambLat, ambLng], [patLat, patLng]]);
    }

    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), 2500);
    try {
      const url = `https://router.project-osrm.org/route/v1/driving/${ambLng},${ambLat};${patLng},${patLat}?overview=full&geometries=geojson`;
      const resp = await fetch(url, { signal: controller.signal });
      if (!resp.ok) throw new Error("OSRM unavailable");
      const json = await resp.json();
      const route = (json.routes || [])[0];
      if (route && route.geometry && Array.isArray(route.geometry.coordinates)) {
        const latLngs = route.geometry.coordinates.map(([lng, lat]) => [lat, lng]);
        this._drawCoords(latLngs);
        if (typeof route.distance === "number" && typeof route.duration === "number") {
          this._animateEtaNumbers(route.distance / 1000, Math.max(1, Math.round(route.duration / 60)));
        }
      }
    } catch {
      // Fallback dashed straight line (non-blocking)
      this._drawCoords([[ambLat, ambLng], [patLat, patLng]]);
    } finally {
      clearTimeout(timer);
      this.inFlight = false;
    }
  }

  _drawCoords(latLngs) {
    if (!this.routeLine) {
      this.routeLine = L.polyline(latLngs, {
        color: "#2563EB",
        weight: 4,
        opacity: 0.85,
        className: "resq-route-line",
      }).addTo(this.map);
    } else {
      this.routeLine.setLatLngs(latLngs);
    }
  }

  _animateEtaNumbers(targetKm, targetMin) {
    if (!this.etaBox) return;
    this.etaBox.classList.remove("hidden");

    if (this.etaRaf) cancelAnimationFrame(this.etaRaf);
    if (RESQ_REDUCED_MOTION || this.curDistKm === null) {
      this.curDistKm = targetKm;
      this.curEtaMin = targetMin;
      this.etaBox.innerHTML = `<strong>~${targetMin} min</strong> (~${targetKm.toFixed(2)} km)`;
      return;
    }

    const startKm = this.curDistKm;
    const startMin = this.curEtaMin;
    const t0 = performance.now();
    const dur = 650;

    const tick = (now) => {
      const p = Math.min(1, (now - t0) / dur);
      const e = easeInOutCubic(p);
      const k = startKm + (targetKm - startKm) * e;
      const m = Math.round(startMin + (targetMin - startMin) * e);
      this.etaBox.innerHTML = `<strong>~${m} min</strong> (~${k.toFixed(2)} km)`;
      if (p < 1) {
        this.etaRaf = requestAnimationFrame(tick);
      } else {
        this.curDistKm = targetKm;
        this.curEtaMin = targetMin;
        this.etaRaf = null;
      }
    };
    this.etaRaf = requestAnimationFrame(tick);
  }

  destroy() {
    if (this.etaRaf) cancelAnimationFrame(this.etaRaf);
    if (this.routeLine) this.map.removeLayer(this.routeLine);
    this.routeLine = null;
  }
}
