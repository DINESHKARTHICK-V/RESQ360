/* Admin "Command Center" Canvas Network (nodes, connecting lines, pulsing blips) */

function startAdminCommandCanvas(canvas) {
  if (!canvas) return () => {};
  const ctx = canvas.getContext("2d");
  if (!ctx) return () => {};

  let width = 0;
  let height = 0;
  let dpr = 1;
  let rafId = null;

  const isLowSpec =
    window.innerWidth < 768 ||
    (typeof navigator.hardwareConcurrency === "number" && navigator.hardwareConcurrency <= 4);
  const nodeCount = isLowSpec ? 22 : 40;

  const nodes = Array.from({ length: nodeCount }, () => ({
    x: Math.random(),
    y: Math.random(),
    vx: (Math.random() - 0.5) * 0.00035,
    vy: (Math.random() - 0.5) * 0.00035,
    r: 1.8 + Math.random() * 1.8,
    blipPhase: Math.random() * Math.PI * 2,
    isAlert: Math.random() < 0.16,
  }));

  function resize() {
    dpr = Math.min(window.devicePixelRatio || 1, 2);
    width = window.innerWidth;
    height = window.innerHeight;
    canvas.width = Math.floor(width * dpr);
    canvas.height = Math.floor(height * dpr);
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  }

  function drawFrame(timeSec) {
    ctx.clearRect(0, 0, width, height);
    const maxDist = Math.min(width, height) * 0.18;

    for (let i = 0; i < nodes.length; i += 1) {
      const n = nodes[i];
      n.x += n.vx;
      n.y += n.vy;
      if (n.x < 0 || n.x > 1) n.vx *= -1;
      if (n.y < 0 || n.y > 1) n.vy *= -1;
      const px = n.x * width;
      const py = n.y * height;

      for (let j = i + 1; j < nodes.length; j += 1) {
        const m = nodes[j];
        const mx = m.x * width;
        const my = m.y * height;
        const dx = px - mx;
        const dy = py - my;
        const dist = Math.hypot(dx, dy);
        if (dist < maxDist) {
          const alpha = (1 - dist / maxDist) * 0.22;
          ctx.strokeStyle = `rgba(56, 189, 248, ${alpha.toFixed(3)})`;
          ctx.lineWidth = 1;
          ctx.beginPath();
          ctx.moveTo(px, py);
          ctx.lineTo(mx, my);
          ctx.stroke();
        }
      }

      const pulse = 0.5 + 0.5 * Math.sin(timeSec * 2.2 + n.blipPhase);
      ctx.fillStyle = n.isAlert
        ? `rgba(239, 68, 68, ${(0.45 + 0.4 * pulse).toFixed(2)})`
        : `rgba(56, 189, 248, ${(0.45 + 0.35 * pulse).toFixed(2)})`;
      ctx.beginPath();
      ctx.arc(px, py, n.r, 0, Math.PI * 2);
      ctx.fill();

      if (n.isAlert && pulse > 0.72) {
        ctx.strokeStyle = `rgba(239, 68, 68, ${(1 - pulse) * 1.4})`;
        ctx.lineWidth = 1.2;
        ctx.beginPath();
        ctx.arc(px, py, n.r + (pulse - 0.72) * 32, 0, Math.PI * 2);
        ctx.stroke();
      }
    }
  }

  function loop(nowMs) {
    if (!document.hidden) {
      drawFrame(nowMs * 0.001);
      rafId = requestAnimationFrame(loop);
    } else {
      rafId = null;
    }
  }

  function onVisibility() {
    if (!document.hidden && rafId === null) {
      rafId = requestAnimationFrame(loop);
    }
  }

  resize();
  rafId = requestAnimationFrame(loop);
  window.addEventListener("resize", resize);
  document.addEventListener("visibilitychange", onVisibility);

  return () => {
    if (rafId !== null) cancelAnimationFrame(rafId);
    window.removeEventListener("resize", resize);
    document.removeEventListener("visibilitychange", onVisibility);
  };
}
