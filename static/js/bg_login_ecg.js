/* Realistic 72 BPM PQRST Hospital ECG Monitor Canvas for RESQ360 Login/Register */

function ecgPqrstValue(phase) {
  // phase in [0, 1) representing one 833.33ms cardiac cycle (72 BPM)
  const p = ((phase % 1) + 1) % 1;
  // P wave (small rounded upward deflection)
  if (p >= 0.10 && p <= 0.18) {
    return 0.15 * Math.sin(((p - 0.10) / 0.08) * Math.PI);
  }
  // Q dip (small sharp negative)
  if (p >= 0.22 && p < 0.25) {
    return -0.20 * Math.sin(((p - 0.22) / 0.03) * Math.PI);
  }
  // R spike (tall sharp positive peak)
  if (p >= 0.25 && p < 0.29) {
    return 1.00 * Math.sin(((p - 0.25) / 0.04) * Math.PI);
  }
  // S dip (sharp negative rebound)
  if (p >= 0.29 && p < 0.33) {
    return -0.32 * Math.sin(((p - 0.29) / 0.04) * Math.PI);
  }
  // T wave (broader rounded repolarization wave)
  if (p >= 0.42 && p <= 0.56) {
    return 0.28 * Math.sin(((p - 0.42) / 0.14) * Math.PI);
  }
  return 0;
}

function startLoginEcgCanvas(canvas, heartIconEl) {
  if (!canvas) return () => {};
  const ctx = canvas.getContext("2d");
  if (!ctx) return () => {};

  const BEAT_MS = 833.33; // 72 BPM
  const SWEEP_PERIOD_MS = 5200; // Full screen sweep every 5.2s
  const GAP_PX = 34;

  let width = 0;
  let height = 0;
  let dpr = 1;
  let rafId = null;
  let lastBeatIndex = -1;

  function resize() {
    dpr = Math.min(window.devicePixelRatio || 1, 2);
    width = window.innerWidth;
    height = window.innerHeight;
    canvas.width = Math.floor(width * dpr);
    canvas.height = Math.floor(height * dpr);
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  }

  function drawTrace(nowMs, yCenter, ampPx, speedMs, baseAlpha, colorRgb, withHead) {
    const sweepRatio = ((nowMs % speedMs) / speedMs);
    const headX = sweepRatio * width;
    const pxPerMs = width / speedMs;

    // Draw line in small segments so trail fades naturally behind headX and leaves erase gap ahead
    const step = 3;
    ctx.lineWidth = withHead ? 2.4 : 1.3;
    ctx.lineJoin = "round";
    ctx.lineCap = "round";

    for (let x = 0; x < width; x += step) {
      let distBehind = headX - x;
      if (distBehind < 0) distBehind += width;
      if (distBehind > width - GAP_PX) continue; // Erase gap ahead of sweep head

      const fade = Math.max(0.06, 1 - distBehind / (width - GAP_PX));
      const tAtX = nowMs - distBehind / pxPerMs;
      const val = ecgPqrstValue(tAtX / BEAT_MS);
      const y = yCenter - val * ampPx;

      const xNext = Math.min(width, x + step);
      let distNext = headX - xNext;
      if (distNext < 0) distNext += width;
      const tNext = nowMs - distNext / pxPerMs;
      const yNext = yCenter - ecgPqrstValue(tNext / BEAT_MS) * ampPx;

      ctx.strokeStyle = `rgba(${colorRgb}, ${(baseAlpha * fade).toFixed(3)})`;
      ctx.beginPath();
      ctx.moveTo(x, y);
      ctx.lineTo(xNext, yNext);
      ctx.stroke();
    }

    if (withHead) {
      const headVal = ecgPqrstValue(nowMs / BEAT_MS);
      const headY = yCenter - headVal * ampPx;
      ctx.save();
      ctx.shadowColor = "rgba(239, 68, 68, 0.95)";
      ctx.shadowBlur = 16;
      ctx.fillStyle = "#FFFFFF";
      ctx.beginPath();
      ctx.arc(headX, headY, 3.6, 0, Math.PI * 2);
      ctx.fill();
      ctx.restore();
    }
  }

  function frame(nowMs) {
    ctx.clearRect(0, 0, width, height);

    // Sync heart icon pulse with R-peak (phase ~0.27)
    const beatFloat = nowMs / BEAT_MS;
    const beatIdx = Math.floor(beatFloat);
    const phase = beatFloat - beatIdx;
    if (heartIconEl) {
      if (phase >= 0.25 && phase <= 0.42) {
        heartIconEl.classList.add("beat");
      } else {
        heartIconEl.classList.remove("beat");
      }
    }
    if (beatIdx !== lastBeatIndex && phase >= 0.26) {
      lastBeatIndex = beatIdx;
    }

    // 2 fainter background ECG traces at different speeds & heights
    drawTrace(nowMs + 1400, height * 0.28, 34, 7600, 0.22, "147, 197, 253", false);
    drawTrace(nowMs + 3100, height * 0.74, 38, 6400, 0.24, "252, 165, 165", false);

    // Main live hospital ECG trace
    const mainGlowBoost = phase >= 0.24 && phase <= 0.36 ? 0.92 : 0.72;
    drawTrace(nowMs, height * 0.50, 62, SWEEP_PERIOD_MS, mainGlowBoost, "248, 113, 113", true);

    if (!document.hidden) {
      rafId = requestAnimationFrame(frame);
    } else {
      rafId = null;
    }
  }

  function onVisibility() {
    if (!document.hidden && rafId === null) {
      rafId = requestAnimationFrame(frame);
    }
  }

  resize();
  rafId = requestAnimationFrame(frame);
  window.addEventListener("resize", resize);
  document.addEventListener("visibilitychange", onVisibility);

  return () => {
    if (rafId !== null) cancelAnimationFrame(rafId);
    window.removeEventListener("resize", resize);
    document.removeEventListener("visibilitychange", onVisibility);
  };
}
