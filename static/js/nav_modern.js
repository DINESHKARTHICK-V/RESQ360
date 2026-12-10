/* Modern Navigation Controller: Sliding Active Pill, Tooltips, Ripple & Magnetic Hover */

(function initModernNav() {
  if (window.__resqNavInitialized) return;
  window.__resqNavInitialized = true;

  const isFinePointer = window.matchMedia && window.matchMedia("(hover: hover) and (pointer: fine)").matches;

  function setupNavContainer(container) {
    if (!container || container.dataset.navBound === "1") return;
    container.dataset.navBound = "1";

    let slider = container.querySelector(".nav-slider");
    if (!slider) {
      slider = document.createElement("span");
      slider.className = "nav-slider";
      slider.setAttribute("aria-hidden", "true");
      container.insertBefore(slider, container.firstChild);
    }

    function positionSlider(animate) {
      const active = container.querySelector("a.active");
      if (!active || container.offsetParent === null) {
        slider.style.opacity = "0";
        return;
      }
      if (!animate) {
        const prev = slider.style.transition;
        slider.style.transition = "none";
        slider.style.width = active.offsetWidth + "px";
        slider.style.height = active.offsetHeight + "px";
        slider.style.transform = `translate3d(${active.offsetLeft}px, ${active.offsetTop}px, 0)`;
        slider.style.opacity = "1";
        void slider.offsetWidth;
        slider.style.transition = prev;
      } else {
        slider.style.width = active.offsetWidth + "px";
        slider.style.height = active.offsetHeight + "px";
        slider.style.transform = `translate3d(${active.offsetLeft}px, ${active.offsetTop}px, 0)`;
        slider.style.opacity = "1";
      }
    }

    container._positionSlider = positionSlider;
    requestAnimationFrame(() => positionSlider(false));

    container.querySelectorAll("a").forEach((item) => {
      if (item.classList.contains("active")) {
        item.setAttribute("aria-current", "page");
      }
      attachItemInteractions(item);
    });
  }

  function attachItemInteractions(item) {
    if (item.dataset.navItemBound === "1") return;
    item.dataset.navItemBound = "1";

    // Create tooltip bubble from data-hint
    const hint = item.getAttribute("data-hint");
    if (hint && !item.querySelector(".nav-tooltip")) {
      const tip = document.createElement("span");
      tip.className = "nav-tooltip";
      tip.setAttribute("role", "tooltip");
      tip.textContent = hint;
      item.appendChild(tip);
    }

    // Tap ripple + icon bounce
    item.addEventListener("pointerdown", (e) => {
      const rect = item.getBoundingClientRect();
      const size = Math.max(rect.width, rect.height);
      const rip = document.createElement("span");
      rip.className = "nav-ripple";
      rip.style.width = rip.style.height = size + "px";
      rip.style.left = (e.clientX - rect.left - size / 2) + "px";
      rip.style.top = (e.clientY - rect.top - size / 2) + "px";
      item.appendChild(rip);
      item.classList.remove("nav-bouncing");
      void item.offsetWidth;
      item.classList.add("nav-bouncing");
      setTimeout(() => rip.remove(), 480);
    }, { passive: true });

    // Subtle magnetic follow on fine mouse pointers
    if (isFinePointer) {
      item.addEventListener("mousemove", (e) => {
        const rect = item.getBoundingClientRect();
        const dx = ((e.clientX - rect.left) / rect.width - 0.5) * 5;
        const dy = ((e.clientY - rect.top) / rect.height - 0.5) * 4;
        item.style.transform = `translate3d(${dx.toFixed(1)}px, ${(dy - 2).toFixed(1)}px, 0) scale(1.03)`;
      }, { passive: true });

      item.addEventListener("mouseleave", () => {
        item.style.transform = "";
      }, { passive: true });
    }
  }

  function initAll() {
    document.querySelectorAll(".desktop-nav, .mobile-bottom-nav").forEach(setupNavContainer);
    document.querySelectorAll(".nav-logout-btn").forEach(attachItemInteractions);
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", initAll, { once: true });
  } else {
    initAll();
  }

  let resizeRaf = null;
  window.addEventListener("resize", () => {
    if (resizeRaf) cancelAnimationFrame(resizeRaf);
    resizeRaf = requestAnimationFrame(() => {
      document.querySelectorAll(".desktop-nav, .mobile-bottom-nav").forEach((c) => {
        if (typeof c._positionSlider === "function") c._positionSlider(false);
      });
    });
  }, { passive: true });
})();
