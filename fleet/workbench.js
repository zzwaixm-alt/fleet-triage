"use strict";
const $ = id => document.getElementById(id);
const data = JSON.parse($("snapshot").textContent);
const {before, after, revision} = data;
const byCar = view => new Map(view.ranking.map(row => [row.vehicle_id, row]));
const prior = byCar(before), current = byCar(after);
const movement = id => prior.get(id).rank - current.get(id).rank;
const rules = {
  top: r => r.rank <= view.k,
  gaps: r => rules.top(r) && r.missing_sensors.length > 0,
  moved: r => movement(r.vehicle_id) !== 0,
  arrived: r => revision.affected.includes(r.vehicle_id),
  all: () => true
};
let view = after, filter = "top", selected = null, displayed = null;

function node(tag, text, style) {
  const el = document.createElement(tag);
  if (text != null) el.textContent = text;
  if (style) el.className = style;
  return el;
}
function pressed(el, active) {
  el.setAttribute("aria-pressed", String(active));
}
function cells(parent, ...contents) {
  const row = node("tr");
  for (const value of contents) {
    const cell = node("td");
    cell.append(value);
    row.append(cell);
  }
  parent.append(row);
  return row;
}
function metric(title, value, note) {
  const box = node("div");
  box.append(node("span", title), node("b", value));
  if (note) box.append(node("small", note));
  return box;
}

function queueView(resetScroll = true) {
  const query = $("search").value.trim();
  const rows = view.ranking.filter(r => rules[filter](r) && String(r.vehicle_id).includes(query));
  if (!rows.some(r => r.vehicle_id === selected)) selected = rows[0]?.vehicle_id ?? null;
  pressed($("original"), view === before);
  pressed($("revised"), view === after);
  for (const key of Object.keys(rules)) pressed($(key), filter === key);
  $("metrics").replaceChildren(
    metric("复核名额 · 前 5%", view.k, "共 " + view.ranking.length + " 辆"),
    metric("名单内末次缺失", view.ranking.filter(rules.gaps).length, "辆待核对"),
    metric("本批迟到读数", view.quality.late, "接纳 " + view.quality.accepted + " 条"),
    metric("两版名次变化", revision.rank_changes, "分数变化 " + revision.score_changes + " 辆")
  );
  $("results").textContent = rows.length + " 辆";
  $("roster").replaceChildren();
  for (const r of rows) {
    const id = r.vehicle_id;
    const rank = node("span", r.rank);
    const delta = movement(id);
    if (delta) rank.append(node("small", (delta > 0 ? "↑" : "↓") + Math.abs(delta),
                                delta > 0 ? "accent" : "warn"));
    const count = r.missing_sensors.length;
    const vehicle = node("button", id);
    vehicle.setAttribute("aria-label", "查看车辆 " + id);
    const row = cells($("roster"), rank, vehicle, r.score.toFixed(6),
                      node("span", count ? count + " 项" : "齐全", count ? "warn" : "accent"));
    row.setAttribute("aria-current", String(id === selected));
    row.onclick = () => {
      selected = id;
      for (const item of $("roster").rows) item.setAttribute("aria-current", String(item === row));
      detail();
      if (matchMedia("(max-width: 940px)").matches) $("detail").scrollIntoView();
    };
  }
  if (resetScroll) $("vehicles").scrollTop = 0;
  detail();
}

const labels = {accepted:"接纳", late:"迟到", out_of_order:"乱序", duplicate:"重传",
                conflict:"冲突隔离", bad_value:"数值隔离"};
function label(key) {
  return key === null ? "新到达" : labels[key] ?? key;
}
function detail() {
  $("empty").hidden = selected !== null;
  $("vehicleInfo").hidden = selected === null;
  if (selected === null) return;
  const a = prior.get(selected), b = current.get(selected);
  const car = view === before ? a : b;
  const side = view === before ? "原始版" : "修订版";
  $("vehicle").textContent = "车辆 " + selected;
  $("badge").textContent = rules.top(car) ? "前 5%" : "名单外";
  $("version").textContent = side + " · " + view.release.slice(0, 8);
  const score = metric("分数 · 原 → 修", a.score.toFixed(6) + " → " + b.score.toFixed(6));
  score.title = a.score + " → " + b.score;
  $("comparison").replaceChildren(
    metric("排名 · 原 → 修", a.rank + " → " + b.rank), score,
    metric("接纳 · 原 → 修", a.history_size + " → " + b.history_size + " 条")
  );
  $("missing").replaceChildren(node("span", car.missing_sensors.length ? "末次缺失" : "末次读数齐全"));
  for (const name of car.missing_sensors) {
    const button = node("button", name);
    button.onclick = () => { $("sensor").value = name; historyView(); };
    $("missing").append(button);
  }
  const late = car.history.filter(p => p.late).length;
  $("source").textContent = side + " · 本车迟到 " + late + " 条 · 规格 specs.csv 第 " + car.spec_row +
    " 行。上表按 readouts.csv 记录编号，表头为第 1 行。";
  const events = data.changes.filter(e => e.vehicle_id === selected);
  $("events").textContent = events.length ? "两版对照 · " + events.map(e =>
    "#" + e.row + " " + label(e.before) + " → " + label(e.after)).join("，") : "";
  if (displayed !== selected) $("sensor").selectedIndex = 0;
  displayed = selected;
  historyView();
}

function historyView() {
  const car = (view === before ? prior : current).get(selected);
  if (!car || $("queueView").hidden) return;
  const sensor = $("sensor").value;
  const index = data.sensors.indexOf(sensor);
  $("field").textContent = sensor;
  for (const el of $("missing").querySelectorAll("button")) pressed(el, el.textContent === sensor);
  $("history").replaceChildren();
  const points = [];
  for (const p of car.history) {
    const raw = data.values[p.row][index];
    const value = raw === null ? node("span", "缺失", "warn") : raw;
    const arrival = p.late ? "乱序 · 迟到" : p.out_of_order ? "乱序" : "顺序";
    const source = p.row > revision.arrival_offset + 1 ? p.row + " · 补传 " + (p.row - revision.arrival_offset) : p.row;
    cells($("history"), p.time, value, arrival, source);
    points.push({value:raw === null ? null : Number(raw), time:p.time, row:p.row});
  }
  $("evidence").scrollTop = 0;
  graph(points.reverse(), sensor);
}

function graph(points, sensor) {
  const host = $("graph");
  host.replaceChildren();
  const values = points.map(p => p.value).filter(Number.isFinite);
  if (!values.length) {
    host.append(node("p", "该传感器在接纳记录中全部缺失"));
    return;
  }
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  const width = Math.max(240, host.clientWidth);
  svg.setAttribute("viewBox", "0 0 " + width + " 126");
  svg.setAttribute("role", "img");
  svg.setAttribute("aria-label", sensor + " 历史曲线，逐条数值见下表");
  function mark(tag, props, text) {
    const shape = document.createElementNS(svg.namespaceURI, tag);
    for (const [k, v] of Object.entries(props)) shape.setAttribute(k, v);
    if (text != null) shape.textContent = text;
    svg.append(shape);
    return shape;
  }
  const low = Math.min(...values), high = Math.max(...values);
  const scale = Math.max(Math.abs(low), Math.abs(high)) || 1;
  const y = v => low === high ? 53 : 88 - 70 * (v / scale - low / scale) / (high / scale - low / scale);
  for (const v of new Set([low, high])) {
    mark("line", {x1:72, x2:width - 8, y1:y(v), y2:y(v), class:"guide"});
    mark("text", {x:0, y:y(v)+4}, Number(v.toPrecision(5)));
  }
  let previous = null;
  points.forEach((p, i) => {
    const x = points.length === 1 ? width / 2 : 78 + i * (width - 92) / (points.length - 1);
    if (width >= 88 + 34 * points.length || i === 0 || i === points.length - 1) {
      mark("text", {x, y:116, "text-anchor":"middle"}, "#" + p.row);
    }
    if (!Number.isFinite(p.value)) {
      previous = null;
      mark("text", {x, y:57, "text-anchor":"middle"}, "缺");
      return;
    }
    const cy = y(p.value);
    if (previous) mark("line", {x1:previous.x, y1:previous.cy, x2:x, y2:cy, class:"series"});
    const dot = mark("circle", {cx:x, cy, r:5});
    const hint = document.createElementNS(svg.namespaceURI, "title");
    hint.textContent = "时点 " + p.time + " · " + p.value;
    dot.append(hint);
    previous = {x, cy};
  });
  host.append(svg);
}

function switchPage(batch) {
  $("batchView").hidden = !batch;
  $("queueView").hidden = $("versions").hidden = batch;
  $("title").textContent = batch ? "批次核对" : "检修复核队列";
  pressed($("showQueue"), !batch);
  pressed($("showBatch"), batch);
  if (!batch) historyView();
}
function batchView() {
  const columns = {input:"输入", accepted:"接纳", duplicate:"重传", isolated:"隔离",
                   out_of_order:"其中乱序", late:"其中迟到"};
  for (const [key, name] of Object.entries(columns)) {
    cells($("counts"), name, before.quality[key], revision.arrivals[key], after.quality[key]);
  }
  $("account").textContent = "接纳对账　" + before.quality.accepted + " + " + revision.arrivals.accepted +
    " − " + revision.withdrawn + " 条撤销 = " + after.quality.accepted + " 条。";
  for (const e of data.changes) {
    const link = node("button", e.vehicle_id);
    link.onclick = () => {
      selected = e.vehicle_id;
      view = after;
      $("search").value = String(selected);
      filter = "all";
      switchPage(false);
      queueView();
      $("detail").scrollIntoView({block:"nearest"});
    };
    cells($("changes"), e.row, link, e.time, label(e.before), label(e.after));
  }
  $("offset").textContent = "点击车号查看修订后的证据。新增记录的合并行号减去 " +
    revision.arrival_offset + " 即为补传原件行号，均含表头。";
  const same = before.review_queue.every((v, i) => v === after.review_queue[i]);
  $("impact").textContent = "重算 " + revision.affected.length + " 辆，复用 " + revision.reused +
    " 辆的分数。复核名单新增 " + revision.entered.length + " 辆，移出 " + revision.exited.length +
    " 辆。" + (same ? "名单与顺序均未改变。" : "名单或顺序有变化。");
  const refs = {"原始发布":before.release, "修订发布":after.release, "原始批次":before.batch_id,
                "修订批次":after.batch_id, "补传原件":revision.delta_sha256, "模型包":data.model};
  for (const [label, hash] of Object.entries(refs)) $("hashes").append(node("dt", label), node("dd", hash));
}

for (const name of data.sensors) $("sensor").append(node("option", name));
$("sensor").onchange = historyView;
$("showQueue").onclick = () => switchPage(false);
$("showBatch").onclick = () => switchPage(true);
$("search").oninput = () => { filter = "all"; queueView(); };
for (const key of Object.keys(rules)) {
  $(key).onclick = () => { $("search").value = ""; filter = key; queueView(); };
}
$("original").onclick = () => { view = before; queueView(); };
$("revised").onclick = () => { view = after; queueView(); };
window.addEventListener("resize", historyView);
batchView();
queueView();
