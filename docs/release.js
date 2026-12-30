// The page works from disk as well as on GitHub Pages. All design data is local.
(() => {
  "use strict";
  const byId = id => document.getElementById(id);
  const en = document.documentElement.lang === "en";
  const t = (zh, english) => en ? english : zh;
  const buttons = selector => Array.from(document.querySelectorAll(selector));
  const gallery = buttons("[data-image]");
  const screenshot = byId("shot");
  const dialog = byId("large");

  for (const control of gallery) {
    control.onclick = () => {
      const file = "media/" + control.dataset.image;
      screenshot.src = file;
      byId("preview").href = byId("zoom").href = file;
      byId("caption").textContent = screenshot.alt = control.dataset.caption;
      gallery.forEach(item => item.setAttribute("aria-pressed", item === control));
    };
  }
  function enlarge(event) {
    if (!dialog.showModal || event.ctrlKey || event.metaKey || event.shiftKey) return;
    event.preventDefault();
    const full = dialog.querySelector("img");
    full.src = screenshot.src;
    full.alt = screenshot.alt;
    dialog.showModal();
  }
  byId("preview").onclick = byId("zoom").onclick = enlarge;
  dialog.onclick = event => { if (event.target === dialog) dialog.close(); };

  const copy = byId("copy");
  const label = copy.textContent;
  let timer;
  copy.onclick = async () => {
    const code = byId("code");
    try {
      await navigator.clipboard.writeText(code.textContent);
      copy.textContent = t("已复制", "Copied");
    } catch {
      const range = document.createRange();
      range.selectNodeContents(code);
      const selection = getSelection();
      selection.removeAllRanges();
      selection.addRange(range);
      copy.textContent = t("请按 Ctrl+C", "Press Ctrl+C");
    }
    clearTimeout(timer);
    timer = setTimeout(() => { copy.textContent = label; }, 2300);
  };

  // Timestamp/value pairs in ns from assets/reference.vcd, scope tb_pulse_counter.
  const trace = {
    clk: [[0,0],[5,1],[10,0],[15,1],[20,0],[25,1],[30,0],[35,1],[40,0],[45,1],[50,0],[55,1],[60,0],[65,1],[70,0],[75,1],[80,0],[85,1],[90,0],[95,1],[100,0],[105,1],[110,0],[115,1],[120,0],[125,1],[130,0],[135,1],[140,0],[145,1],[150,0],[155,1],[160,0],[165,1],[170,0],[175,1],[180,0],[185,1],[190,0],[195,1],[200,0]],
    rst_n: [[0,0],[20,1],[152,0],[160,1]],
    enable: [[0,0],[20,1],[60,0],[80,1]],
    count: [[0,0],[25,1],[35,2],[45,3],[55,4],[85,5],[95,6],[105,7],[115,0],[125,1],[135,2],[145,3],[152,0],[165,1],[175,2],[185,3],[195,4]],
    carry: [[0,0],[115,1],[125,0]],
  };
  const plot = byId("plot");
  const svg = byId("traces");
  const a = byId("a");
  const b = byId("b");
  const end = 200;
  const colors = ["#55dfbe", "#63c8ef", "#78a9ff", "#b3a3ff", "#f4c176"];
  const presets = buttons("[data-a]");
  const messages = [
    byId("explain").textContent,
    t("enable 在 60 ns 到 80 ns 之间为 0。两个上升沿过后，count 仍为 4。", "Enable is low from 60 to 80 ns. Count stays at 4 through two rising clock edges."),
    t("152 ns 时，rst_n 拉低，count 立即清零。复位在 160 ns 释放。", "At 152 ns, rst_n goes low and count immediately clears. Reset is released at 160 ns."),
  ];
  function valueAt(changes, at) {
    let value = changes[0][1];
    for (const [time, next] of changes) {
      if (time > at) break;
      value = next;
    }
    return value;
  }
  function svgNode(tag, attrs, body = "") {
    const el = document.createElementNS("http://www.w3.org/2000/svg", tag);
    for (const key in attrs) el.setAttribute(key, attrs[key]);
    el.textContent = body;
    svg.append(el);
  }
  function render() {
    const width = plot.clientWidth;
    if (!width) return;
    const x = time => time * width / end;
    const step = width > 635 ? 20 : width > 355 ? 40 : 100;
    svg.replaceChildren();
    for (let time = 0; time <= end; time += 10) {
      const major = time % step === 0;
      const pos = x(time);
      if (major) {
        const align = !time ? "start" : time === end ? "end" : "middle";
        svgNode("text", {x:!time ? 6 : pos, y:35, fill:"#94afbf", "text-anchor":align}, time + " ns");
      }
      svgNode("path", {d:"M" + pos + " 42V272", stroke:major ? "#29414e" : "#162f3c"});
    }
    const left = Math.min(x(+a.value), x(+b.value));
    svgNode("rect", {x:left, y:42, width:Math.abs(x(a.value) - x(b.value)), height:230, fill:"#87c8dc", opacity:".085"});
    Object.entries(trace).forEach(([name, changes], i) => {
      const y = 65 + i * 46;
      const color = colors[i];
      svgNode("path", {d:"M0 " + (y-23) + "H" + width, stroke:"#1a333c"});
      if (name === "count") {
        changes.forEach(([time, value], j) => {
          const l = x(time);
          const r = x(changes[j + 1]?.[0] ?? end);
          const gap = Math.min(4, (r - l) / 4);
          const points = [[l,y],[l+gap,y-10],[r-gap,y-10],[r,y],[r-gap,y+10],[l+gap,y+10]];
          svgNode("polygon", {points:points.map(p => p.join(",")).join(" "), fill:color, "fill-opacity":.075, stroke:color, "stroke-width":1.25});
          if (r - l >= 13) svgNode("text", {x:(l+r)/2, y:y+4, fill:"#cfc9ff", "text-anchor":"middle"}, value);
        });
        return;
      }
      let path = "";
      for (const [time, value] of changes) {
        const pos = y + (value ? -10 : 10);
        path += path ? "H" + x(time) + "V" + pos : "M0 " + pos;
      }
      svgNode("path", {d:path + "H" + width, stroke:color, "stroke-width":1.75, fill:"none"});
    });
  }
  let scheduled = false;
  function schedule() {
    if (!scheduled) requestAnimationFrame(() => {
      scheduled = false;
      render();
    });
    scheduled = true;
  }
  function update() {
    const av = +a.value, bv = +b.value;
    for (const cursor of [a, b]) {
      const time = cursor.value;
      byId("line-" + cursor.id).style.left = 100 * time / end + "%";
      byId("time-" + cursor.id).textContent = time;
      cursor.setAttribute("aria-valuetext", time + " ns");
    }
    byId("delta").textContent = Math.abs(bv - av);
    for (const [name, entries] of Object.entries(trace)) {
      byId("sig-" + name).textContent = valueAt(entries, av);
    }
    let message = t("游标 A 与 B 处的数值", "Values at A and B") +
      "   ·   count  " + valueAt(trace.count, av) + " → " + valueAt(trace.count, bv) +
      "   ·   carry  " + valueAt(trace.carry, av) + " → " + valueAt(trace.carry, bv);
    presets.forEach((button, i) => {
      const active = av === +button.dataset.a && bv === +button.dataset.b;
      button.setAttribute("aria-pressed", active);
      if (active) message = messages[i];
    });
    byId("explain").textContent = message;
    schedule();
  }
  presets.forEach(button => {
    button.onclick = () => {
      a.value = button.dataset.a;
      b.value = button.dataset.b;
      update();
    };
  });
  for (const cursor of [a,b]) {
    cursor.oninput = update;
    const line = byId("line-" + cursor.id);
    cursor.onfocus = () => line.classList.add("focus");
    cursor.onblur = () => line.classList.remove("focus");
  }
  let drag;
  function at(event) {
    const {left, width} = plot.getBoundingClientRect();
    return Math.max(0, Math.min(end, Math.round((event.clientX - left) * end / width)));
  }
  plot.onpointerdown = event => {
    if (!event.isPrimary || event.button !== 0) return;
    const time = at(event);
    const top = event.clientY - plot.getBoundingClientRect().top;
    const nearA = Math.abs(time - +a.value);
    const nearB = Math.abs(time - +b.value);
    const cursor = top < 30 && nearA < 8 ? a : top > 242 && nearB < 8 ? b :
      nearA === nearB ? (top < 136 ? a : b) : nearA < nearB ? a : b;
    plot.setPointerCapture(event.pointerId);
    drag = {pointer:event.pointerId, cursor};
    cursor.focus({preventScroll:true});
    cursor.value = time;
    update();
  };
  plot.onpointermove = event => {
    if (drag?.pointer !== event.pointerId) return;
    const next = at(event);
    if (+drag.cursor.value !== next) {
      drag.cursor.value = next;
      update();
    }
  };
  plot.onlostpointercapture = () => { drag = null; };
  new ResizeObserver(schedule).observe(plot);
  update();
})();
