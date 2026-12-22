/*
 * ModelScope 2.0 — 3D Curved Orbital Model Stage
 * Pure CSS 3D transforms + lightweight requestAnimationFrame physics (zero paid libs).
 * Displays REAL tracked models from catalog.json revolving around the central emblem.
 * Supports mouse tilt, drag-to-spin inertia, hover pause, 01/02/03 mode switch,
 * touch safety, and prefers-reduced-motion fallback.
 */
(function () {
  function reducedMotion() {
    return window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  }

  function pickRingModels(models, mode) {
    const clean = (models || []).filter((m) => m && !/:(batch|tee)$/i.test(m.id));
    let pool = clean;
    if (mode === "open") pool = clean.filter((m) => m.model_type === "open_weight");
    else if (mode === "prop") pool = clean.filter((m) => m.model_type === "proprietary");

    // Prioritize verified SWE-bench + newest releases + HF popular
    const ranked = [...pool].sort((a, b) => {
      const ba = a.best_swebench_verified != null ? 1 : 0;
      const bb = b.best_swebench_verified != null ? 1 : 0;
      if (bb !== ba) return bb - ba;
      return String(b.release_date || "").localeCompare(String(a.release_date || "")) || (b.popularity_downloads || 0) - (a.popularity_downloads || 0);
    });
    return ranked.slice(0, 16);
  }

  function cardHtml(m, idx, isUpper) {
    const esc = window.ModelScope.escapeHtml;
    const isRed = idx % 4 === 0;
    const badge = m.model_type === "open_weight" ? "OPEN" : "PROP";
    const bench = m.best_swebench_verified != null ? window.ModelScope.formatScore(m.best_swebench_verified) : "N/A";
    const price = window.ModelScope.formatPrice(m.input_price_per_1m);
    const ctx = window.ModelScope.formatContext(m.context_window);
    return `
      <a class="orbital-card ${isRed ? "orbital-card-signal" : ""} ${isUpper ? "orbital-upper" : "orbital-lower"}"
         href="./pages/model-detail.html?id=${encodeURIComponent(m.id)}"
         data-oidx="${idx}"
         aria-label="${esc(m.name)} by ${esc(m.developer_slug)}">
        <div class="oc-top">
          <span class="oc-dev">${esc(m.developer_slug)}</span>
          <span class="oc-badge">${badge}</span>
        </div>
        <div class="oc-name">${esc(m.name)}</div>
        <div class="oc-metrics">
          <span><strong>${esc(ctx)}</strong> ctx</span>
          <span><strong>${esc(price)}</strong>/1M</span>
          <span><strong>${esc(bench)}</strong> SWE</span>
        </div>
        <div class="oc-foot">
          <span>${esc(m.release_date || "N/A")}</span>
          <span>INSPECT →</span>
        </div>
      </a>`;
  }

  function mountOrbitalStage(mountId, models) {
    const host = document.getElementById(mountId);
    if (!host) return;

    let mode = "all"; // all | open | prop
    let paused = false;
    let hoverPaused = false;
    let angle = 0;
    let velocity = 0.095; // deg per frame approx
    let baseSpeed = 0.095;
    let tiltX = -6;
    let targetTiltX = -6;
    let dragging = false;
    let lastX = 0;
    let rafId = null;

    host.innerHTML = `
      <div class="orbital-hud orbital-hud-top">
        <div class="oh-left"><span class="oh-dot"></span> MODELSCOPE // INTELLIGENCE</div>
        <div class="oh-modes" role="group" aria-label="Orbit filter mode">
          <button type="button" class="oh-mode active" data-omode="all">01 ALL</button>
          <span class="oh-sep">||</span>
          <button type="button" class="oh-mode" data-omode="open">02 OPEN</button>
          <span class="oh-sep">||</span>
          <button type="button" class="oh-mode" data-omode="prop">03 PROP</button>
        </div>
      </div>

      <div class="orbital-viewport" id="orbital-viewport">
        <div class="orbital-grid-bg" aria-hidden="true"></div>
        <div class="orbital-center-mark" aria-hidden="true">
          <div class="ocm-symbol-wrap">
            <img class="ocm-symbol-img" src="./assets/logo.svg" alt="">
          </div>
          <div class="ocm-label">MODELSCOPE</div>
        </div>
        <div class="orbital-scene" id="orbital-scene">
          <div class="orbital-ring" id="orbital-ring-upper"></div>
          <div class="orbital-ring" id="orbital-ring-lower"></div>
        </div>
      </div>

      <div class="orbital-hud orbital-hud-bottom">
        <div class="oh-left tabular" id="orbital-clock">UTC --:--:--</div>
        <div class="oh-hint">DRAG TO ORBIT · HOVER TO PAUSE</div>
        <div class="oh-right">
          <button type="button" class="oh-pause-btn" id="orbital-pause-btn" aria-label="Pause or play animation">PAUSE</button>
          <span class="tabular">©2026</span>
        </div>
      </div>`;

    const viewport = host.querySelector("#orbital-viewport");
    const scene = host.querySelector("#orbital-scene");
    const upperRing = host.querySelector("#orbital-ring-upper");
    const lowerRing = host.querySelector("#orbital-ring-lower");
    const clockEl = host.querySelector("#orbital-clock");
    const pauseBtn = host.querySelector("#orbital-pause-btn");

    function updateClock() {
      const now = new Date();
      clockEl.textContent = `UTC_${now.toISOString().slice(11, 19)}`;
    }
    updateClock();
    const clockTimer = setInterval(updateClock, 1000);

    function radiusForWidth() {
      const w = viewport.clientWidth || 1000;
      if (w < 520) return 245;
      if (w < 860) return 360;
      return 485;
    }

    function layoutRing(ringEl, items, offsetDeg, yShift, isUpper) {
      const r = radiusForWidth();
      ringEl.innerHTML = items.map((m, i) => cardHtml(m, i, isUpper)).join("");
      const cards = ringEl.querySelectorAll(".orbital-card");
      const step = 360 / Math.max(1, cards.length);
      cards.forEach((el, i) => {
        const deg = i * step + offsetDeg;
        el.style.transform = `rotateY(${deg}deg) translateZ(${r}px) translateY(${yShift}px)`;
      });
    }

    function populate() {
      const items = pickRingModels(models, mode);
      const half = Math.max(4, Math.ceil(items.length / 2));
      const upper = items.slice(0, half);
      const lower = items.slice(half);
      const isCompact = (viewport.clientWidth || 1000) < 600;
      layoutRing(upperRing, upper, 0, isCompact ? -86 : -106, true);
      layoutRing(lowerRing, lower.length ? lower : upper, 22, isCompact ? 62 : 82, false);

      host.querySelectorAll(".orbital-card").forEach((card) => {
        card.addEventListener("mouseenter", () => { hoverPaused = true; });
        card.addEventListener("mouseleave", () => { hoverPaused = false; });
      });
    }

    populate();

    if (reducedMotion()) {
      scene.classList.add("orbital-reduced");
      upperRing.style.transform = "rotateY(0deg)";
      lowerRing.style.transform = "rotateY(0deg)";
      pauseBtn.style.display = "none";
      return () => clearInterval(clockTimer);
    }

    function frame() {
      if (!dragging) {
        if (!paused && !hoverPaused) {
          velocity += (baseSpeed - velocity) * 0.06;
          angle += velocity;
        } else {
          velocity *= 0.88;
        }
      }
      tiltX += (targetTiltX - tiltX) * 0.08;
      scene.style.transform = `rotateX(${tiltX.toFixed(2)}deg)`;
      upperRing.style.transform = `rotateY(${angle.toFixed(2)}deg)`;
      lowerRing.style.transform = `rotateY(${(-angle * 0.78 + 18).toFixed(2)}deg)`;
      // Subtle depth dimming so foreground cards stay razor crisp & back cards add atmosphere
      [
        { ring: upperRing, rot: angle, off: 0 },
        { ring: lowerRing, rot: -angle * 0.78 + 18, off: 22 },
      ].forEach(({ ring, rot, off }) => {
        const cards = ring.children;
        const step = 360 / Math.max(1, cards.length);
        for (let i = 0; i < cards.length; i++) {
          const rad = ((i * step + off + rot) * Math.PI) / 180;
          const depth = (Math.cos(rad) + 1) * 0.5; // 1 = front, 0 = back
          cards[i].style.opacity = (0.24 + depth * 0.76).toFixed(2);
          cards[i].style.pointerEvents = depth > 0.35 ? "auto" : "none";
        }
      });
      rafId = requestAnimationFrame(frame);
    }
    rafId = requestAnimationFrame(frame);

    // Subtle pointer tilt
    viewport.addEventListener("pointermove", (e) => {
      const rect = viewport.getBoundingClientRect();
      const ny = (e.clientY - rect.top) / Math.max(1, rect.height) - 0.5;
      targetTiltX = -ny * 18;
      if (dragging) {
        const dx = e.clientX - lastX;
        lastX = e.clientX;
        velocity = dx * 0.25;
        angle += velocity;
      }
    });

    viewport.addEventListener("pointerdown", (e) => {
      if (e.target.closest("a, button")) return;
      dragging = true;
      lastX = e.clientX;
      viewport.classList.add("is-dragging");
    });
    window.addEventListener("pointerup", () => {
      dragging = false;
      viewport.classList.remove("is-dragging");
    });
    viewport.addEventListener("mouseleave", () => { targetTiltX = -6; });

    pauseBtn.addEventListener("click", () => {
      paused = !paused;
      pauseBtn.textContent = paused ? "PLAY" : "PAUSE";
    });

    host.querySelectorAll("[data-omode]").forEach((btn) => {
      btn.addEventListener("click", () => {
        host.querySelectorAll("[data-omode]").forEach((b) => b.classList.remove("active"));
        btn.classList.add("active");
        mode = btn.dataset.omode;
        baseSpeed = mode === "all" ? 0.095 : mode === "open" ? 0.12 : 0.105;
        populate();
      });
    });

    let resizeTimer = null;
    window.addEventListener("resize", () => {
      clearTimeout(resizeTimer);
      resizeTimer = setTimeout(populate, 140);
    });

    return () => {
      if (rafId) cancelAnimationFrame(rafId);
      clearInterval(clockTimer);
    };
  }

  window.ModelScopeOrbit = { mountOrbitalStage };
})();
