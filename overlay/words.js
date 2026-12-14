"use strict";
const WordRanks = (() => {
  const minute = date => Math.floor(date.getTime() / 60000);
  const clock = date => date.toTimeString().slice(0, 5);
  const colors = ["#55dbca","#ffbb68","#90aaff","#ed91c2","#b7e377","#64bef7","#ff897a","#b69afa","#ebd566","#98b5bf"];
  function totals(data, start, end) {
    const map = new Map();
    for (const [t, counts] of Object.entries(data)) {
      if (+t < start || +t >= end) continue;
      for (const [word,n] of Object.entries(counts)) map.set(word, (map.get(word) || 0) + n);
    }
    return [...map].sort((a,b) => b[1]-a[1] || a[0].localeCompare(b[0]));
  }
  function periods(now, cfg) {
    const day = new Date(now);
    day.setHours(0,0,0,0);
    const hour = minute(now) - now.getMinutes() - (cfg.previous ? 60 : 0);
    const results = [];
    if (cfg.period !== "hour") results.push([cfg.language === "en" ? "Today" : "Сегодня", minute(day), minute(now)+1]);
    if (cfg.period !== "day") results.push([
      clock(new Date(hour*60000)) + " – " + clock(new Date((hour+60)*60000)), hour, hour+60
    ]);
    return results;
  }
  function visible(now, cfg) {
    return !cfg.interval || (now.getMinutes() % cfg.interval)*60 + now.getSeconds() < cfg.duration;
  }
  function node(tag, cls, text) {
    const el = document.createElement(tag);
    el.className = cls;
    if (text !== undefined) el.textContent = text;
    return el;
  }
  function card(title, data, cfg) {
    const rows = data.slice(0,cfg.size);
    const box = node("section","wr-card " + cfg.theme);
    const head = node("header","wr-head",(cfg.language === "en" ? "Top " : "Топ ")+cfg.size);
    head.append(node("span","",title));
    box.append(head);
    if (!rows.length) {
      box.append(node("div","wr-empty",cfg.language === "en" ? "No words yet" : "Пока нет слов"));
      return box;
    }
    const total = data.reduce((s,r) => s+r[1],0);
    const list = node("div","wr-list");
    const podium = node("div","wr-steps");
    const viewport = node("div","wr-viewport");
    const track = node("div","wr-track");
    if (cfg.theme === "podium") track.append(podium);
    let offset = 0;
    const slices = [];
    rows.forEach(([word,n],i) => {
      const row = node("div","wr-row");
      const medal = ["#ffd16a","#d1e4ff","#ffac80"][i];
      row.style.setProperty("--ink",cfg.theme==="podium" && medal ? medal : colors[i]);
      row.style.setProperty("--share",100*n/rows[0][1]+"%");
      row.style.setProperty("--i",i);
      row.append(node("b","",i+1), node("span","",word), node("strong","",n));
      (cfg.theme === "podium" && i < 3 ? podium : list).append(row);
      const next = offset + 360*n/total;
      slices.push(colors[i]+" "+offset+"deg "+(next-Math.min(2,(next-offset)/6))+"deg", "#344052 0 "+next+"deg");
      offset = next;
    });
    if (cfg.theme === "ring") {
      const ring = node("div","wr-ring");
      ring.style.background = "conic-gradient("+slices.join(",")+",#344052 0)";
      ring.append(node("strong","",total));
      box.append(ring);
    }
    if (list.childElementCount) track.append(list);
    viewport.append(track);
    box.append(viewport);
    return box;
  }
  function timing(cfg) {
    const duration = (cfg.duration || 10)*1000;
    const edge = Math.min(450,duration*.12);
    const available = duration-2*edge;
    return {duration,edge,cycle:available/Math.ceil(available/12000)};
  }

  const starts = new WeakMap();
  function play(stage,cfg,{preview=false,restart=false,elapsed=0}={}) {
    const {duration,edge,cycle} = timing(cfg);
    const now = performance.now();
    if (restart || !starts.has(stage)) starts.set(stage,now-elapsed);
    const age = Math.max(0,now-starts.get(stage));
    const effects = {
      slide:{opacity:0,transform:"translateY(16px)"},
      zoom:{opacity:0,transform:"scale(.90)"},
      fade:{opacity:0},none:{opacity:1}
    };
    const normal = {opacity:1,transform:"none"};
    for (const box of stage.children) {
      for (const animation of box.getAnimations({subtree:true})) animation.cancel();
      const scheduled = preview || cfg.interval;
      const frames = [
        {...effects[cfg.entrance || "slide"],offset:0},
        {...normal,offset:edge/duration},
        {...normal,offset:1-edge/duration},
        {...(scheduled ? effects[cfg.exit || "fade"] : normal),offset:1}
      ];
      box.animate(frames,{duration,delay:-age,iterations:preview ? Infinity : 1,
        fill:"both",easing:"linear"});
      const track = box.querySelector(".wr-track");
      if (!track) continue;
      const first = track.querySelector(".wr-steps");
      const rows = [...track.querySelectorAll(".wr-list .wr-row")];
      const height = first ? first.offsetHeight : rows.slice(0,3).reduce((s,r)=>s+r.offsetHeight,0);
      if (!height) continue;
      track.parentElement.style.height = height+"px";
      const distance = track.offsetHeight-height;
      if (distance<=0) continue;
      const start = "translateY(0)", end = "translateY(-"+distance+"px)";
      const period = preview ? duration : cycle;
      const inset = preview ? edge/duration : 0;
      track.animate([
        {transform:start,offset:0},{transform:start,offset:inset+.14},
        {transform:end,offset:.87-inset},{transform:end,offset:1}
      ],{duration:period,iterations:Infinity,delay:(preview ? 0 : edge)-age,fill:"both"});
    }
  }
  return {minute, clock, totals, periods, visible, card, node, play, timing};
})();
