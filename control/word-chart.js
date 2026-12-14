"use strict";

function createWordChart($, tr, language) {
  const { totals, clock, node } = WordRanks;
  const plot = $("chart");
  const number = n => n.toLocaleString(language);
  const clamp = (x, a, b) => Math.min(b, Math.max(a, x));
  let data = {}, origin, length, left, right, word = "", limit, drag, key;
  const label = m => m === length ? "24:00" : clock(new Date((origin + m)*60000));
  const pct = m => (100*m/length)+"%";

  function metric(title, value) {
    const box = node("div","wr-metric");
    box.append(node("span","",title), node("strong","",value));
    return box;
  }

  function updateSelection() {
    plot.style.setProperty("--left",pct(left));
    plot.style.setProperty("--right",pct(right));
    $("window").textContent = label(left)+" – "+label(right);
    $("reset").disabled = left === 0 && right === length;
    for (const [id,value,min,max] of [["start",left,0,right-1],["end",right,left+1,length]]) {
      const handle = $(id);
      for (const [name,n] of Object.entries({min,max,now:value,text:label(value)})) {
        handle.setAttribute("aria-value"+name,n);
      }
    }
    const rows = totals(data,origin+left,origin+right);
    const total = rows.reduce((sum,[,n])=>sum+n,0);
    const share = n => (total ? 100*n/total : 0).toLocaleString(language,{maximumFractionDigits:1})+"%";
    const count = rows.find(([w])=>w===word)?.[1] || 0;
    $("total").replaceChildren(
      metric(tr("Всего слов","Total words"),number(total)),
      metric(word || tr("Разных слов","Unique words"),number(word ? count : rows.length)),
      word ? metric(tr("Доля","Share"),share(count)) : metric(tr("Минут","Minutes"),number(right-left))
    );
    const ranking = rows.slice(0,limit).map(([name,n],i) => {
      const button = node("button","wr-rank");
      button.type = "button";
      button.style.setProperty("--fill",100*n/rows[0][1]+"%");
      button.setAttribute("aria-pressed",name === word);
      button.append(node("small","",i+1),node("span","",name),node("small","wr-share",share(n)),node("b","",number(n)));
      button.onclick = () => selectWord(name === word ? "" : name);
      return button;
    });
    $("ranking").replaceChildren(...ranking);
    if (!total) $("ranking").textContent = tr("За этот период совпадений нет","No matches in this period");
  }

  function draw() {
    // One column per half hour. Selection totals always use the original minute data.
    const bins = Array(Math.ceil(length/30)).fill(0);
    for (const [t,counts] of Object.entries(data)) {
      const index = Math.floor((+t-origin)/30);
      if (index < 0 || index >= bins.length) continue;
      bins[index] += word ? (Object.hasOwn(counts,word) ? counts[word] : 0)
        : Object.values(counts).reduce((a,b)=>a+b,0);
    }
    const max = Math.max(1,...bins);
    const step = Math.max(1,Math.ceil(max/3));
    const ticks = Math.ceil(max/step);
    const grid = plot.querySelector(".wr-grid");
    grid.replaceChildren();
    for (let i=0;i<=ticks;i++) {
      const tick = node("span","",number(i*step));
      tick.style.bottom = 100*i/ticks+"%";
      grid.append(tick);
    }
    $("bars").replaceChildren(...bins.map((n,i)=>{
      const bar = node("div","wr-column");
      bar.style.height = n ? Math.max(2,100*n/(step*ticks))+"%" : "0";
      bar.title = label(i*30)+"–"+label(Math.min(length,i*30+30))+" · "+number(n);
      return bar;
    }));
    $("axis").replaceChildren(...[0,1,2,3,4].map(i=>node("span","",label(Math.round(i*length/4)))));
    updateSelection();
  }

  function selectWord(value) {
    word = value;
    $("word").value = word;
    if (length) draw();
  }
  $("word").onchange = () => selectWord($("word").value);
  $("reset").onclick = () => {
    left = 0;
    right = length;
    updateSelection();
  };
  function move(edge,value) {
    if (edge === "start") left = clamp(value,0,right-1);
    else right = clamp(value,left+1,length);
    updateSelection();
  }
  for (const id of ["start","end"]) {
    $(id).onkeydown = event => {
      const value = id === "start" ? left : right;
      const increment = event.shiftKey ? 15 : 1;
      const target = {ArrowLeft:value-increment,ArrowRight:value+increment,
        ArrowUp:value+increment,ArrowDown:value-increment,Home:0,End:length}[event.key];
      if (target === undefined || !length) return;
      event.preventDefault();
      move(id,target);
    };
  }
  plot.onpointerdown = event => {
    if (!length || event.button !== 0 || drag) return;
    const rect = plot.getBoundingClientRect();
    const x = (event.clientX-rect.left)*length/rect.width;
    const edge = event.target === $("start") ? "start" : event.target === $("end") ? "end"
      : x>left && x<right && right-left<length ? "pan" : Math.abs(x-left)<Math.abs(x-right) ? "start" : "end";
    drag = {edge,x:event.clientX,left,right,ratio:length/rect.width};
    plot.setPointerCapture(event.pointerId);
    plot.classList.add("dragging");
  };
  plot.onpointermove = event => {
    if (!drag) return;
    const delta = Math.round((event.clientX-drag.x)*drag.ratio);
    if (drag.edge === "pan") {
      left = clamp(drag.left+delta,0,length-(drag.right-drag.left));
      right = left+drag.right-drag.left;
      updateSelection();
    } else move(drag.edge,(drag.edge==="start"?drag.left:drag.right)+delta);
  };
  plot.onlostpointercapture = () => {
    drag = null;
    plot.classList.remove("dragging");
  };
  return {
    reset() { origin = undefined; word = ""; key = null; },
    update(minutes,start,end,size) {
      const next = JSON.stringify([minutes,start,end,size]);
      if (drag || next === key) return;
      key = next;
      data = minutes;
      limit = size;
      if (origin !== start) {
        origin = start;
        length = end-start;
        left = 0;
        right = length;
      }
      const words = totals(data,start,end).map(([w])=>w);
      if (!words.includes(word)) word = "";
      $("word").replaceChildren(new Option(tr("Все слова","All words"),""),...words.map(w=>new Option(w,w)));
      $("word").value = word;
      draw();
    }
  };
}
