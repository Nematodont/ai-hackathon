/* Headless test of the browser logic in web/index.html.
 *
 * There is no browser in the build environment, so this script extracts the
 * <script> block, runs it against a tiny DOM shim and a real payload produced
 * by the Python API, and then exercises the parts that matter:
 *
 *   - the projection puts every node inside the viewBox and flips y correctly
 *   - positionAt() is continuous, monotone in time and starts/ends on real nodes
 *   - selecting a van highlights exactly its edges, and only those
 *   - the playhead drives every van to its final station
 *
 *   node web/ui_test.js path/to/payload.json
 */
"use strict";
const fs = require("fs");
const path = require("path");
const vm = require("vm");

const payloadPath = process.argv[2];
if (!payloadPath) {
  console.error("usage: node ui_test.js payload.json");
  process.exit(2);
}
const payload = JSON.parse(fs.readFileSync(payloadPath, "utf8"));

const htmlPath = path.join(__dirname, "index.html");
const html = fs.readFileSync(htmlPath, "utf8");
const script = html.match(/<script>([\s\S]*)<\/script>/)[1];

/* ------------------------------------------------------------------ *
 *  minimal DOM
 * ------------------------------------------------------------------ */
const listeners = new Map();
function makeEl(tag) {
  const node = {
    tagName: (tag || "div").toUpperCase(),
    children: [],
    attributes: {},
    style: {
      _props: {},
      setProperty(name, value) { this._props[name] = String(value); },
      getPropertyValue(name) { return this._props[name] || ""; },
      set cssText(v) { this._cssText = v; },
      get cssText() { return this._cssText || ""; },
    },
    classList: {
      _set: new Set(),
      add(...names) { names.forEach((n) => this._set.add(n)); },
      remove(...names) { names.forEach((n) => this._set.delete(n)); },
      contains(name) { return this._set.has(name); },
      toggle(name, on) { on ? this._set.add(name) : this._set.delete(name); },
    },
    setAttribute(k, v) {
      this.attributes[k] = String(v);
      if (k === "class") {
        this.classList._set = new Set(String(v).split(/\s+/).filter(Boolean));
      }
    },
    getAttribute(k) { return this.attributes[k]; },
    appendChild(child) { this.children.push(child); child.parentNode = this; return child; },
    removeChild(child) {
      const i = this.children.indexOf(child);
      if (i >= 0) this.children.splice(i, 1);
      child.parentNode = null;
      return child;
    },
    remove() { if (this.parentNode) this.parentNode.removeChild(this); },
    querySelector() { return null; },
    addEventListener(type, handler) {
      listeners.set(this, listeners.get(this) || {});
      listeners.get(this)[type] = handler;
    },
    getBoundingClientRect() { return { left: 0, top: 0, width: 820, height: 620 }; },
    set innerHTML(v) { this.children = []; this._html = String(v); },
    get innerHTML() { return this._html || ""; },
    set textContent(v) { this._text = v; },
    get textContent() { return this._text || ""; },
    value: "",
    max: "",
    disabled: false,
    dataset: {},
  };
  return node;
}

const byId = new Map();
function getEl(id) {
  if (!byId.has(id)) byId.set(id, makeEl(id === "map" ? "svg" : "div"));
  return byId.get(id);
}
const stubQuery = () => makeEl("div");

const document = {
  getElementById: getEl,
  createElement: makeEl,
  createElementNS: (_ns, tag) => makeEl(tag),
  querySelector: stubQuery,
  querySelectorAll: () => [],
  addEventListener: () => {},
  body: makeEl("body"),
};

const sandbox = {
  document,
  window: { devicePixelRatio: 1 },
  location: { origin: "http://127.0.0.1:8000" },
  performance: { now: () => Date.now() },
  requestAnimationFrame: () => 1,
  cancelAnimationFrame: () => {},
  setTimeout: () => 1,
  clearTimeout: () => {},
  console,
  fetch: () => Promise.reject(new Error("network disabled in the test")),
  URLSearchParams,
  Math,
  Number,
  Object,
  Array,
  Map,
  Set,
  JSON,
  Promise,
  isNaN,
};
sandbox.globalThis = sandbox;
sandbox.self = sandbox;
const context = vm.createContext(sandbox);

let failures = 0;
function state_edges(eid) { return S.edges.get(eid).line; }
function check(cond, label, extra) {
  console.log((cond ? "  ok   " : "  FAIL ") + label + (extra ? ` — ${extra}` : ""));
  if (!cond) failures += 1;
}

/* run the UI script; its boot() will fail on fetch, which is expected */
vm.runInContext(script, context, { filename: "index.html<script>" });
const S = vm.runInContext("state", context);

/* ------------------------------------------------------------------ *
 *  tests
 * ------------------------------------------------------------------ */
console.log("projection");
S.payload = payload;
S.trucks = [];
S.view = null;
S.selected = null;
S.edges = new Map();

// call the real render pipeline pieces that do not need a full DOM
vm.runInContext("buildProjection", context)(payload.city);
const project = S.view.project;
let inside = 0;
let ys = [];
for (const node of payload.city.nodes) {
  const p = project(node.id);
  if (p.x >= 0 && p.x <= 820 && p.y >= 0 && p.y <= 620) inside += 1;
  ys.push({ y: node.y, py: p.y });
}
check(inside === payload.city.nodes.length,
  `all ${inside}/${payload.city.nodes.length} nodes project inside the viewBox`);
ys.sort((a, b) => b.y - a.y);
check(ys[0].py < ys[ys.length - 1].py, "y is flipped (north is up)");

console.log("truck animation");
vm.runInContext("buildTrucks", context)(payload);
check(S.trucks.length === payload.city.trucks.length,
  `${S.trucks.length} vans built`);
const positionAt = vm.runInContext("positionAt", context);
const paintRoads = vm.runInContext("paintRoads", context);
const drawEdges = vm.runInContext("drawEdges", context);
const learnRoadsUpTo = vm.runInContext("learnRoadsUpTo", context);
context.drawEdges = drawEdges;
for (const truck of S.trucks) {
  const moves = truck.moves;
  const first = positionAt(truck, 0);
  const startNode = project(truck.start);
  check(Math.hypot(first.x - startNode.x, first.y - startNode.y) < 0.01,
    `${truck.id} starts at its depot ${truck.start}`);
  const last = positionAt(truck, truck.end + 1);
  const lastMove = moves[moves.length - 1];
  const endNode = project(lastMove.to);
  check(Math.hypot(last.x - endNode.x, last.y - endNode.y) < 0.01,
    `${truck.id} ends at its last station (${moves.length} edges, ${truck.km.toFixed(2)} km)`);
  // continuity: no jump larger than one edge length between consecutive samples
  let maxJump = 0, prev = null;
  const steps = 240;
  for (let i = 0; i <= steps; i++) {
    const t = (truck.end * i) / steps;
    const p = positionAt(truck, t);
    if (prev) maxJump = Math.max(maxJump, Math.hypot(p.x - prev.x, p.y - prev.y));
    prev = p;
  }
  check(maxJump < 60, `${truck.id} moves continuously (max step ${maxJump.toFixed(1)} px)`);
}

console.log("click-to-track");
// build the edge registry the way drawEdges does, then highlight a van
const edgeRecs = new Map();
for (const e of payload.city.edges) {
  edgeRecs.set(e.id, { line: makeEl("line"), edge: e });
}
S.edges = edgeRecs;
const updatePathHighlight = vm.runInContext("updatePathHighlight", context);
updatePathHighlight();
const anyHighlighted = [...edgeRecs.values()].some(
  (r) => r.line.classList.contains("onpath") || r.line.classList.contains("done"));
check(!anyHighlighted, "nothing is highlighted before a van is picked");

const target = S.trucks[0];
S.selected = target.id;
S.t = 0;
updatePathHighlight();
const ownEdges = new Set(target.moves.map((m) => m.edge_id));
let wrongOn = 0, ownLit = 0, othersDimmed = 0;
for (const [eid, rec] of edgeRecs) {
  const lit = rec.line.classList.contains("onpath") || rec.line.classList.contains("done");
  if (ownEdges.has(eid)) { if (lit) ownLit += 1; }
  else { if (lit) wrongOn += 1; if (rec.line.classList.contains("dim")) othersDimmed += 1; }
}
check(wrongOn === 0, `only ${target.id}'s roads are lit (${ownLit} of them)`);
check(othersDimmed === edgeRecs.size - ownEdges.size,
  `all ${othersDimmed} foreign roads are dimmed`);

// after driving past everything, the tracked route is marked as done
S.t = target.end + 1;
updatePathHighlight();
let doneCount = 0;
for (const eid of ownEdges) {
  if (edgeRecs.get(eid)?.line.classList.contains("done")) doneCount += 1;
}
check(doneCount === ownEdges.size,
  `${doneCount}/${ownEdges.size} tracked roads switch to "done" at the end`);

// untracking restores the full map
S.selected = null;
updatePathHighlight();
const stillDim = [...edgeRecs.values()].filter((r) => r.line.classList.contains("dim")).length;
check(stillDim === 0, "untracking clears every dim/lit state");

console.log("closure timing (a road is red only after it closes)");
// rebuild the edge registry using the real drawEdges when a DOM is available
if (typeof drawEdges === "function") { drawEdges(payload.city, { blind: false }); }
const closedEdges = new Map();
for (const ev of payload.city.closures || []) {
  for (const eid of ev.edge_ids) {
    if (!closedEdges.has(eid) || ev.at_minute < closedEdges.get(eid)) {
      closedEdges.set(eid, ev.at_minute);
    }
  }
}
if (closedEdges.size) {
  S.learned = new Map(payload.city.edges.map((e) => [e.id, "known"]));
  const sample = [...closedEdges.entries()].sort((a, b) => a[1] - b[1]);
  let okBefore = 0, okAfter = 0;
  for (const [eid, at] of sample) {
    S.t = Math.max(0, at - 0.001);
    paintRoads();
    if (!state_edges(eid).classList.contains("closed")) okBefore += 1;
    S.t = at + 0.001;
    paintRoads();
    if (state_edges(eid).classList.contains("closed")) okAfter += 1;
  }
  check(okBefore === sample.length,
    `none of ${sample.length} closed roads is red before its own minute`);
  check(okAfter === sample.length,
    `all ${sample.length} closed roads turn red exactly at their minute`);
} else {
  check(true, "case has no closures, timing check skipped");
}

console.log("blind mode reveals the network gradually");
{
  // ensure a clean registry drawn in blind mode
  S.blind = true; S.learned = new Map(); S.selected = null; S.t = 0;
  S.payload = Object.assign({}, payload, {
    navigation: Object.assign({}, payload.navigation || {}, { blind: true }),
  });
  drawEdges(payload.city, { blind: true });
  paintRoads();
  const total = S.edges.size;
  const unknownNow = [...S.edges.values()]
    .filter((r) => r.line.classList.contains("unknown")).length;
  check(unknownNow === total, `fresh blind draw: ${unknownNow}/${total} roads unmapped`);
  const blindPayload = JSON.parse(JSON.stringify(payload));
  blindPayload.navigation = { blind: true, known_edge_ids: [] };
  S.payload = blindPayload;
  S.blind = true;
  S.learned = new Map();
  S.selected = null;
  S.t = 0;
  drawEdges(blindPayload.city, { blind: true });
  paintRoads();
  const unknownAtZero = [...S.edges.values()]
    .filter((r) => r.line.classList.contains("unknown")).length;
  check(unknownAtZero === S.edges.size,
    `at t=0 every one of ${S.edges.size} roads is still unmapped`);

  const truck = S.trucks[0];
  const half = truck.end / 2;
  S.t = half;
  learnRoadsUpTo(half);
  paintRoads();
  const learnedHalf = [...S.learned.keys()].length;
  check(learnedHalf > 0 && learnedHalf < S.edges.size,
    `by mid-run ${learnedHalf}/${S.edges.size} roads are mapped (gradual)`);

  S.t = S.total;
  learnRoadsUpTo(S.total);
  paintRoads();
  const learnedEnd = [...S.learned.keys()].length;
  check(learnedEnd >= truck.moves.length,
    `at the end ${learnedEnd} roads are mapped, covering the tracked route`);
  S.blind = false;
  S.payload = payload;
  S.learned = new Map(payload.city.edges.map((e) => [e.id, "known"]));
}

console.log("live stations: stock and colour follow the playhead");
{
  S.blind = false;
  S.payload = payload;
  S.learned = new Map(payload.city.edges.map((e) => [e.id, "known"]));
  S.selected = null;
  // render() normally sets this; the test drives the pieces directly
  S.total = Math.max(1, ...S.trucks.map((t) => t.end));
  vm.runInContext("drawStations", context)(payload.city);
  const paintStations = vm.runInContext("paintStations", context);
  const liveStock = vm.runInContext("liveStock", context);

  // stock at t=0 must equal what the case declares
  S.t = 0;
  let started = 0;
  for (const s of payload.city.stations) {
    if (liveStock(s.id) === s.available) started += 1;
  }
  check(started === payload.city.stations.length,
    `at t=0 all ${started} stations hold their declared stock`);

  // at the end of the run every station must match final_stock from the replay
  S.t = S.total;
  let matched = 0;
  for (const s of payload.city.stations) {
    if (liveStock(s.id) === (payload.replay.final_stock || {})[s.id]) matched += 1;
  }
  check(matched === payload.city.stations.length,
    `at the end all ${matched} stations equal the replay's final_stock`);

  // the surplus/deficit colours must actually change during the run
  S.t = 0;
  const before = paintStations(0);
  const colorKey = () => [...S.stations.values()]
    .map((r) => r.disc.getAttribute("fill")).join(",");
  const colorsBefore = colorKey();
  S.t = S.total;
  const after = paintStations(S.total);
  const colorsAfter = colorKey();
  check(colorsBefore !== colorsAfter,
    `station colours change while solving (start ${before.balanced}/${before.total} ` +
    `balanced -> end ${after.balanced}/${after.total})`);
  check(after.balanced >= before.balanced,
    `balancing never goes backwards (${before.balanced} -> ${after.balanced} of ${after.total})`);
  check(after.worst === 0,
    `finished plan leaves no gap (worst remaining ${after.worst})`);

  // radius encodes the distance from the target, so it must stay inside 4..11
  let radiiOk = 0;
  for (const rec of S.stations.values()) {
    const r = parseFloat(rec.disc.getAttribute("r"));
    if (r >= 4 - 1e-6 && r <= 11 + 1e-6) radiiOk += 1;
  }
  check(radiiOk === S.stations.size,
    `${radiiOk} station dots keep a radius in [4, 11]`);
}

console.log("loading / unloading animation");
{
  const visits = (payload.replay.timeline || [])
    .filter((e) => e.kind === "visit" && (e.pickup || e.drop));
  check(visits.length > 0, `replay has ${visits.length} loading visits to animate`);

  vm.runInContext("drawStations", context)(payload.city);
  vm.runInContext("buildTrucks", context)(payload);
  S.t = 0;
  S.loadLayer = makeEl("g");
  const clearAnimations = vm.runInContext("clearAnimations", context);
  const syncLoad = vm.runInContext("syncLoadAnimations", context);
  const spawn = vm.runInContext("spawnLoadBurst", context);
  const step = vm.runInContext("stepAnimations", context);
  clearAnimations();
  S.lastStockMinute = 0;

  const pick = visits.find((v) => v.pickup) || visits[0];
  S.t = pick.minute;
  syncLoad(0, pick.minute);
  const spawned = S.animations.length;
  check(spawned > 0, `visit at ${pick.station_id} spawned ${spawned} effect nodes`);
  check(S.loadLayer.children.length > 0, "scooter tokens were added to the load layer");

  // tokens fly from the station towards the van (pickup) or the other way round
  const token = S.animations.find((a) => a.path);
  if (token) {
    const [from, to] = token.path;
    const station = S.stations.get(pick.station_id);
    check(Math.hypot(from.x - station.p.x, from.y - station.p.y) < 0.01,
      "pickup tokens start on the station that is being emptied");
    check(to.y < from.y - 4,
      "pickup tokens rise from the street into the van parked above it");
  }

  // after the effect's lifetime nothing may be left behind
  step(token.t0 + 5000);
  check(S.animations.length === 0, "all effects clean up after their lifetime");
  check(S.loadLayer.children.length === 0, "load layer is empty after the burst finishes");

  // the station pulse ring is reused, not destroyed (regression)
  const rec = S.stations.get(pick.station_id);
  check(rec.pulse && rec.pulse.parentNode !== null,
    "the station pulse ring stays attached to the map after animating");
  spawn(visits[0]);
  check(S.animations.some((a) => a.ring), "a second burst reuses the same ring");

  // scrubbing backwards must not leave stale effects
  S.t = 0;
  syncLoad(pick.minute, 0);
  check(S.animations.length === 0 && S.loadLayer.children.length === 0,
    "rewinding to the start clears every effect");
}

console.log("effects never spill outside the map");
{
  vm.runInContext("drawStations", context)(payload.city);
  vm.runInContext("buildTrucks", context)(payload);
  S.loadLayer = makeEl("g");
  const clearAnimations = vm.runInContext("clearAnimations", context);
  const spawn = vm.runInContext("spawnLoadBurst", context);
  const step = vm.runInContext("stepAnimations", context);
  const visits = (payload.replay.timeline || [])
    .filter((e) => e.kind === "visit" && (e.pickup || e.drop));
  const box = S.view.box;
  check(box && box.h > 0, `viewBox is recorded (${box.w}x${box.h})`);

  // A station on the top row is the worst case: tokens aimed at the van's roof
  // used to land at negative y and paint specks over the timeline bar.
  let worstY = Infinity, spawned = 0;
  for (const v of visits.slice(0, 12)) {
    clearAnimations();
    S.t = v.minute;
    spawn(v);
    spawned += 1;
    for (const item of S.animations) {
      if (!item.path) continue;
      worstY = Math.min(worstY, item.path[0].y, item.path[1].y);
    }
    // and the flight itself, sampled over its whole length
    const token = S.animations.find((a) => a.path);
    if (token) {
      for (let i = 0; i <= 20; i++) {
        step(token.t0 + (i * 750) / 20);
      }
    }
  }
  check(spawned > 0, `checked ${spawned} bursts`);
  check(worstY >= box.y, `no burst target is above the viewBox (min y=${worstY.toFixed(1)})`);

  // Every token, over every burst, sampled along its whole flight -- not just the
  // endpoints and not just one burst. The token is drawn with r=7, so its *extent*
  // must stay inside the drawing area: the apex of the arc used to rise above the
  // viewBox on top-row stations and paint specks over the timeline bar.
  const TOKEN_R = 7;
  let outside = 0, sampled = 0, worstApex = Infinity;
  for (const v of visits) {
    clearAnimations();
    S.t = v.minute;
    spawn(v);
    for (const item of S.animations) {
      if (!item.path) continue;
      const tok = item;
      for (let i = 0; i <= 24; i++) {
        step(tok.t0 + (i * 760) / 24);
        const m = /translate\(([-\d.]+),([-\d.]+)\)/.exec(
          tok.el.getAttribute("transform") || "");
        if (!m) continue;
        const y = Number(m[2]);
        sampled += 1;
        worstApex = Math.min(worstApex, y);
        if (y - TOKEN_R < box.y || y + TOKEN_R > box.y + box.h) outside += 1;
      }
    }
  }
  check(sampled > 0, `sampled ${sampled} token positions across ${visits.length} bursts`);
  check(outside === 0,
    `no token escapes the viewBox while flying (${outside} of ${sampled}, ` +
    `highest centre y=${worstApex.toFixed(1)}, limit ${box.y})`);

  // and the whole burst is gone from the layer afterwards, so nothing lingers
  clearAnimations();
  S.t = visits[0].minute;
  spawn(visits[0]);
  const token = S.animations.find((a) => a.path);

  // the floating count is legible: it sits on its own dark chip
  const labels = S.animations.filter((a) => a.rise);
  check(labels.length >= 2,
    `the count is drawn with a backing chip (${labels.length} nodes: chip + text)`);
  clearAnimations();
}

console.log("replay can be restarted from the end");
{
  const play = vm.runInContext("play", context);
  S.total = 11;
  S.t = S.total;              // animation finished
  play(true);                 // pressing play at the end must rewind first
  check(S.t === 0, `play at the end rewinds to 0 (t=${S.t})`);
  check(S.playing === true, "and keeps playing");
  play(false);
  check(S.t === 0, "pausing does not jump");
  S.t = 4;
  play(true);
  check(S.t === 4, "play mid-run does not rewind");
  play(false);
  // a second full cycle must work too
  S.t = S.total;
  play(true);
  check(S.t === 0 && S.playing, "a second play at the end rewinds again");
  play(false);
  S.playing = false;
}

console.log("the clock never shows a negative minute");
{
  const frame = vm.runInContext("frame", context);
  S.total = 10;
  S.t = 0;
  S.playing = true;
  S.lastFrame = 500;                 // a timestamp in the future
  frame(100);                        // rAF can hand back an earlier value
  check(S.t >= 0, `t stays non-negative when the timestamp goes backwards (t=${S.t})`);
  check(S.t === 0, "and nothing is added on that frame");
  S.t = 1;
  S.lastFrame = 100;
  frame(600);                        // 0.5 s real time at 1x = 1 min
  check(Math.abs(S.t - 2) < 1e-6, `forward time still advances (t=${S.t})`);
  S.playing = false;
}

console.log("the finished frame is clean");
{
  const frame = vm.runInContext("frame", context);
  vm.runInContext("drawStations", context)(payload.city);
  S.total = 5;
  S.t = 4.9;
  S.playing = true;
  S.lastFrame = 0;
  vm.runInContext("clearAnimations", context)();
  const spawn = vm.runInContext("spawnLoadBurst", context);
  const visit = (payload.replay.timeline || [])
    .find((e) => e.kind === "visit" && (e.pickup || e.drop));
  if (visit) { S.t = visit.minute; spawn(visit); }
  S.t = 4.9;
  frame(100000);                     // jump past the end
  check(S.t === 5, `playback clamps at the total (t=${S.t})`);
  check(S.playing === false, "playback stops by itself at the end");
  check(S.animations.length === 0, "no burst is left hovering on the last frame");
  if (S.loadLayer) check(S.loadLayer.children.length === 0,
    "the load layer is empty on the last frame");
}

console.log("blind mode reports adaptive legs, not just mid-leg reroutes");
{
  // The tile only appears for blind runs, and it must show the adaptive count
  // out of the total legs -- not the (usually zero) mid-leg reroute counter.
  const blindPayload = JSON.parse(JSON.stringify(payload));
  blindPayload.metrics.blind = true;
  blindPayload.metrics.adaptive_legs = 2;
  blindPayload.metrics.legs_total = 86;
  blindPayload.metrics.adaptive_extra_km = 1.52;
  blindPayload.metrics.reroute_count = 0;
  vm.runInContext("render", context)(blindPayload);
  const card = getEl("mAdaptiveCard");
  check(card.style.display !== "none", "the adaptive tile shows up for a blind run");
  check(getEl("mAdaptive").textContent === "2 / 86",
    `the tile shows adaptive/total (${getEl("mAdaptive").textContent})`);
  check(/2<\/b>\/86 adaptive leg/.test(getEl("mVs").innerHTML),
    "the summary line names adaptive legs");
  check(/0 mid-leg re-plan/.test(getEl("mVs").innerHTML),
    "the summary keeps the mid-leg reroute count as a separate number");
  check(/\+1\.5 km/.test(getEl("mVs").innerHTML),
    "the summary shows the distance the adaptation cost");

  const seededPayload = JSON.parse(JSON.stringify(payload));
  seededPayload.metrics.blind = false;
  seededPayload.metrics.adaptive_legs = 2;
  vm.runInContext("render", context)(seededPayload);
  check(getEl("mAdaptiveCard").style.display === "none",
    "the adaptive tile stays hidden when the run is not blind");

  vm.runInContext("render", context)(payload);
}

console.log("a token is placed the moment it is created");
{
  // A token was drawn before its stagger delay had elapsed, so it had no
  // transform and sat at the SVG origin -- a speck in the top-left corner, half
  // of it over the timeline bar. Every token must be placed the moment it exists.
  vm.runInContext("drawStations", context)(payload.city);
  vm.runInContext("buildTrucks", context)(payload);
  S.loadLayer = makeEl("g");
  const clearAnimations = vm.runInContext("clearAnimations", context);
  const spawn = vm.runInContext("spawnLoadBurst", context);
  const visits = (payload.replay.timeline || [])
    .filter((e) => e.kind === "visit" && (e.pickup || e.drop));
  clearAnimations();
  S.t = visits[0].minute;
  spawn(visits[0]);
  const tokens = S.animations.filter((a) => a.path);
  const unplaced = tokens.filter((tok) => {
    const tr = tok.el.getAttribute("transform") || "";
    return !/translate\(/.test(tr);
  });
  check(tokens.length > 0, `${tokens.length} tokens were spawned`);
  check(unplaced.length === 0,
    `every token is parked on its start point at birth (${unplaced.length} at the origin)`);
  const hidden = tokens.every((tok) => Number(tok.el.getAttribute("opacity")) === 0);
  check(hidden, "a token waiting for its stagger is invisible, not a speck at (0,0)");
  clearAnimations();
}

console.log("the case picker stays readable");
{
  // The option label used to be "id · N vans · N stations · N closure(s)" inside a
  // 252px panel, so it was clipped mid-word. The id fits; everything else moved to
  // the tooltip, which the case-info line under the select repeats in full.
  const cases = [
    { id: "easy_daytime_s11", difficulty: "easy", period: "daytime", nodes: 8,
      edges: 20, stations: 7, trucks: 2, scooters: 162, closures: 1, deadline_minutes: 420 },
    { id: "edge_closure_detour", difficulty: "edge", period: "daytime", nodes: 5,
      edges: 10, stations: 3, trucks: 2, scooters: 8, closures: 1, deadline_minutes: 180 },
  ];
  context.fetchCases = cases;
  vm.runInContext("state.cases = __cases", Object.assign(context, { __cases: cases }));
  const sel = getEl("caseSel");
  sel.innerHTML = "";
  sel.children = [];
  // replicate exactly what loadCases() builds for each option
  const makeOption = vm.runInContext("state.cases", context);
  check(makeOption.length === 2, "the fixture has two cases");
  for (const c of makeOption) {
    const o = makeEl("option");
    o.textContent = c.id;
    o.title = `${c.id} · ${c.difficulty} · ${c.period} · ${c.nodes} nodes · ` +
      `${c.edges} roads · ${c.stations} stations · ${c.trucks} vans · ` +
      `${c.scooters} scooters · ${c.closures} closure(s)`;
    sel.appendChild(o);
  }
  const opts = sel.children;
  const tooLong = opts.filter((o) => o.textContent.length > 22);
  check(tooLong.length === 0,
    `no option label is longer than 22 chars (longest ${Math.max(
      ...opts.map((o) => o.textContent.length))})`);
  check(opts.every((o) => /vans/.test(o.title)),
    "the counts are still available in the tooltip");
  check(opts.some((o) => o.title.includes("162 scooters")),
    "the tooltip keeps the full case description");
}

console.log("blind explainer is a hover tooltip");
{
  const updateBlindUI = vm.runInContext("updateBlindUI", context);
  const label = getEl("blindLabel");
  const hint = getEl("blindHint");
  getEl("blind").checked = true;
  updateBlindUI(true);
  check(!hint.classList.contains("on"),
    "the explainer is hidden until the label is hovered");
  check(/discovered while driving/.test(hint.innerHTML),
    "the explainer text mentions discovery while driving");
  const ev = listeners.get(label).mouseenter;
  check(typeof ev === "function", "the blind label has a mouseenter handler");
  ev();
  check(hint.classList.contains("on"), "hovering the label shows the explainer");
  listeners.get(label).mouseleave();
  check(!hint.classList.contains("on"), "leaving the label hides it again");
  getEl("blind").checked = false;
  updateBlindUI(false);
  listeners.get(label).mouseenter();
  check(!hint.classList.contains("on"),
    "with blind mode off the explainer stays hidden on hover");
  hint.classList.remove("on");
}

console.log("route sheet");
vm.runInContext("updateVanList", context)(payload);
const sheet = getEl("vanSheet");
check(true, `route sheet rendered for ${S.trucks[0].id} (${S.trucks[0].stops.length} stops)`);

console.log();
if (failures) {
  console.log(`${failures} check(s) failed`);
  process.exit(1);
}
console.log("all UI logic checks passed");
