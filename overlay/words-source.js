(() => {
  if (document.documentElement.dataset.show !== "words") return;
  const stage = document.getElementById("stage");
  const {minute, periods, totals, card, visible, play} = WordRanks;
  let cfg, last, updated = 0, pending = false, rendered = false;
  function fit() {
    stage.style.transform = "scale(" + Math.min(1, innerHeight / Math.max(stage.scrollHeight,1)) + ")";
  }
  function animate(now,restart) {
    const elapsed = cfg.interval ? ((now.getMinutes()%cfg.interval)*60+now.getSeconds())*1000+now.getMilliseconds() : 0;
    play(stage,cfg,{restart,elapsed});
    fit();
  }
  window.addEventListener("resize",()=>{ if (cfg && !stage.hidden) animate(new Date(),false); });
  function show() {
    const now = new Date();
    const stale = now.getHours() !== new Date(updated).getHours();
    const hidden = stage.hidden;
    stage.hidden = !cfg || !visible(now,cfg) || stale || Date.now()-updated > 15000;
    if (!stage.hidden && (hidden || !rendered)) {
      animate(now,hidden);
      rendered = true;
    }
  }
  async function refresh() {
    if (pending) return;
    pending = true;
    try {
      const now = new Date();
      const start = new Date(now);
      start.setHours(0,0,0,0);
      const end = minute(now)+1;
      const response = await fetch("/api/stats/words?start="+Math.min(minute(start),end-120)+"&end="+end,
        {cache:"no-store",signal:AbortSignal.timeout(8000)});
      if (!response.ok) return;
      const {minutes,display} = await response.json();
      if (JSON.stringify(cfg)!==JSON.stringify(display)) stage.hidden = true;
      cfg = display;
      const boards = periods(now,cfg).map(([title,a,b]) => [title,totals(minutes,a,b)]);
      const key = JSON.stringify([cfg,boards]);
      if (key !== last) {
        stage.replaceChildren(...boards.map(([title,data]) => card(title,data,cfg)));
        rendered = false;
        last = key;
      }
      updated = now.getTime();
      show();
    } catch { /* Retry after a server restart. */ }
    finally { pending = false; }
  }
  setInterval(() => {
    show();
    if (updated && Date.now()-updated < 3000 && minute(new Date()) !== minute(new Date(updated))) refresh();
  }, 80);
  setInterval(refresh, 3000);
  refresh();
})();
