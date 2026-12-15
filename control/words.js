(() => {
  "use strict";
  const { minute, totals, periods, card, play } = WordRanks;
  const $ = id => document.getElementById("wr-" + id);
  const panel = document.getElementById("tab-statistics");
  const overlayPanel = document.getElementById("tab-look");
  const overlaySettings = document.getElementById("word-overlay");
  const language = document.documentElement.lang === "en" ? "en" : "ru";
  const tr = (ru,en) => language === "ru" ? ru : en;
  const today = () => new Date().toLocaleDateString("sv-SE");
  const fields = [...$("settings").querySelectorAll("select,input")];
  const chart = createWordChart($,tr,language);
  // DEV-BEGIN
  let generating = false;
  $("preset").onchange = () => {
    if ($("preset").value !== "custom") $("count").value = $("preset").value;
    else $("count").select();
  };
  $("count").oninput = () => { $("preset").value = "custom"; };
  async function changeDemo(create) {
    if (generating || saving) return;
    generating = true;
    ++request;
    $("generate").disabled = $("leave").disabled = true;
    $("demo-status").textContent = tr("Загрузка…","Loading…");
    try {
      const response = await fetch("/api/stats/demo", create ? {
        method:"POST", headers:{"Content-Type":"application/json"},
        body:JSON.stringify({count:+$("count").value,hours:+$("hours").value})
      } : {method:"DELETE"});
      if (!response.ok) throw Error();
      $("date").value = today();
      chart.reset();
      $("status").textContent = "";
      generating = false;
      await refresh();
      document.dispatchEvent(new Event("statschange"));
    } catch {
      $("demo-status").textContent = tr("Не удалось переключить режим","Could not switch mode");
    } finally {
      generating = false;
      $("generate").disabled = $("leave").disabled = false;
    }
  }
  $("generator").onsubmit = event => { event.preventDefault(); changeDemo(true); };
  $("leave").onclick = () => changeDemo(false);
  // DEV-END
  let cfg, request = 0, saving = false, previousDate = today();
  $("date").value = previousDate;
  const duration = $("duration");
  function validateDuration() {
    const interval = +$("interval").value;
    const max = interval ? interval*60-1 : 3600;
    duration.max = max;
    const overflow = interval && duration.valueAsNumber > max;
    duration.setAttribute("aria-invalid", String(!duration.validity.valid));
    $("duration-hint").textContent = overflow
      ? tr("Показ должен быть короче интервала. Максимум: ", "Show duration must be shorter than the interval. Maximum: ") + max
      : "";
    return duration.validity.valid;
  }
  duration.addEventListener("input", validateDuration);
  function enable() {
    fields.forEach(field => field.disabled = !cfg || saving);
    if (!cfg || saving) return;
    validateDuration();
    $("previous").disabled = cfg.period === "day";
  }
  function loadSettings(data) {
    cfg = {entrance:"slide",exit:"fade",...data};
    for (const field of fields) field.value = cfg[field.id.slice(3)];
    $("previous").value = cfg.previous ? "previous" : "current";
    enable();
  }
  enable();
  $("settings").addEventListener("change", async () => {
    if (!validateDuration()) {
      $("status").textContent = "";
      duration.reportValidity();
      return;
    }
    saving = true;
    ++request;
    enable();
    const choice = {language, previous:$("previous").value === "previous"};
    for (const key of ["size","interval","duration"]) choice[key] = +$(key).value;
    for (const key of ["theme","period","entrance","exit"]) choice[key] = $(key).value;
    preview(choice,true);
    try {
      const response = await fetch("/api/stats/display", {
        method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify(choice)
      });
      if (!response.ok) throw Error();
      const saved = await response.json();
      if (!saved.entrance) throw Error();
      cfg = saved;
      $("status").textContent = tr("Настройки сохранены","Settings saved");
    } catch {
      loadSettings(cfg);
      preview(cfg,true);
      $("status").textContent = tr("Не удалось сохранить настройки","Could not save settings");
    } finally {
      saving = false;
      enable();
      refresh();
    }
  });

  async function get(start,end) {
    const response = await fetch("/api/stats/words?start="+start+"&end="+end,{cache:"no-store"});
    if (!response.ok) throw Error();
    return response.json();
  }
  let previewKey, liveData = {};
  function preview(choice, restart=false) {
    const boards = periods(new Date(),choice).map(([title,a,b])=>[title,totals(liveData,a,b)]);
    const key = JSON.stringify([boards.map(([title,rows])=>[title,rows.slice(0,choice.size),rows.reduce((s,r)=>s+r[1],0)]),choice]);
    if (!restart && key === previewKey) return;
    const empty = boards.every(([,rows])=>!rows.length);
    const examples = tr("блин ой упс ничего-себе эх ну вот так ладно да", "oops wow whoa unbelievable oh well hey right okay yes")
      .split(" ").map((word,i)=>[word,[24,19,15,12,10,9,7,5,3,1][i]]);
    const stage = $("preview");
    stage.replaceChildren(...boards.map(([title,rows])=>card(
      empty ? tr("Пример","Sample")+" · "+title : title, empty ? examples : rows, choice
    )));
    play(stage,choice,{preview:true,restart});
    previewKey = key;
  }
  $("replay").onclick = () => { if (cfg) preview(cfg,true); };
  async function refresh() {
    if ((panel.hidden && (overlayPanel.hidden || !overlaySettings.open)) || saving) return;
    // DEV-BEGIN
    if (generating) return;
    // DEV-END
    const id = ++request;
    const now = new Date();
    const date = today();
    if ($("date").value === previousDate) $("date").value = date;
    previousDate = date;
    const from = new Date($("date").value+"T00:00");
    const start = minute(from);
    const end = minute(new Date(from.setDate(from.getDate()+1)));
    const midnight = new Date(now);
    midnight.setHours(0,0,0,0);
    const liveStart = Math.min(minute(midnight),minute(now)-119);
    try {
      const live = await get(liveStart,minute(now)+1);
      if (id !== request || saving) return;
      // DEV-BEGIN
      $("dev").hidden = live.demo === undefined;
      $("leave").hidden = !live.demo;
      $("demo-status").textContent = live.demo
        ? tr("Включён тестовый режим · ","Test mode active · ") + live.demo.toLocaleString(language) : "";
      if (document.body.classList.contains("demo-stats") !== !!live.demo) {
        document.body.classList.toggle("demo-stats",!!live.demo);
        document.dispatchEvent(new Event("statschange"));
      }
      // DEV-END
      if (JSON.stringify(cfg) !== JSON.stringify(live.display)) loadSettings(live.display);
      $("data-status").hidden = true;
      if (!panel.hidden) {
        const [leader] = totals(live.minutes, minute(midnight), minute(now)+1);
        $("word-of-day").hidden = !leader;
        if (leader) {
          $("day-word").textContent = leader[0];
          $("day-count").textContent = leader[1].toLocaleString(language);
        }
      }
      liveData = live.minutes;
      if (!overlayPanel.hidden && overlaySettings.open) preview(cfg);
      if (!panel.hidden && Number.isFinite(start)) {
        const selected = start === minute(midnight) ? live : await get(start,end);
        if (id === request && !saving && !panel.hidden) chart.update(selected.minutes,start,end,cfg.size);
      }
    } catch {
      if (id !== request) return;
      const error = tr("Не удалось загрузить статистику","Could not load statistics");
      if (!panel.hidden) {
        $("data-status").textContent = error;
        $("data-status").hidden = false;
      } else {
        $("status").textContent = error;
      }
    }
  }
  overlaySettings.addEventListener("toggle", () => {
    if (overlaySettings.open) {
      previewKey = null;
      refresh();
    }
  });
  $("date").onchange = refresh;
  document.addEventListener("tabchange",()=>{
    if (!overlayPanel.hidden) previewKey = null;
    refresh();
  });
  setInterval(refresh,5000);
  refresh();
})();
