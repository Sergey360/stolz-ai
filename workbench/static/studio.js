// Pipeline studio. The library stores instructions and local assignments independently.
import { l, date, number, language } from "./locale.js";
import {
  $, $$, actions, api, area, box, button, close, datum, dialog, esc, feedback, field,
  hint, ib, icon, input, requestFor, select, state, uid, warn,
} from "./widgets.js";
import { selectionKit } from "./teams.js";
import * as op from "./studio-actions.js";
import * as sharing from "./studio-sharing.js";
import { watchRun } from "./studio-run.js";
import { bindMap, diagram, newMap, viewSwitch } from "./studio-map.js";
import {
  binary, bindEntry, checkUploads, clearUploads, entry, formatField, keepUploads, stagedLabel, typeName,
} from "./studio-materials.js";

const tr = (k) => l("st" + k);
const status = (s) => tr(s === "author" ? "activeAuthor" : s);
const typeIcon = { manual: "compose", author: "send", api: "layers", agent: "code", tool: "sliders", input: "file" };
const modes = ["manual", "author", "api", "agent", "tool"];
const symbol = (key) => `<span class="stGlyph st-${key}">${icon(typeIcon[key])}</span>`;
const counter = (n) => String(n).padStart(2, "0");
const label = (v) => `<span class="stLabel">${esc(v)}</span>`;
const title = (v) => "<h3>" + esc(v) + "</h3>";
const main = (act, key, img = "check", attrs = "") => button(act, tr(key), img, "mainButton", attrs);
const btn = (act, key, img = "", attrs = "") => button(act, tr(key), img, "subButton", attrs);
const shr = (row) => ({ id: row.id, revision: row.revision });
const attr = (id) => 'data-id="' + esc(id) + '"';
const dest = (a) => [a?.label, a?.model?.id, a?.model?.effort].filter(Boolean).join(" · ");
const address = (a) => [a?.recipient, a?.protocol].filter(Boolean).join(" · ");
const version = (r) => r ? "v" + number(r.revision) : "";
const live = (element) => $("#modal").open && $("#modal").dataset.kind === "studio" && (!element || element.isConnected);
const body = $("#dialogText");
const root = $("#modal");
let catalog, kit, sheet, page, lastRun, stopWatching, undo, offset = 0, pendingOpen = 0;

export function studioTools(t) {
  if (!["done", "review"].includes(t.state) || t.released || t.exerciseKind) return "";
  return button("studioUse", tr("Use"), "branch", "stAction") + button("studioHistory", tr("History"), "archive");
}
export function studioBar(t) {
  return (t.scenarios || []).map((run) => `<button type="button" class="stReceipt" data-act="studioRun" ${attr(run.id)}>
    ${icon("branch")}<span class="stReceiptText"><b class="cut">${esc(run.name)}</b>
    ${(run.steps || []).map((r) => `<small class="cut">${esc([
      r.name || tr(r.mode),r.model,r.version && "v"+number(r.version),r.instruction,
    ].filter(Boolean).join(" · "))}</small>`).join("")}</span><span class="sp"></span>
    <span class="stState" data-state="${run.state}">${esc(status(run.state))}</span>${icon("go")}</button>`).join("");
}

function display(view, heading, html, footer = "") {
  const prior = page === view;
  const scroll = prior ? [$(".stBoard")?.scrollTop, $(".stProps")?.scrollTop, body.scrollTop] : [];
  const focus = prior && body.contains(document.activeElement) ? document.activeElement?.id : "";
  page = view;
  dialog(heading, html, footer, "studio");
  root.dataset.stView = view;
  if (prior) {
    for (const [i, node] of [$(".stBoard"), $(".stProps"), body].entries())
      if (node && scroll[i]) node.scrollTop = scroll[i];
    if (focus) document.getElementById(focus)?.focus({ preventScroll: true });
  }
}
function ready(consumed) {
  sharing.closeExchange();
  clearUploads(consumed);
  stopWatching?.();
  stopWatching = null;
  lastRun = null;
}
async function catalogForStudio() {
  const [library, registry] = await Promise.all([api("studio-list", { offset }), api("api-profiles")]);
  return { ...library, profiles: registry.profiles, kit: selectionKit(registry.profiles, registry.claude) };
}
async function start(view, el, context = null, selected = "") {
  const epoch = ++pendingOpen;
  ready();
  if (!root.open || !live()) display("loading", tr("Studio"), hint(tr("Loading")));
  const data = view === "shelf" ? await api("studio-list", { offset }) : await catalogForStudio();
  if (!live() || epoch !== pendingOpen) return;
  catalog = data;
  kit = data.kit;
  sheet = undo = null;
  if (view === "history") {
    const plan = await api("studio-history", context.target);
    if (live() && epoch === pendingOpen) edit(plan, { ...context, notice: "HistoryHint" });
  } else if (view === "selection") {
    const [profile] = optionsFor("api");
    const mode = profile ? "api" : context.canReturn ? "author" : "manual";
    const p = blank();
    p.name = tr("AutoStep");
    p.inputs[0].name = tr("Selected");
    p.steps.push(makeStep(mode, [p.inputs[0].id], tr("Step") + " 1"));
    const bindings = profile && { name:tr("Local"), members: { [p.steps[0].id]:cleanMember(kit.create(profile[0],3)) } };
    edit(p, { ...context, bindings, notice: "TaskHint", selected, focus: p.steps[0].id });
  } else if (view === "run") {
    openRun(await api("studio-run", { id: el.dataset.id }), epoch);
  } else shelf(context);
}

function contextOf(task) {
  return { target: requestFor(task), subject: task.rootGoal, canReturn: ["cli", "acp"].includes(task.route) };
}
actions.studio = (el) => { offset = 0; return start("shelf", el); };
actions.studioHistory = (el) => start("history", el, contextOf(state.current));
actions.studioUse = (el) => {
  const sel = window.getSelection(), flow = $("#flow");
  const fragment = !sel?.isCollapsed && flow?.contains(sel.anchorNode) && flow.contains(sel.focusNode)
    ? sel.toString().trim() : "";
  return start("selection", el, contextOf(state.current), fragment || state.current.result || "");
};
actions.studioRun = (el) => start("run", el);

function remember(list, saved) {
  const {id,kind,revision,value} = saved;
  list.library = [{id,kind,revision,name:value.name},...list.library.filter((i) => i.id!==id)];
}
function shelf(context) {
  ready();
  const plans = catalog.library.filter((i) => i.kind === "plan");
  const rows = plans.map((i) => `<div class="stBook row"><button data-act="stOpen" ${attr(i.id)}>
      ${icon("layers")}<strong class="cut">${esc(i.name)}</strong> ${label(version(i))}
      <span class="sp"></span>${icon("go")}</button>${sharing.shareButton(i)}${ib("stDrop", tr("ConfirmDelete"), "trash", attr(i.id))}</div>`).join("");
  const runs = catalog.runs.map((r) => `<button class="stRunRow" data-act="stInspect" ${attr(r.id)}>
      ${icon("timeline")}<span class="cut">${esc(r.name)}</span><span class="sp"></span>
      <span data-state="${r.state}" class="stState">${esc(status(r.state))}</span><time>${esc(date(r.changed))}</time></button>`).join("");
  const sample = ["api", "agent", "manual"].map((mode, i) => `<div class="stMiniStep">
      ${symbol(mode)}<span><b>${esc(tr(["FirstDraft","SecondRead","ChooseFinal"][i]))}</b>
      <small>${esc(tr(mode))}</small></span></div>`).join("");
  const intro = `<div class="stWelcome"><div>
    <h3>${esc(tr("Empty"))}</h3>${hint(tr("Lead"))}<div class="row wrap">
    ${main("stNew","New","plus")}${btn("stSample","Example","play")}${btn("stFileSample","PackExample","archive")}</div></div>
    <div class="stSample" aria-hidden="true">${sample}</div></div>`;
  display("library", tr("Studio"), `<div class="stShelf">
    ${!plans.length ? intro : `<div class="row wrap"><h3>${esc(tr("Mine"))}</h3><span class="sp"></span>
        ${btn("stFileSample","PackExample","archive")}${btn("stSample","Example","play")}${main("stNew","New","plus")}</div><div class="stBookcase">${rows}</div>`}
    ${sharing.entry()}
    ${title(tr("Runs"))}${runs || hint(tr("NoRuns"))}<div class="row wrap">
    ${offset ? btn("stNewer","Newer","back") : ""}${catalog.runs.length === 60 ? btn("stOlder","Older","go") : ""}</div></div>`);
  // A file preview must not request credentials, catalogues or probes, even on an empty profile.
  const configure = async (el, then) => {
    const registry = await api("api-profiles");
    if (!live(el)) return;
    catalog.profiles = registry.profiles;
    kit = selectionKit(registry.profiles, registry.claude);
    then();
  };
  const open = (el, saved) => configure(el, () => edit(saved.value, {
    ...context, planRef: shr(saved), shared: saved.shared,
  }));
  const shelfCatalog = catalog;
  sharing.connect({ plans, display, live, back: () => start("shelf",null,context), open,
    register: (saved) => remember(shelfCatalog,saved) });
  actions.stNew = (el) => configure(el, () => edit(blank(), context || {}));
  actions.stSample = (el) => configure(el, () => edit(example(), context || {}));
  actions.stFileSample = (el) => configure(el, () => edit(packSample(),{...context,map:true}));
  actions.stOpen = async (el) => {
    const ref = shr(plans.find((p) => p.id === el.dataset.id));
    const saved = await api("studio-open", ref);
    if (live(el)) await open(el,saved);
  };
  actions.stInspect = async (el) => {
    const run = await api("studio-run", { id: el.dataset.id });
    if (live(el)) await configure(el, () => openRun(run));
  };
  actions.stDrop = (el) => removeEntry(plans.find((p) => p.id === el.dataset.id), () => shelf(context));
  actions.stNewer = (el) => { offset = Math.max(0, offset - 60); return start("shelf", el, context); };
  actions.stOlder = (el) => { offset += 60; return start("shelf", el, context); };
}
function removeEntry(row, back) {
  display("remove", tr("ConfirmDelete"), '<div class="stSafe">' + title(row.name) + hint(tr("RemoveInfo")) + "</div>",
    btn("stBack","Back") + button("stForget", tr("Remove"), "trash", "danger"));
  actions.stBack = back;
  actions.stForget = async (el) => {
    await api("studio-drop", { ...shr(row), confirmed: true });
    catalog.library = catalog.library.filter((i) => i.id !== row.id);
    if (live(el)) back();
  };
}
function blank() {
  return { name: tr("Default"), format: 1, inputs: [{ id: "brief", name: tr("Source"), type: "text" }], steps: [] };
}
function makeStep(mode, needs, name, instruction = "") {
  return { id: "s" + uid(), mode, name, needs, instruction, skills: [], next: "auto",
    enabled: true, accept: "", type: "text", ...(mode === "tool" && { tool: "join" }) };
}
function example() {
  const plan = blank(), key = plan.inputs[0].id;
  const a = makeStep("api", [key], tr("FirstDraft"), tr("CheckDraft"));
  const b = makeStep("agent", [key,a.id], tr("SecondRead"), tr("CheckCritic"));
  const c = makeStep("manual", [a.id,b.id], tr("ChooseFinal"), tr("PickDraft"));
  return { ...plan, name: tr("Sample"), steps: [a,b,c] };
}
function packSample() {
  const inputs = [{id:"brief", type:"text", name:tr("Manuscript")}, {id:"photo", type:"image", name:tr("Cover")}];
  const a = makeStep("manual",["brief"],tr("EditCopy"),tr("EditCopyHint"));
  const b = { ...makeStep("manual",["photo"],tr("PickPicture"),tr("PickPictureHint")), type:"image" };
  const c = { ...makeStep("tool",[a.id,b.id],tr("ExportPack")), tool:"bundle", type:"file", next:"ask" };
  return { name:tr("PackExample"),format:1,inputs,steps:[a,b,c] };
}
function edit(plan, options = {}) {
  ready();
  undo = null;
  const { focus, planRef, bindingsRef, bindings, target, subject, canReturn, selected, notice } = options;
  sheet = { plan: structuredClone(plan), planRef, bindingsRef, shared:options.shared, map:newMap(!!options.map),
    bindings: structuredClone(bindings || { name: tr("Local"), members: {} }),
    target, subject, canReturn, values: selected ? { [plan.inputs[0].id]: selected } : {}, limit: Math.min(20,catalog.limit),
    focus: focus || plan.steps[0]?.id || "params", tab: "Steps", notice, issues: [],
    changed: !planRef, changedBindings: !!bindings && !bindingsRef && Object.keys(bindings.members).length > 0 };
  draw();
}
const allRows = () => [...sheet.plan.inputs, ...sheet.plan.steps];
const nameOf = (id) => allRows().find((r) => r.id === id)?.name || tr("missing");
const focused = () => sheet.plan.steps.find((r) => r.id === sheet.focus);
const assignable = (r) => r && ["api", "agent"].includes(r.mode);
const memberKey = (r) => sheet.bindings.members[r.id];
const dirty = () => sheet?.changed || sheet?.changedBindings;
const keys = (r) => r.needs.map(nameOf).join(" · ");
const optionsFor = (mode) => kit.items(mode === "agent", "documentation").filter(([id]) =>
  mode === "api" ? id.startsWith("api/") : !id.startsWith("api/") && id !== "manual");
function changed(binding = false, valuesOnly = false) {
  if (!valuesOnly) sheet[binding ? "changedBindings" : "changed"] = true;
  sheet.proof = null;
  sheet.request = null;
  sheet.issues = [];
  sheet.notice = "";
  if ($("#stSaved")) $("#stSaved").textContent = dirty() ? tr("Unsaved") : tr("Saved");
}
function checkpoint() {
  undo = structuredClone(sheet);
  changed();
}
function highlight(id, anchor = "") {
  sheet.map.linking = "";
  sheet.focus = id;
  draw();
  const chosen = $(".stBoard [aria-current=step]");
  chosen?.scrollIntoView({ block: "nearest", behavior: "instant" });
  if (anchor) document.getElementById(anchor)?.focus({ preventScroll: true });
}

function errors(plan) {
  const valid = new Set(plan.inputs.map((x) => x.id)), result = [];
  for (const step of plan.steps) {
    if (!step.enabled) continue;
    for (const need of step.needs) if (!valid.has(need)) {
      const row = plan.steps.find((s) => s.id === need);
      result.push({ step: step.id, input: need, code: !row ? "missing" : row.enabled ? "order" : "disabled" });
    }
    if (step.mode === "tool" && !step.needs.length) result.push({ step: step.id, code: "empty" });
    if (step.type === "image" && !["manual","api"].includes(step.mode) || step.mode === "author" && step.type === "file")
      result.push({step:step.id,code:"outputType"});
    for (const id of step.needs) {
      const row = [...plan.inputs,...plan.steps].find((r) => r.id === id);
      if (row && step.mode !== "manual" && step.tool !== "bundle" &&
          (row.tool === "bundle" || row.type === "image" && (step.mode !== "api" || step.type === "image")))
        result.push({step:step.id,input:id,code:"inputType"});
    }
    valid.add(step.id);
  }
  return result.concat(sheet.issues);
}
const issueText = (r) => ((r.reason && language() === "ru") ? r.reason : tr(r.code)) +
  (r.input && r.code !== "missing" ? " · " + nameOf(r.input) : "");

function routeLabel(row, member) {
  if (!assignable(row)) return tr(row.mode);
  if (!member) return tr("Need");
  const target = optionsFor(row.mode).find(([id]) => id === kit.keyFor(member));
  return member.model?.id || target?.[1] || tr("Need");
}
function node(row, index, reasons) {
  const a = memberKey(row), bad = reasons.find((i) => i.step === row.id);
  const title = row.enabled ? [routeLabel(row, a), typeName(row.type)].join(" · ") : tr("Off");
  const selected = row.id === sheet.focus;
  return `<li class="stNode ${row.enabled ? "" : "stMuted"}" data-mode="${row.mode}">
      <button id="stNode-${row.id}" data-act="stFocus" ${attr(row.id)}
        aria-current="${selected ? "step" : "false"}" aria-label="${esc([index+1, row.name, title].join(" · "))}">
        <span class="stNo">${counter(index + 1)}</span>${symbol(row.mode)}
        <span class="stNodeText"><strong>${esc(row.name)}</strong>
          <small class="${bad ? "stBad" : ""}">${bad ? icon("alert") + esc(issueText(bad)) : esc(title)}</small>
        </span>${row.next === "ask" || row.mode === "author" ? icon("pause","stGate") : ""}
        <span class="stDot"></span></button></li>`;
}
function board() {
  const { plan, focus } = sheet;
  const n = plan.steps.filter((r) => r.enabled).length, warnings = errors(plan);
  if (sheet.map.active) return diagram({
    view:sheet.map, plan, focus:mapFocus(), symbol,
    footer:btn("stAppend","NewStep","plus") + (undo ? ib("stUndo",tr("Undo"),"restore") : ""),
    describe:(row) => {
      const bad = warnings.find((i) => i.step === row.id);
      return { bad:bad && issueText(bad), subtitle:!row.mode ? tr(sheet.values[row.id]?"Attached":"Fill") :
        row.enabled ? routeLabel(row,memberKey(row)) : tr("Off") };
    },
  });
  return `<section class="stBoard" aria-label="${esc(tr("Order"))}">${viewSwitch(sheet.map)}<div class="stBoardContent">
    <div class="stRail"><button class="stSource" data-act="stFocus" data-id="params" id="stNode-params"
        aria-current="${focus === "params" ? "step" : "false"}">
        ${symbol("input")}<strong>${esc(tr("Inputs"))}</strong><span>${number(plan.inputs.length)}</span>
        <span class="sp"></span>${icon("sliders")}</button>
      <ol>${plan.steps.map((s, i) => node(s, i, warnings)).join("")}</ol>
      <button class="stAdd" data-act="stAppend">${icon("plus")}${esc(tr("NewStep"))}</button></div>
    <div class="stCount">${label(tr("Steps") + " · " + number(n))}${undo ? btn("stUndo","Undo","restore") : ""}</div>
    ${sheet.target && sheet.canReturn && plan.steps.length && plan.steps.at(-1)?.mode !== "author"
        ? btn("stReturn","AutoReturn","send") : ""}</div></section>`;
}

function mapFocus() {
  return sheet.focus === "params" ? sheet.inputFocus || sheet.plan.inputs[0]?.id : sheet.focus;
}
function flipLink(row,id) {
  checkpoint();
  row.needs = row.needs.includes(id) ? row.needs.filter((v) => v !== id) : [...row.needs,id];
  draw();
}
function pickCard(id) {
  const i = sheet.plan.inputs.findIndex((r) => r.id === id);
  if (i !== -1) {
    sheet.inputFocus = id;
    selectStep("params");
    $("#stValue-"+i)?.focus();
  } else {
    selectStep(id);
    document.getElementById("stNode-"+id)?.focus({preventScroll:true});
  }
}
function cleanMember(a) {
  if (!a) return null;
  const { connection, model, profile, profileRevision, agentProfile, budget } = a;
  return { connection, model, profile, profileRevision, agentProfile, budget };
}
function picker(row, member) {
  const unavailable = [];
  const choices = optionsFor(row.mode).filter(([id]) => {
    if (!id.startsWith("api/")) return true;
    const profile = catalog.profiles.find((p) => p.id === id.slice(4));
    const problem = op.reason(profile, row.operation);
    if (problem) unavailable.push(profile.name + " · " + problem);
    return !problem;
  });
  const blocked = unavailable.length ? "<details><summary>"+esc(l("spUnavailable"))+"</summary>"+
    unavailable.map(hint).join("") + hint(l("spChoose")) + "</details>" : "";
  if (!choices.length && !member) return warn(row.operation ? l("spValidOnly") :
    tr(row.mode === "api" ? "NoAPI" : "Need")) + blocked + hint(l("spManual"));
  const v = kit.keyFor(member);
  if (v && !choices.find(([id]) => id === v)) choices.push([v, l("teamMissing")]);
  return `<div class="stPick">${field(tr("Connection"),select("stConnection", [["",tr("Choose")],...choices],v))}
    ${blocked}${member ? kit.controls(member, "st", "stCatalog") + capabilities(member, row) +
      field(tr("Budget"), input("stBudget",member.budget,"",'type="number" min="1" max="500"')) : ""}</div>`;
}
function capabilities(member, row) {
  if (member.connection !== "api") return "";
  const p = catalog.profiles.find((r) => r.id === member.profile && r.revision === member.profileRevision);
  if (p && row.operation) {
    const issue = op.reason(p, row.operation);
    const proof = p.verified?.[row.operation];
    return (issue ? warn(issue) : hint(proof ? l("spChecked")+" "+date(proof.expires,true) : l("spDeclared"))) +
      op.balance(p.balance);
  }
  const known = (p?.model === member.model?.id && p?.features || []).map((k) => tr("Cap_"+k));
  return hint([tr("TextFiles"), ...known].join(" · "));
}
function bindPicker(change, row, member, redraw) {
  const conn = $("#stConnection");
  if (!conn) return;
  conn.onchange = () => {
    change(cleanMember(kit.create(conn.value, member?.budget || 3)));
    redraw();
  };
  if (!member) return;
  actions.stCatalog = async (el) => {
    const next = structuredClone(member);
    await kit.load(next);
    if (!live(el)) return;
    if (next.agentProfile) change(next);
    redraw();
  };
  if ($("#stModel")) $("#stModel").onchange = (e) => {
    const value = e.target.value;
    change({ ...member, model: value ? { id:value } : {} });
    redraw();
  };
  if ($("#stEffort")) $("#stEffort").onchange = (e) => {
    const model = { id:member.model.id };
    if (e.target.value) model.effort = e.target.value;
    change({ ...member, model });
    redraw();
  };
  $("#stBudget").oninput = (e) => {
    member.budget = Number(e.target.value);
    change(member);
  };
}
function params(valuesOnly = false) {
  const { plan, values } = sheet;
  return title(tr(valuesOnly ? "Once" : "Inputs")) + hint(tr("InputHint")) +
    plan.inputs.map((r, i) => `<div class="stParameter" data-param="${r.id}">
      ${valuesOnly ? "" : `<div class="row">${field(tr("InputName"),input("stName-"+i,r.name,"",'maxlength="100"'))}
        ${ib("stDeleteInput",tr("Remove"),"trash",attr(r.id))}</div>`}
      ${valuesOnly ? "" : formatField("stFormat-"+i,r)}
      ${entry("stValue-"+i,(binary(r.type) ? typeName(r.type) : tr(valuesOnly ? "Value" : "Paste")) + " · " + r.name,r.type,values[r.id])}
      ${sheet.issues.filter((i) => i.step === r.id).map((i) => warn(issueText(i))).join("")}
    </div>`).join("") + (valuesOnly ? "" : btn("stInput","AddInput","plus"));
}
function stepInfo(row) {
  const { plan } = sheet, list = allRows(), index = plan.steps.indexOf(row), attrs = attr(row.id);
  const missing = row.needs.filter((id) => !list.some((item) => item.id === id));
  const links = [...list.filter((r) => r.id !== row.id), ...missing.map((id) => ({ id, name:tr("missing") }))];
  const why = errors(plan).filter((r) => r.step === row.id);
  const inputs = links.map((source, i) => box("stLink" + i,source.name+(source.type ? " · "+typeName(source.type) : ""),row.needs.includes(source.id),
    'data-link="' + esc(source.id) + '"')).join("");
  const gate = row.mode === "author" || !!row.accept.trim() || row.type === "evidence";
  return `<div class="stTop row">${label(tr("Step") + " " + counter(index+1))}<span class="sp"></span>
    ${ib("stUp", tr("Up"), "arrow", attrs + (index ? " id=stUp" : " disabled"))}
    ${ib("stDown", tr("Down"), "arrow", attrs + (index < plan.steps.length-1 ? " id=stDown" : " disabled"))}
    ${ib("stDuplicate", tr("Duplicate"), "copy", attrs)}${ib("stDelete", tr("Remove"), "trash", attrs)}</div>
    ${field(tr("Name"), input("stStepTitle",row.name,"",'maxlength="100"'))}
    <div class="stMode">${field(tr("Mode"),select("stMode",modes.map((k) => [k,tr(k)]),row.mode))}
      ${box("stEnabled",tr("Enable"),row.enabled)}</div>
    ${hint(tr(row.mode+"Hint"))}
    ${op.choices(row, catalog)}
    ${assignable(row) ? picker(row, memberKey(row)) : ""}
    ${row.mode === "tool" ? field(tr("Tool"), select("stTool", ["join","outline","bundle"].map((k)=>[k,tr(k)]),row.tool)) :
      field(tr("Instruction"), area("stInstruction",row.instruction,tr("Do"),4))}
    ${row.mode !== "tool" ? formatField("stOutputType",row,row.operation ? "disabled" : "") : ""}
    ${row.mode === "api" && row.type === "image" ? hint(tr("GenerateNote")) :
      row.type === "file" && ["agent","api"].includes(row.mode) ? hint(tr("WriteFileNote")) :
      row.type === "evidence" ? hint(tr("ReportNote")) : ""}
    <fieldset class="stLinks"><legend>${esc(tr("Pass"))}</legend>${inputs || hint(tr("NoLinks"))}</fieldset>
    ${why.map((r) => warn(issueText(r))).join("")}
    ${field(tr("Until"), select("stGate", [["auto",tr("Auto")],["ask",tr("Ask")]],
        gate ? "ask" : row.next, gate ? "disabled" : ""))}
    <details class="stAdvanced" ${row.skills.length || row.accept ? "open" : ""}>
      <summary>${esc(tr("Control"))}</summary>
      ${field(tr("Accept"),area("stAccept",row.accept,tr("Criterion"),3))}
      ${row.mode === "author" ? field(tr("Skills"),input("stSkills",row.skills.join(", "))) : ""}</details>
    <div class="row wrap">${btn("stInsert","AddAfter","plus")}</div>`;
}
function profilesPanel() {
  const existing = catalog.library.filter((i) => i.kind === "bindings");
  const rows = sheet.plan.steps.filter((s) => s.enabled && assignable(s));
  return title(tr("Preset")) + hint(tr("ProfileHint")) +
    (existing.length ? `<div class="row stProfileSelect">${field(tr("LoadProfile"),
      select("stPreset",[["",tr("NewProfile")],...existing.map((r) => [r.id, r.name+" · "+version(r)])],
        sheet.bindingsRef?.id || ""))}
        ${ib("stDropProfile",tr("ConfirmDelete"),"trash", sheet.bindingsRef ? "" : "disabled")}</div>` : "") +
    field(tr("ProfileName"),input("stProfileTitle",sheet.bindings.name)) +
    (rows.map((r) => `<button type="button" class="stRole" data-act="stAssign" ${attr(r.id)}>
      ${symbol(r.mode)}<span><b>${esc(r.name)}</b><small>${esc(routeLabel(r, memberKey(r)))}</small></span>
      <span class="sp"></span>${icon("go")}</button>`).join("") || hint(tr("NoModel"))) +
    `<div class="row wrap">${btn("stSaveProfile","SaveProfile","check")}
       ${sheet.bindingsRef ? btn("stCopyProfile","SaveAs","copy") : ""}</div>`;
}

function draw() {
  keepUploads(sheet.values,undo?.values);
  const { plan, tab, target, focus, notice, planRef, subject } = sheet;
  const row = focused(), props = tab === "Assign" ? profilesPanel() : row ? stepInfo(row) : params();
  const top = `<div class="stHeader row">
    ${ib("stHome",tr("Shelf"),"back")}${input("stTitle",plan.name,tr("Title"),'aria-label="'+esc(tr("Title"))+'" maxlength="100"')}
    <span id="stSaved" role="status">${esc(dirty() ? tr("Unsaved") : tr("Saved"))}</span>
    ${planRef ? ib("stCopyPlan",tr("SaveAs"),"copy") : ""}
    ${btn("stSave","Update","check")}${main("stPreview","Next","play")}</div>`;
  const tabs = ["Steps","Assign"].map((k) =>
    button("stTab", tr(k), k === "Steps" ? "branch" : "sliders", "",
      `data-tab="${k}" aria-pressed="${tab === k}"`)).join("");
  const profile = `<div class="stTabs row">${tabs}<span class="sp"></span><span class="cut" title="${esc(subject)}">
    ${esc(target ? tr("Scope") : tr("Detached"))}</span></div>`;
  const panel = `<div class="stPropsArea">${profile}<section class="stProps">
    ${notice ? '<div class="stNote">' + icon("info") + '<span>' + esc(tr(notice)) + "</span></div>" : ""}
    ${sharing.originNote(sheet.shared,row)}${props}</section></div>`;
  display("edit", tr("Studio"), top + `<div class="stLayout${sheet.map.active?" stMapped":""}">${board()}${panel}</div>`);
  bindMap({view:sheet.map,plan,focus:mapFocus(),draw,pick:pickCard,link:(id) => {
    if (row && row.id !== id) flipLink(row,id);
  }});
  $("#stTitle").oninput = (e) => { plan.name = e.target.value; changed(); };
  if (tab === "Assign") {
    $("#stProfileTitle").oninput = (e) => { sheet.bindings.name = e.target.value; changed(true); };
    if ($("#stPreset")) $("#stPreset").onchange = async (e) => {
      const item = catalog.library.find((x) => x.id === e.target.value);
      try {
        const saved = item && await api("studio-open", shr(item));
        if (!live(e.target)) return;
        const members = {};
        for (const step of plan.steps) {
          const a = saved?.value.members[step.id];
          if (a && assignable(step) && (step.mode === "api") === (a.connection === "api")) members[step.id] = a;
        }
        sheet.bindings = { name:saved?.value.name || tr("Local"), members };
        sheet.bindingsRef = item && shr(item);
        changed(true);
        sheet.changedBindings = !!saved && Object.keys(members).length !== Object.keys(saved.value.members).length;
        draw();
      } catch (err) { feedback(err); }
    };
  } else if (row) {
    $("#stStepTitle").oninput = (e) => {
      row.name = e.target.value;
      changed();
      const node = document.getElementById("stNode-" + row.id);
      node.querySelector("strong").textContent = row.name;
      node.setAttribute("aria-label", row.name);
    };
    $("#stEnabled").onchange = (e) => { checkpoint(); row.enabled = e.target.checked; draw(); };
    op.bindAction(row, changed, (action) => {
      checkpoint();
      if (action) {
        row.operation = action;
        row.options = {};
        row.type = catalog.actions[action][1];
      } else {
        delete row.operation;
        delete row.options;
        row.type = "text";
      }
      if (memberKey(row)) { delete sheet.bindings.members[row.id]; changed(true); }
      draw();
    });
    $("#stMode").onchange = (e) => {
      checkpoint();
      row.mode = e.target.value;
      if (!["api","manual"].includes(row.mode) && row.operation) {
        delete row.operation;
        delete row.options;
        row.type = "text";
      }
      if (memberKey(row)) { delete sheet.bindings.members[row.id]; changed(true); }
      if (row.mode !== "author") row.skills = [];
      if (row.mode === "tool") {
        row.tool = row.type === "file" ? "bundle" : "join";
        row.type = row.tool === "bundle" ? "file" : "text";
        row.instruction = "";
      } else delete row.tool;
      draw();
    };
    $("#stGate").onchange = (e) => { row.next = e.target.value; changed(); draw(); };
    if ($("#stTool")) $("#stTool").onchange = (e) => {
      checkpoint();
      row.tool = e.target.value;
      row.type = row.tool === "bundle" ? "file" : "text";
      draw();
    };
    if ($("#stOutputType")) $("#stOutputType").onchange = (e) => {
      checkpoint();
      row.type = e.target.value;
      draw();
    };
    if ($("#stInstruction")) $("#stInstruction").oninput = (e) => { row.instruction = e.target.value; changed(); };
    if ($("#stSkills")) $("#stSkills").oninput = (e) => {
      row.skills = e.target.value.split(",").map((x) => x.trim()).filter(Boolean);
      changed();
    };
    $("#stAccept").oninput = (e) => {
      row.accept = e.target.value;
      const gate = !!row.accept.trim() || row.mode === "author" || row.type === "evidence";
      $("#stGate").value = gate ? "ask" : row.next;
      $("#stGate").disabled = gate;
      changed();
    };
    for (const control of $$("[data-link]")) control.onchange = () => flipLink(row, control.dataset.link);
    if (assignable(row)) bindPicker((m) => {
      if (m) sheet.bindings.members[row.id] = m;
      else delete sheet.bindings.members[row.id];
      changed(true);
    }, row, memberKey(row), draw);
  } else connectInputs();
}
function connectInputs() {
  for (const [i, row] of sheet.plan.inputs.entries()) {
    const name = $("#stName-" + i), type = $("#stFormat-" + i);
    if (name) name.oninput = () => {
      row.name = name.value;
      changed();
      const card = document.getElementById("stNode-" + row.id);
      if (card) card.querySelector("strong").textContent = row.name;
    };
    if (type) type.onchange = () => {
      checkpoint();
      if (binary(row.type) || binary(type.value)) delete sheet.values[row.id];
      row.type = type.value;
      sheet.inputFocus = row.id;
      draw();
    };
    bindEntry("stValue-"+i,row.type,(v) => {
      sheet.values[row.id] = v;
      keepUploads(sheet.values,undo?.values);
      const card = document.getElementById("stNode-" + row.id);
      if (card?.querySelector("small")) card.querySelector("small").textContent = tr(v ? "Attached":"Fill");
      changed(false,true);
    });
  }
}
function selectStep(id) {
  sheet.tab = "Steps";
  highlight(id);
  $(".stProps").scrollTop = 0;
  if (window.innerWidth <= 760) $(".stPropsArea").scrollIntoView({ block:"start" });
}
function addStep(mode = "manual", after = -1) {
  checkpoint();
  const { steps, inputs } = sheet.plan, at = after === -1 ? steps.length : after+1;
  const prev = steps.slice(0,at).filter((r) => r.enabled).at(-1);
  const links = prev ? [prev.id] : inputs.map((x) => x.id);
  const row = mode === "author" ? makeStep(mode, links, tr("ReturnName"), tr("ReturnText")) :
    makeStep(mode, links, tr("Step") + " " + number(steps.length + 1));
  steps.splice(at, 0, row);
  selectStep(row.id);
  $("#stStepTitle")?.select();
}
function move(delta) {
  const { steps } = sheet.plan, i = steps.indexOf(focused());
  if (!steps[i + delta]) return;
  checkpoint();
  [steps[i], steps[i+delta]] = [steps[i+delta], steps[i]];
  highlight(sheet.focus, delta === 1 ? "stDown" : "stUp");
}
actions.stTab = (el) => { sheet.tab = el.dataset.tab; draw(); };
actions.stUndo = () => { if (undo) { sheet = undo; undo = null; draw(); } };
actions.stFocus = actions.stAssign = (el) => selectStep(el.dataset.id);
actions.stAppend = () => addStep();
actions.stInsert = () => addStep("manual", sheet.plan.steps.indexOf(focused()));
actions.stReturn = () => addStep("author");
actions.stUp = () => move(-1);
actions.stDown = () => move(1);
actions.stDuplicate = () => {
  checkpoint();
  const row = focused(), copy = { ...structuredClone(row), id: "s" + uid() };
  sheet.plan.steps.splice(sheet.plan.steps.indexOf(row)+1, 0, copy);
  if (memberKey(row)) {
    sheet.bindings.members[copy.id] = structuredClone(memberKey(row));
    changed(true);
  }
  selectStep(copy.id);
};
actions.stDelete = () => {
  checkpoint();
  const at = sheet.plan.steps.indexOf(focused());
  if (sheet.bindings.members[sheet.focus]) { delete sheet.bindings.members[sheet.focus]; changed(true); }
  sheet.plan.steps.splice(at, 1);
  selectStep(sheet.plan.steps[at]?.id || sheet.plan.steps.at(-1)?.id || "params");
};
actions.stInput = () => {
  checkpoint();
  const rows = sheet.plan.inputs;
  rows.push({ id:"p"+uid(), type:"text", name:tr("Source") + " " + number(rows.length+1) });
  sheet.inputFocus = rows.at(-1).id;
  draw();
  $("#stName-"+(rows.length-1))?.select();
};
actions.stDeleteInput = (el) => {
  checkpoint();
  sheet.plan.inputs = sheet.plan.inputs.filter((r) => r.id !== el.dataset.id);
  if (sheet.inputFocus === el.dataset.id) sheet.inputFocus = null;
  delete sheet.values[el.dataset.id];
  draw();
};
async function persist(kind, asCopy = false) {
  const original = sheet, ref = kind + "Ref", flag = kind === "bindings" ? "changedBindings" : "changed";
  const value = structuredClone(sheet[kind]);
  const source = kind === "plan" ? { scopeTask:sheet.target?.id, copyFrom:asCopy ? sheet.planRef : undefined } : {};
  const record = await api("studio-save", { ...(asCopy ? {} : sheet[ref]), ...source, kind, value });
  if (original !== sheet || !live()) return false;
  remember(catalog,record);
  sheet[ref] = shr(record);
  if (kind === "plan") sheet.shared = record.shared;
  if (JSON.stringify(value) === JSON.stringify(sheet[kind])) {
    sheet[kind] = record.value;
    sheet[flag] = false;
  }
  undo = null;
  return true;
}
async function saveAll(copy = false) {
  if (sheet.saving) return;
  const original = sheet;
  sheet.saving = true;
  try {
    if ((sheet.changed || !sheet.planRef || copy) && !await persist("plan", copy)) return;
    if (sheet.changedBindings && !await persist("bindings", copy)) return;
    if (page === "edit") draw();
  } finally { original.saving = false; }
}
actions.stSave = () => saveAll();
actions.stCopyPlan = () => saveAll(true);
actions.stSaveProfile = async () => { if (await persist("bindings")) draw(); };
actions.stCopyProfile = async () => { if (await persist("bindings", true)) draw(); };
actions.stDropProfile = () => removeEntry({ ...sheet.bindingsRef, name:sheet.bindings.name }, () => {
  if (!catalog.library.find((x) => x.id === sheet.bindingsRef?.id)) {
    sheet.bindingsRef = null;
    changed(true);
  }
  draw();
});
function leave(next) {
  if (!dirty()) return next();
  display("leave",tr("CloseTitle"),'<div class="stSafe">' + title(sheet.plan.name) +
    hint(tr("CloseInfo")) + "</div>", btn("stBack","Keep") + btn("stDiscard","Discard") + main("stCommit","Update"));
  actions.stBack = draw;
  actions.stDiscard = () => { sheet = null; return next(); };
  actions.stCommit = async () => { await saveAll(); if (!dirty()) { sheet = null; await next(); } };
}
actions.stHome = () => leave(() => actions.studio());
root.addEventListener("close", () => {
  if (root.open) return;
  pendingOpen++;
  ready();
  sheet = undo = page = null;
});
function cautiousClose(e) {
  if (live() && sharing.pendingClose(e,close)) return;
  if (!live() || !sheet || !dirty() || !["edit","preview","confirm","leave"].includes(page)) return;
  e.preventDefault();
  e.stopImmediatePropagation();
  if (page === "leave") draw();
  else leave(close);
}
$("#dismiss").addEventListener("click", cautiousClose, true);
root.addEventListener("cancel", cautiousClose);
document.addEventListener("keydown", (e) => {
  if (!live() || page !== "edit") return;
  if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "s") {
    e.preventDefault();
    saveAll().catch(feedback);
  }
  if (e.altKey && e.shiftKey && focused() && ["ArrowUp", "ArrowDown"].includes(e.key)) {
    e.preventDefault();
    move(e.key === "ArrowUp" ? -1 : 1);
  }
});

function targetInfo() {
  const { target, subject } = sheet;
  if (target) return `<div class="stNote">${icon("folder")}<span><b>${esc(tr("Scope"))}</b> · ${esc(subject)}</span></div>`;
  const t = state.current;
  const attach = t && ["done","review"].includes(t.state) && !t.released && !t.exerciseKind;
  return title(tr("Detached")) + hint(tr("NoAccess")) +
    (attach ? button("stAttach", tr("Linked")+" · "+t.rootGoal.slice(0,68),"folder","subButton") : "");
}
function recipients(proof) {
  return sheet.plan.steps.filter((s) => s.enabled).map((row, i) => {
    const a = proof?.recipients?.[row.id];
    const label = row.mode === "tool" ? tr(row.tool) : a?.label ? dest(a) : routeLabel(row, memberKey(row));
    return `<section class="stReviewRow">
      ${symbol(row.mode)}<div><strong>${counter(i+1)} · ${esc(row.name)}</strong>
        ${row.operation ? hint(op.actionName(row.operation)) : ""}
        ${row.mode==="api" ? op.actionTerms(row.operation,a) : ""}
        ${op.balance(proof?.balances?.[row.id])}
        <p>${esc(label)} · ${esc(typeName(row.type))}</p>${a && address(a) ? hint(address(a)) : ""}
        <small>${esc(row.needs.length ? tr("Depends") + " · " + keys(row) : tr("NoLinks"))}</small>
        ${row.mode === "author" ? hint(tr("authorHint")) : ""}
        ${row.instruction || row.accept ? `<details ${sheet.shared?"open":""}><summary>${esc(tr("Instruction"))}</summary>
          <p>${esc(row.instruction)}</p>${hint(row.accept)}</details>` : ""}
        ${sharing.checkRow(proof,row,i)}
      </div>${ib("stAmend",tr("Details"),"sliders",attr(row.id))}</section>`;
  }).join("");
}
function reviewInput(proof = null) {
  const issues = errors(sheet.plan);
  const attention = [...new Set(issues.map((v) => v.step))].map((id) => {
    const reason = issues.find((v) => v.step === id);
    return button("stAmend", (id ? nameOf(id) + " · " : "") + issueText(reason), "alert", "stBad", attr(id));
  }).join("");
  const inputSummary = sheet.plan.inputs.map((r) => {
    const targets = sheet.plan.steps.filter((step) => step.enabled && step.needs.includes(r.id)).map((s) => s.name);
    return `<details${binary(r.type) ? " open":""}><summary>${esc(r.name)} · ${esc(typeName(r.type))}</summary>
      ${binary(r.type) ? stagedLabel(sheet.values[r.id]) : `<pre>${esc(sheet.values[r.id])}</pre>`}
      ${hint(targets.length ? tr("Recipients")+" · "+targets.join(", ") : tr("Unused"))}</details>`;
  }).join("");
  display(proof ? "confirm" : "preview", tr("Review"), `<div class="stReview"><div>
    ${label(sheet.plan.name)}${targetInfo()}
    ${sheet.shared ? warn(l("shWhy")) + sharing.originNote(sheet.shared) : ""}
    ${proof ? title(tr("InputReview")) + inputSummary +
      datum(tr("Calls"), number(proof.calls) + " / " + number(proof.limit)) :
      params(true) + field(tr("Limit"),input("stLimit",sheet.limit,"",'type="number" min="1" max="'+catalog.limit+'"'))}
    ${hint(tr("Price"))}${attention ? title(tr("Problem")) + attention : ""}
    </div><div>${title(tr("Checklist"))}${hint(tr("Permits"))}${recipients(proof)}</div></div>`,
    btn("stEdit","Keep","back") + (proof ? main("stStart","Start","play") : main("stCheck","Verify","check")));
  if (proof) sharing.bindReview(proof);
  if (!proof) {
    connectInputs();
    $("#stLimit").oninput = (e) => { sheet.limit = Number(e.target.value); changed(false,true); };
  }
}
function payload() {
  const { plan, bindings, target, values, limit, changed, changedBindings, planRef, bindingsRef } = sheet;
  return { plan, bindings, target, values, limit, planRef: changed ? null : planRef,
    bindingsRef: changedBindings ? null : bindingsRef };
}
actions.stPreview = () => {
  if (sheet.shared && sheet.changed) { feedback(l("shUpdated")); return; }
  checkUploads();
  reviewInput();
};
actions.stAmend = (el) => {
  const id = el.dataset.id;
  selectStep(sheet.plan.steps.some((r) => r.id === id) ? id : "params");
};
actions.stEdit = () => draw();
actions.stAttach = () => {
  Object.assign(sheet, contextOf(state.current));
  changed(false,true);
  reviewInput();
};
actions.stCheck = async (el) => {
  checkUploads();
  const draft = structuredClone(payload());
  const proof = await api("studio-preview", draft);
  if (!live(el) || JSON.stringify(draft) !== JSON.stringify(payload())) return;
  sheet.issues = proof.issues;
  if (proof.issues.length) { reviewInput(); return; }
  sheet.proof = proof;
  sheet.request ||= uid();
  reviewInput(proof);
};
actions.stStart = async (el) => {
  const run = await api("studio-start", { ...payload(), ...sharing.decisions(sheet.proof), confirmed:true, seal:sheet.proof.seal, request:sheet.request });
  if (live(el)) openRun(run,pendingOpen,Object.values(sheet.values).map((v) => v?.upload));
};
function openRun(run, epoch = pendingOpen, consumed = []) {
  if (!live() || epoch !== pendingOpen) return;
  const map = newMap(sheet?.map?.active ?? run.plan.inputs.some((r) => binary(r.type)));
  ready(consumed);
  lastRun = run;
  sheet = null;
  const editAgain = (r) => {
    const t = state.current;
    const context = t && t.id === r.task ? contextOf(t) : {};
    edit(r.plan, { ...context, map:map.active, bindings:r.bindings, planRef:r.planRef, shared:r.shared, bindingsRef:r.bindingsRef });
  };
  stopWatching = watchRun(run, { display, live, tr, status, symbol, label, title, main, btn, map,
    dest, address, counter, editAgain, picker, bindPicker, attr, optionsFor, cleanMember,
    changed:(r) => { lastRun = r; } });
}
