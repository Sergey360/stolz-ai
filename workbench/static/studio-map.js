// An ordered list and a dependency map project the same plan. No private UI state enters a template.
import { l, number } from "./locale.js";
import { $, actions, button, esc, ib, icon } from "./widgets.js";

let observer;
$("#modal").addEventListener("close", () => { if (!$("#modal").open) observer?.disconnect(); });

const tr = (k) => l("st" + k);
const counter = (n) => String(n).padStart(2, "0");
const H = 94, W = 220, DX = W + 36, DY = H + 54;
const mark = (s) => '<span class="stMapBadge">' + esc(s) + "</span>";
const svg = (tag, attrs) => {
  const item = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [k,v] of Object.entries(attrs)) item.setAttribute(k, v);
  return item;
};
export const newMap = (active = false) => ({ active, zoom: 1, linking: "", x: 0, y: 0 });
export function viewSwitch(view, extra = "") {
  return `<div class="stViews row"><div class="stSegment row" role="group" aria-label="${esc(tr("View"))}">
    ${["List","Diagram"].map((k,i) => button("stView", tr(k), i ? "branch" : "timeline", "",
      `id="stView${i}" data-map="${i}" aria-pressed="${Boolean(i) === view.active}"`)).join("")}
    </div><span class="sp"></span>${extra || `<span class="stSequence">${esc(tr("OneAtTime"))}</span>`}</div>`;
}

function layout(plan, includeDisabled) {
  const steps = includeDisabled ? plan.steps : plan.steps.filter((s) => s.enabled);
  const points = [], at = new Map(), rows = [];
  let depth = 0;
  function add(row, order) {
    const deps = row.needs || [];
    const need = order ? 1 + Math.max(0, ...deps.map((n) => at.get(n)?.rank ?? 0)) : 0;
    depth = Math.max(need, depth);
    if (rows[depth]?.length >= 3 || order && rows[depth]?.some((v) => !v.order)) depth++;
    const pos = { row, rank: depth, order, deps };
    (rows[depth] ||= []).push(pos);
    at.set(row.id, pos);
    points.push(pos);
  }
  plan.inputs.forEach((s) => add(s, 0));
  steps.forEach((s, i) => add(s, i+1));
  const levels = rows.filter(Boolean);
  const columns = Math.max(1, ...levels.map((r) => r.length));
  const width = DX * columns + 48;
  for (const [index, group] of levels.entries()) {
    for (const [i, p] of group.entries()) {
      p.x = width/2 + DX * (i - (group.length-1)/2);
      p.y = 25 + index * DY;
    }
  }
  return { points, at, width, height: Math.max(1, levels.length) * DY - 4 };
}

function route(a, b, slot, width) {
  const x = a.x, y = a.y+H, to = b.x, end = b.y;
  if (end - y > 0 && end - y <= DY-H) {
    const middle = y+36;
    return `M ${x} ${y} C ${x} ${middle} ${to} ${end-36} ${to} ${end}`;
  }
  // Longer links pass around the cards, including back edges in unfinished drafts.
  const dir = Math.sign(end-y);
  if (x + to > width) {
    const right = width-slot;
    return `M ${x} ${y} q 0 20 20 20 H ${right-12} q 12 0 12 ${dir*12}
          V ${end-20-dir*12} q 0 ${dir*12} -12 ${dir*12} H ${to+20} q -20 0 -20 20`;
  }
  const side = slot;
  return `M ${x} ${y} q 0 20 -20 20 H ${side+12} q -12 0 -12 ${dir*12}
          V ${end-20-dir*12} q 0 ${dir*12} 12 ${dir*12} H ${to-20} q 20 0 20 20`;
}

export function diagram({ view, plan, focus, describe, footer, run = false, symbol }) {
  const { points } = layout(plan, !run);
  const linkable = !run && plan.steps.some((s) => s.id === focus);
  const target = linkable && view.linking === focus ? plan.steps.find((s) => s.id === focus) : null;
  const html = points.map(({row,order,deps}) => {
    const { bad, subtitle, received, badge, active } = describe(row,order);
    const picked = focus === row.id, available = target && target.id !== row.id &&
      (target.needs.includes(row.id) || row.enabled !== false && (!order || order <= plan.steps.indexOf(target)));
    const from = order ? counter(order) : tr("Origin");
    const what = [from, row.name, tr("Type_"+row.type), subtitle].filter(Boolean).join(" · ");
    return `<button type="button" class="stCard${bad ? " stMapError" : ""}${!order ? " stMapInput" : ""}"
      data-act="stMapPick" data-id="${esc(row.id)}" id="stNode-${esc(row.id)}" aria-current="${picked ? "step" : "false"}"
      title="${esc(what)}" aria-label="${esc(what)}" data-on="${row.enabled!==false}"
      data-source="${Boolean(deps.length)}" data-target="${points.some((p) => p.deps.includes(row.id))}"
      ${target ? (available ? `aria-pressed="${target.needs.includes(row.id)}"` : "disabled") : ""}>
      <span class="stMapMeta row">${symbol(row.mode || "input")}<span class="stMapId">${esc(from)}</span>
        <span class="cut">${esc(tr("Type_"+row.type))}</span><span class="sp"></span>
        ${badge ? mark(badge) : ""}${bad ? icon("alert") : target && available ? icon(target.needs.includes(row.id)?"check":"plus") :
          active ? icon("spinner","spin") : received ? icon("done") : row.next === "ask" ? icon("pause") : ""}</span>
      <strong class="cut">${esc(row.name)}</strong><small class="cut">${esc(bad || subtitle)}</small></button>`;
  }).join("");
  return `<section class="stBoard stGraph" aria-label="${esc(tr("Diagram"))}">
    ${viewSwitch(view,linkable ? button("stMapLink", tr(target?"LinkDone":"LinkPick"), target?"check":"pin",
      target ? "mainButton" : "subButton",`aria-pressed="${!!target}"`) : "")}
    ${target ? `<div class="stLinkHint" role="status">${esc(tr("LinkHelp"))} <b>${esc(target.name)}</b></div>` : ""}
    <div class="stMapScroller" tabindex="0" role="group" aria-label="${esc(tr("MapHelp"))}">
    <div class="stMapFrame"><div class="stMapSpace">
      <svg class="stMapEdges" aria-hidden="true"></svg>${html}</div></div></div>
    <div class="stMapFooter row wrap">${footer}<span class="sp"></span>
      <div class="stZoom row">${button("stScale","−","","icon mini",'data-z="-1" aria-label="'+esc(tr("Less"))+'"')}
      <output>100%</output>${ib("stScale",tr("More"),"plus",'data-z="1"')}
      ${ib("stScale",tr("Fit"),"focus",'data-z="0"')}</div></div></section>`;
}

export function bindMap({ view, plan, focus, draw, pick, link }) {
  observer?.disconnect();
  actions.stView = (el) => {
    view.active = el.dataset.map === "1";
    view.linking = "";
    draw();
    $("#" + el.id)?.focus({ preventScroll:true });
    $(".stBoard [aria-current=step]")?.scrollIntoView({block:"nearest", inline:"center"});
  };
  if (!view.active) return;
  const { points, at, width, height } = layout(plan, !!link);
  const el = $(".stMapScroller"), frame = $(".stMapFrame"), space = $(".stMapSpace");
  const level = $(".stZoom output");
  const edges = $(".stMapEdges");
  const cards = [...space.querySelectorAll(".stCard")];
  const hot = [];
  edges.setAttribute("viewBox", `0 0 ${width} ${height}`);
  for (const [i,p] of points.entries()) {
    const card = cards[i];
    card.style.left = (p.x-W/2)+"px";
    card.style.top = p.y+"px";
    card.style.width = W+"px";
    card.style.height = H+"px";
    for (const [index,n] of p.deps.entries()) {
      const other = at.get(n);
      if (!other) continue;
      const bad = other.row.enabled === false || other.order && other.order >= p.order;
      const lit = p.row.id === focus || n === focus;
      const path = svg("path",{ d:route(other,p,12+(index%4)*4,width),
        class:bad ? "stEdgeBad" : lit ? "stEdgeLit" : "" });
      if (lit || bad) hot.push(path);
      else edges.append(path);
    }
  }
  edges.append(...hot);
  function scale(zoom) {
    view.zoom = Math.max(.025, Math.min(1.45, zoom));
    // Scale the container itself. The layout box follows so zooming out never hides a branch.
    frame.style.width = Math.ceil(width*view.zoom) + "px";
    frame.style.height = Math.ceil(height*view.zoom) + "px";
    space.style.width = width + "px";
    space.style.height = height + "px";
    space.style.transform = "scale("+view.zoom+")";
    level.value = number(Math.round(view.zoom*100))+"%";
    $(".stZoom [data-z='-1']").disabled = view.zoom <= .15;
    $(".stZoom [data-z='1']").disabled = view.zoom >= 1.45;
  }
  function size() {
    if (!el.isConnected) return;
    if (view.fit) scale(Math.min(1,(el.clientWidth-4)/width,(el.clientHeight-4)/height));
    else if (!view.manual) scale(Math.min(1,Math.max(.78,(el.clientWidth-4)/width)));
    else scale(view.zoom);
  }
  size();
  observer = new ResizeObserver(size);
  observer.observe(el);
  el.scrollLeft = view.x;
  el.scrollTop = view.y;
  if (!view.fit && !view.manual && !view.x && !view.y && el.scrollWidth > el.clientWidth) {
    const point = at.get(focus);
    if (point) el.scrollLeft = point.x*view.zoom-el.clientWidth/2;
  }
  el.onscroll = () => {
    if (el.isConnected) { view.x = el.scrollLeft; view.y = el.scrollTop; }
  };
  function resize(amount) {
    const curr = view.zoom;
    const pos = { x:(el.scrollLeft + el.clientWidth/2)/curr, y:(el.scrollTop + el.clientHeight/2)/curr };
    view.manual = !!amount;
    view.fit = !amount;
    if (amount) scale(Math.max(.15,curr+.15*amount));
    else size();
    el.scrollLeft = amount ? pos.x*view.zoom-el.clientWidth/2 : 0;
    el.scrollTop = amount ? pos.y*view.zoom-el.clientHeight/2 : 0;
  }
  actions.stScale = (node) => resize(Number(node.dataset.z));
  actions.stMapLink = () => {
    view.linking = view.linking === focus ? "" : focus;
    draw();
    ($(".stCard[aria-pressed]") || $(".stCard[aria-current=step]"))?.focus();
  };
  actions.stMapPick = (node) => {
    const id = node.dataset.id;
    if (view.linking && link && view.linking === focus) {
      link(id);
      document.getElementById("stNode-"+id)?.focus({preventScroll:true});
    } else {
      view.linking = "";
      pick(id);
    }
  };
  el.onkeydown = (e) => {
    if (e.altKey || e.ctrlKey || e.metaKey || e.shiftKey) return;
    if (["+", "=", "-", "0"].includes(e.key)) {
      e.preventDefault();
      resize(e.key === "0" ? 0 : e.key === "-" ? -1 : 1);
      return;
    }
    const items = cards.filter((c) => !c.disabled);
    const i = items.indexOf(e.target);
    if (i < 0) return;
    const to = { ArrowRight:i+1, ArrowLeft:i-1, ArrowDown:i+1, ArrowUp:i-1, Home:0, End:items.length-1 };
    if (Object.hasOwn(to,e.key)) {
      e.preventDefault();
      const next = items[to[e.key]];
      next?.focus({preventScroll:true});
      next?.scrollIntoView({block:"nearest", inline:"nearest"});
    }
  };
}
