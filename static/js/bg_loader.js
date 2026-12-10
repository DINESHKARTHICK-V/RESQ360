/* Role-based ambient background loader for RESQ360 */

(function initRoleBackground() {
  if (document.getElementById("resqBgStage")) return;
  const theme = (document.body && document.body.dataset.bgTheme) || "";
  if (!theme) return;

  const stage = document.createElement("div");
  stage.id = "resqBgStage";
  stage.className = "resq-bg-stage";
  stage.setAttribute("aria-hidden", "true");

  const ecgPath =
    "M0 64 H85 L100 64 L112 30 L126 98 L142 14 L158 88 L172 64 H255 L270 50 L284 64 H360";

  function buildEcgSvg(cls, strokeColor) {
    return `
      <svg class="ecg-svg-layer ${cls}" viewBox="0 0 720 120" preserveAspectRatio="none">
        <g>
          <path d="${ecgPath}" fill="none" stroke="${strokeColor}" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" />
          <path d="${ecgPath}" transform="translate(360 0)" fill="none" stroke="${strokeColor}" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" />
        </g>
      </svg>`;
  }

  let hudEl = null;
  if (theme === "login") {
    stage.innerHTML = `
      <div class="bg-login-grad"></div>
      <div class="bg-login-grid"></div>
      <div class="bg-login-beat-glow"></div>
      <canvas id="loginEcgCanvas" class="bg-admin-canvas"></canvas>
    `;
    hudEl = document.createElement("div");
    hudEl.className = "ecg-live-hud";
    hudEl.setAttribute("aria-hidden", "true");
    hudEl.innerHTML = `
      <span class="ecg-live-dot"></span>
      <span>LIVE</span>
      <span id="ecgHeartIcon" class="ecg-heart-icon">&#10084;</span>
      <span>72</span>
    `;
  } else if (theme === "user") {
    stage.innerHTML = `
      <div class="bg-guardian-aurora"></div>
      <div class="guardian-ring"></div>
      <div class="guardian-ring r2"></div>
      <div class="guardian-ring r3"></div>
      ${buildEcgSvg("guardian-ecg", "#5EEAD4")}
    `;
  } else if (theme === "driver") {
    stage.innerHTML = `
      <div class="bg-driver-sky"></div>
      <div class="bg-driver-siren-left"></div>
      <div class="bg-driver-siren-right"></div>
      <div class="road-perspective-wrap">
        <div class="road-surface">
          <div class="road-dashes"></div>
        </div>
      </div>
    `;
  } else if (theme === "admin") {
    stage.innerHTML = `
      <div class="bg-admin-base"></div>
      <div class="bg-admin-grid"></div>
      <div class="bg-admin-radar"></div>
      <canvas id="adminBgCanvas" class="bg-admin-canvas"></canvas>
    `;
  }

  document.body.prepend(stage);
  if (hudEl) document.body.appendChild(hudEl);

  if (theme === "login" && typeof startLoginEcgCanvas === "function") {
    const cleanup = startLoginEcgCanvas(
      document.getElementById("loginEcgCanvas"),
      document.getElementById("ecgHeartIcon")
    );
    window.addEventListener("pagehide", cleanup, { once: true });
  } else if (theme === "admin" && typeof startAdminCommandCanvas === "function") {
    const cleanup = startAdminCommandCanvas(document.getElementById("adminBgCanvas"));
    window.addEventListener("pagehide", cleanup, { once: true });
  }
})();
