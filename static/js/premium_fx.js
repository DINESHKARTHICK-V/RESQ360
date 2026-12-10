/* RESQ360 Premium Visual Effects: Always-On Floating Orbs Parallax & 3D Card Tilt */

(function initPremiumFx() {
  const sysReduced =
    window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  const isLowSpec =
    window.innerWidth < 768 ||
    (typeof navigator.hardwareConcurrency === "number" && navigator.hardwareConcurrency <= 4);

  // Floating ambient orbs canvas (always runs; only particle count scales on low-end)
  const stage = document.getElementById("resqBgStage");
  if (stage && !document.getElementById("resqOrbsCanvas")) {
    const canvas = document.createElement("canvas");
    canvas.id = "resqOrbsCanvas";
    canvas.className = "resq-orbs-canvas";
    stage.appendChild(canvas);

    const ctx = canvas.getContext("2d");
    const orbCount = isLowSpec ? 8 : 16;
    const theme = (document.body && document.body.dataset.bgTheme) || "login";
    const palette =
      theme === "user"
        ? ["rgba(45,212,191,0.24)", "rgba(229,57,53,0.18)", "rgba(56,189,248,0.22)"]
        : theme === "driver"
          ? ["rgba(229,57,53,0.24)", "rgba(37,99,235,0.24)", "rgba(250,204,21,0.16)"]
          : ["rgba(56,189,248,0.22)", "rgba(229,57,53,0.18)", "rgba(147,197,253,0.20)"];

    const orbs = Array.from({ length: orbCount }, (_, i) => ({
      x: Math.random(),
      y: Math.random(),
      r: 48 + Math.random() * 72,
      vx: (Math.random() - 0.5) * 0.00055,
      vy: (Math.random() - 0.5) * 0.00055,
      depth: 0.4 + Math.random() * 0.9,
      color: palette[i % palette.length],
    }));

    let px = 0;
    let py = 0;
    let w = 0;
    let h = 0;
    let rafId = null;

    function resize() {
      const dpr = Math.min(window.devicePixelRatio || 1, 2);
      w = window.innerWidth;
      h = window.innerHeight;
      canvas.width = Math.floor(w * dpr);
      canvas.height = Math.floor(h * dpr);
      if (ctx) ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    }

    function renderOrbs() {
      if (!ctx) return;
      ctx.clearRect(0, 0, w, h);
      for (const o of orbs) {
        o.x += o.vx;
        o.y += o.vy;
        if (o.x < -0.1 || o.x > 1.1) o.vx *= -1;
        if (o.y < -0.1 || o.y > 1.1) o.vy *= -1;

        const cx = o.x * w + (sysReduced ? 0 : px * 28 * o.depth);
        const cy = o.y * h + (sysReduced ? 0 : py * 28 * o.depth);
        const grad = ctx.createRadialGradient(cx, cy, 0, cx, cy, o.r);
        grad.addColorStop(0, o.color);
        grad.addColorStop(1, "transparent");
        ctx.fillStyle = grad;
        ctx.beginPath();
        ctx.arc(cx, cy, o.r, 0, Math.PI * 2);
        ctx.fill();
      }
      if (!document.hidden) {
        rafId = requestAnimationFrame(renderOrbs);
      } else {
        rafId = null;
      }
    }

    window.addEventListener("pointermove", (e) => {
      if (sysReduced || isLowSpec) return;
      px = e.clientX / Math.max(1, w) - 0.5;
      py = e.clientY / Math.max(1, h) - 0.5;
    }, { passive: true });

    window.addEventListener("deviceorientation", (e) => {
      if (sysReduced || typeof e.gamma !== "number" || typeof e.beta !== "number") return;
      px = Math.max(-0.5, Math.min(0.5, e.gamma / 45));
      py = Math.max(-0.5, Math.min(0.5, (e.beta - 45) / 45));
    }, { passive: true });

    document.addEventListener("visibilitychange", () => {
      if (!document.hidden && rafId === null) {
        rafId = requestAnimationFrame(renderOrbs);
      }
    });
    window.addEventListener("resize", resize);
    resize();
    renderOrbs();
  }

  // Subtle 3D tilt on cards (desktop high-spec only; skipped if sysReduced)
  if (!isLowSpec && !sysReduced) {
    document.addEventListener("pointermove", (e) => {
      const card = e.target.closest(".resq-card");
      if (card && !card.querySelector(".map-box")) {
        const r = card.getBoundingClientRect();
        const dx = (e.clientX - r.left) / r.width - 0.5;
        const dy = (e.clientY - r.top) / r.height - 0.5;
        card.style.transform = `perspective(900px) rotateX(${(-dy * 2.2).toFixed(2)}deg) rotateY(${(dx * 2.2).toFixed(2)}deg)`;
      }
    }, { passive: true });

    document.addEventListener("pointerout", (e) => {
      const card = e.target.closest(".resq-card");
      if (card && !card.contains(e.relatedTarget)) {
        card.style.transform = "";
      }
    });
  }
})();
