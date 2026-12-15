// Анимации окна программы: переходы между вкладками, ползунок выбранной вкладки,
// раскрытие и сворачивание разделов, появление строк состояния.
//
// Вариант хранится в браузере (как тема) и задаётся атрибутом data-motion на <html>
// ещё до отрисовки (скрипт в index.html): smooth, spring, slide или none.
// Оверлей в OBS этот выбор не затрагивает, у него свои анимации (overlay/motion.js).
(() => {
  "use strict";

  const STORAGE_KEY = "uiMotion";
  const MODES = ["smooth", "spring", "slide", "none"];
  const root = document.documentElement;
  const mode = () => (MODES.includes(root.dataset.motion) ? root.dataset.motion : "smooth");
  const reducedMotion = matchMedia("(prefers-reduced-motion: reduce)");
  const animateUI = () => mode() !== "none" && !reducedMotion.matches;

  const SPRING = "cubic-bezier(.34, 1.56, .64, 1)";
  const EASE = "cubic-bezier(.2, .7, .2, 1)";

  // Кадры появления вкладки. dir: 1 — открыли вкладку правее прежней, -1 — левее.
  const PANEL_IN = {
    smooth: () => ({
      frames: [{ opacity: 0.55, transform: "translateY(4px)" }, { opacity: 1, transform: "none" }],
      options: { duration: 180, easing: EASE },
    }),
    spring: () => ({
      frames: [{ opacity: 0.55, transform: "translateY(8px) scale(0.99)" }, { opacity: 1, transform: "none" }],
      options: { duration: 280, easing: SPRING },
    }),
    slide: (dir) => ({
      frames: [{ opacity: 0.55, transform: `translateX(${14 * dir}px)` }, { opacity: 1, transform: "none" }],
      options: { duration: 210, easing: EASE },
    }),
  };

  // --- Вкладки ---
  const tabs = document.querySelector(".tabs");
  const tabButtons = tabs ? [...tabs.querySelectorAll(".tab")] : [];
  const order = tabButtons.map((b) => b.dataset.tab);
  let current = (tabButtons.find((b) => b.getAttribute("aria-selected") === "true") || {}).dataset?.tab;
  let panelMotion;

  // Ползунок под выбранной вкладкой: переезжает к новой, а не перепрыгивает
  let indicator = null;
  if (tabs) {
    indicator = document.createElement("span");
    indicator.className = "tab-indicator";
    indicator.setAttribute("aria-hidden", "true");
    tabs.prepend(indicator);
    tabs.classList.add("has-indicator");
  }

  function placeIndicator(instant) {
    const button = tabButtons.find((b) => b.getAttribute("aria-selected") === "true");
    if (!indicator || !button) return;
    if (instant) indicator.classList.add("no-transition");
    indicator.style.width = `${button.offsetWidth}px`;
    indicator.style.transform = `translateX(${button.offsetLeft}px)`;
    if (instant) {
      void indicator.offsetWidth; // применить без перехода
      indicator.classList.remove("no-transition");
    }
  }

  document.addEventListener("tabchange", (event) => {
    const name = event.detail;
    placeIndicator(false);
    const prev = current;
    current = name;
    const make = PANEL_IN[mode()];
    const panel = document.getElementById(`tab-${name}`);
    if (!animateUI() || !make || !panel || prev === name) return;
    panelMotion?.cancel();
    const dir = order.indexOf(name) >= order.indexOf(prev) ? 1 : -1;
    const { frames, options } = make(dir);
    panelMotion = panel.animate(frames, options);
  });
  window.addEventListener("resize", () => placeIndicator(true));
  if (document.fonts) document.fonts.ready.then(() => placeIndicator(true));
  placeIndicator(true);

  // --- Сворачиваемые разделы ---
  const folded = { height: "0px", opacity: 0, marginTop: "0px" };
  const resizing = new Map();

  function bodyFrame(body) {
    const style = getComputedStyle(body);
    return { height: style.height, opacity: style.opacity, marginTop: style.marginTop };
  }

  function resizeBody(body, from, opening, settle) {
    const running = resizing.get(body);
    running?.animation.cancel();
    resizing.delete(body);
    const to = opening ? bodyFrame(body) : folded;
    if (!animateUI() || from.height === to.height) {
      body.classList.remove("resizing");
      settle();
      return;
    }

    body.classList.add("resizing");
    const spring = mode() === "spring";
    const animation = body.animate([from, to], {
      duration: opening ? (spring ? 275 : 220) : 180,
      easing: EASE,
      fill: "both",
    });
    const finish = () => {
      if (resizing.get(body)?.animation !== animation) return;
      resizing.delete(body);
      settle();
      animation.cancel();
      body.classList.remove("resizing");
    };
    resizing.set(body, { animation, finish });
    animation.onfinish = finish;
  }

  for (const details of document.querySelectorAll("details[data-animated-details]")) {
    const summary = details.querySelector(":scope > summary");
    const body = details.querySelector(":scope > .disclosure-body");
    if (!summary || !body) continue;

    summary.addEventListener("click", (event) => {
      if (!animateUI() || event.defaultPrevented) return;
      event.preventDefault();
      const opening = !details.open || details.classList.contains("closing");
      const from = details.open ? bodyFrame(body) : folded;
      details.open = true;
      details.classList.toggle("closing", !opening);
      body.inert = !opening;
      resizeBody(body, from, opening, () => {
        details.open = opening;
        details.classList.remove("closing");
        body.inert = false;
      });
    });
    details.addEventListener("toggle", () => {
      // Событие может закончиться, пока раскрытие ещё идёт.
      if (!details.open && resizing.has(body)) {
        const running = resizing.get(body);
        resizing.delete(body);
        running.animation.cancel();
        body.classList.remove("resizing");
        details.classList.remove("closing");
        body.inert = false;
      }
    });
  }

  function animateSection(section, opening) {
    const body = section.querySelector(":scope > .section-body");
    if (!body) return;
    if (!opening) section.classList.add("closing"); // тело видно, пока сворачивается
    const from = opening && !resizing.has(body) ? folded : bodyFrame(body);
    body.inert = !opening;
    resizeBody(body, from, opening, () => section.classList.remove("closing"));
  }

  const sectionObserver = new MutationObserver((records) => {
    for (const record of records) {
      const section = record.target;
      const old = (record.oldValue || "").split(/\s+/);
      if (!old.includes("collapsible")) continue; // разметку раздела только что построил sections.js
      const was = old.includes("collapsed");
      const now = section.classList.contains("collapsed");
      if (was !== now && section.classList.contains("collapsible")) animateSection(section, !now);
    }
  });
  for (const section of document.querySelectorAll(".section")) {
    sectionObserver.observe(section, { attributes: true, attributeFilter: ["class"], attributeOldValue: true });
  }

  // --- Строки состояния: новое сообщение мягко проявляется ---
  const statusObserver = new MutationObserver((records) => {
    if (!animateUI()) return;
    const seen = new Set();
    for (const record of records) {
      const node = record.target.nodeType === 1 ? record.target : record.target.parentElement;
      const line = node?.closest(".status-line");
      if (!line || seen.has(line) || !line.textContent.trim()) continue;
      seen.add(line);
      line.animate(
        [{ opacity: 0.55 }, { opacity: 1 }],
        { duration: 150, easing: EASE }
      );
    }
  });
  for (const line of document.querySelectorAll(".status-line")) {
    statusObserver.observe(line, { childList: true, characterData: true, subtree: true });
  }

  function settleMotion() {
    panelMotion?.cancel();
    for (const running of resizing.values()) running.finish();
  }

  reducedMotion.addEventListener("change", () => {
    if (reducedMotion.matches) settleMotion();
    placeIndicator(true);
  });

  // --- Выбор на вкладке «Оверлеи» ---
  const select = document.getElementById("ui-motion");
  if (select) {
    select.value = mode();
    select.addEventListener("change", () => {
      root.dataset.motion = select.value;
      settleMotion();
      try {
        localStorage.setItem(STORAGE_KEY, select.value);
      } catch (e) {
        // без хранилища выбор продержится до перезапуска
      }
      // Сразу показать, как это выглядит: раздел «Анимации» появляется заново
      const section = select.closest(".section");
      const make = PANEL_IN[select.value];
      if (animateUI() && section && make) {
        const { frames, options } = make(1);
        panelMotion = section.animate(frames, options);
      }
    });
  }
})();
