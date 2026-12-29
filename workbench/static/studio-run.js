// An open run follows durable receipts. No polling path can initiate a model call.
import { l, language, date, number } from "./locale.js";
import { markdown } from "./markdown.js";
import {
  $, $$, actions, api, area, box, button, close, copy, datum, esc, feedback, field,
  hint, icon, state, warn,
} from "./widgets.js";

const running = (s) => ["ready", "author", "intent", "sending"].includes(s);
const final = (s) => ["done", "stopped"].includes(s);
const compact = (value) => "<pre class=\"stOutput\">" + esc(value) + "</pre>";

export function watchRun(initial, tools) {
  const { display, live, tr, status, symbol, label, title, main, btn, dest, address, counter,
    editAgain, picker, bindPicker, attr, changed } = tools;
  let run = initial, timer, stopped = false, focus, detail, selected, editing, rendering = 0;
  const rows = [...run.plan.inputs, ...run.plan.steps];
  const steps = run.plan.steps.filter((r) => r.enabled);
  const name = (id) => rows.find((r) => r.id === id)?.name || "";
  const initially = () => run.step || steps.at(-1)?.id;
  const open = () => !stopped && live() && $("#modal").dataset.stView === "run";
  const request = () => ({ id:run.id, rev:run.rev });
  const control = (action, data = {}) => api("studio-control", { ...request(), action, ...data });
  const version = (ref) => ref ? "v" + number(run.materials[ref].version) : "";
  const values = new Map();

  async function loadValue(ref, target) {
    if (!values.has(ref)) values.set(ref, (await api("studio-value", { id:run.id, ref })).text);
    if (open() && target?.isConnected && target.dataset.value === ref) {
      if (target.classList.contains("md")) {
        markdown(target, values.get(ref));
        for (const link of target.querySelectorAll("a")) link.replaceWith(link.textContent);
      } else target.textContent = values.get(ref);
    }
    return values.get(ref);
  }
  async function act(action, data = {}) {
    const current = run.rev, fresh = await control(action, data);
    if (!open() || run.rev !== current && fresh.rev < run.rev) return;
    run = fresh;
    changed(run);
    detail = selected = editing = null;
    focus = initially();
    draw();
  }
  function next() {
    clearTimeout(timer);
    if (open() && !final(run.state)) timer = setTimeout(sync, running(run.state) ? 920 : 3600);
  }
  async function sync() {
    if (!open()) return;
    try {
      const current = run.rev, fresh = await api("studio-run", request());
      if (!open() || fresh.unchanged || current !== run.rev) return;
      const follow = focus === run.step;
      run = fresh;
      changed(run);
      detail = selected = editing = null;
      if (follow) focus = initially();
      draw();
    } catch (error) { if (open()) feedback(error); }
    finally { next(); }
  }
  function outline() {
    return `<section class="stBoard" aria-label="${esc(tr("Status"))}">
      <div class="stBoardContent"><div class="stCaption">${label(tr("Status"))}
      <span class="sp"></span>${number(steps.filter((s) => run.selected[s.id]).length)} / ${number(steps.length)}</div>
      <div class="stRail"><ol>${steps.map((s, i) => {
        const ref = run.selected[s.id], active = run.step === s.id;
        const phase = active ? status(run.state) : run.pendingApproval[s.id] ? tr("approval") : ref ? tr("Received") : tr("NotStarted");
        return `<li class="stNode ${ref ? "stFinished" : ""}"><button data-act="stRunStep" ${attr(s.id)}
          aria-current="${s.id === focus ? "step" : "false"}">
          <span class="stNo">${counter(i+1)}</span>${symbol(s.mode)}
          <span class="stNodeText"><strong>${esc(s.name)}</strong>
            <small>${esc([phase,version(ref)].filter(Boolean).join(" · "))}</small></span>
          ${active && running(run.state) ? icon("spinner","spin") : run.pendingApproval[s.id] ? icon("pause") : ref ? icon("check") : icon("go")}</button></li>`;
      }).join("")}</ol></div>
      ${datum(tr("Calls"), number(run.calls) + " / " + number(run.limit))}
      ${hint(tr(run.calls ? "Price" : "NoModel"))}
      ${run.task ? btn("stTask","BackToTask","folder") : ""}</div></section>`;
  }
  function attemptLog(row) {
    const entries = run.attempts.filter((a) => a.step === row.id);
    return entries.length ? `<details class="stLog"><summary>${esc(tr("Attempts"))} · ${number(entries.length)}</summary>
      ${entries.slice().reverse().map((a) => `<div class="stTry">
        <time>${esc(date(a.started,true))}</time>
        <b>${esc(status(a.state))} ${version(a.result)}</b>
        ${hint(dest(a.assignment) || tr(a.mode))}
        ${["agent","api","author"].includes(a.mode) ? hint(a.actual?.id ?
          tr("Actual")+" · "+dest(a.actual) : tr("NoReport")) : ""}
        ${a.note ? hint(a.note) : ""}${a.resolution ? hint(a.resolution) : ""}</div>`).join("")}</details>` : "";
  }
  function buttons(row) {
    if (detail === "stop") return warn(tr("StopInfo")) + btn("stCancelDetail","Back") +
      button("stEnd",tr("Stop"),"pause","danger");
    if (detail === "back") return hint(tr("ReturnHelp")) + field(tr("Why"), area("stNote","",tr("Do"),3)) +
      `<div class="row wrap">${btn("stCancelDetail","Back")}${main("stReturnNow","RequestChange","back")}</div>`;
    if (detail === "choose") return title(tr("Reassign")) + hint(tr("OnlyHere")) + picker(row,editing) +
      `<div class="row wrap">${btn("stCancelDetail","Back")}${main("stConfirmChoice","Verify")}</div>`;
    if (detail === "choice") return title(dest(selected.recipient)) + hint(address(selected.recipient)) +
      hint(tr("OnlyHere")) + btn("stCancelDetail","Back") + main("stApplyChoice","Apply");
    const active = row.id === run.step;
    let contents = "";
    if (active && run.reason) contents += warn(language() === "ru" ? run.reason : tr(run.state === "unknown" ? "NoRetry" : "Errors"));
    if (active && run.state === "unknown") {
      const ask = row.mode === "author";
      return contents + hint(ask ? tr("NoRetry") : tr("ResolveHint")) +
        field(tr("Resolution"),area("stResolution")) + (!ask ? field(tr("Recovered"),area("stRecovered")) : "") +
        box("stChecked",tr("Resolved")) + main("stResolve","Resolve");
    }
    if (active && run.state === "waiting") {
      contents += field(tr("Output"), area("stSupply","",tr("TextHint"),6)) + main("stProvide","Provide");
    }
    if (active && run.state === "approval") contents += hint(tr("ReviewResult"));
    const edit = run.selected[row.id] && ["waiting","done","approval","blocked","paused"].includes(run.state);
    return contents + `<div class="row wrap stActions">
      ${active && run.state === "approval" ? main("stApprove","Check") : ""}
      ${active && ["paused","blocked"].includes(run.state) ? main("stResume","Continue","play") : ""}
      ${active && ["paused","blocked"].includes(run.state) && ["api","agent"].includes(row.mode) ?
        btn("stChangeReceiver","Reassign","sliders") : ""}
      ${edit ? btn("stRevise","Return","restore") : ""}
      ${!active && run.step ? btn("stCurrent","Proceed","go") : ""}</div>`;
  }
  function inputs(row) {
    const ref = run.selected[row.id];
    const refs = ref ? run.materials[ref].uses : Object.fromEntries(row.needs.map((n) => [n,run.selected[n]]));
    const visible = Object.entries(refs).filter(([,v]) => v);
    return visible.length ? `<div class="stMaterialList">${label(tr("InputsUsed"))}
      ${visible.map(([source,id]) => `<details><summary>${esc(name(source))} · ${version(id)}</summary>
        <pre class="stOutput" data-value="${id}"></pre></details>`).join("")}</div>` : "";
  }
  function inspector() {
    const row = steps.find((s) => s.id === focus) || steps[0], a = run.recipients[row.id];
    const ref = run.selected[row.id];
    const versions = Object.entries(run.materials).filter(([,m]) => m.origin === row.id);
    return `<section class="stProps"><div class="stTop row">${label(tr("Step") + " " + counter(steps.indexOf(row)+1))}
      <span class="sp"></span>${label(tr(row.mode))}</div>
      <h3>${esc(row.name)}</h3>
      ${dest(a) ? hint(dest(a) + " · " + address(a)) : ""}
      ${row.instruction ? compact(row.instruction) : ""}
      ${row.accept ? datum(tr("Accept"),row.accept) : ""}
      ${run.feedback[row.id] ? warn(run.feedback[row.id]) : ""}
      ${inputs(row)}
      ${ref ? `<div class="stResult"><div class="row">${label(tr("Output") + " · " + version(ref))}
        <span class="sp"></span>${button("stCopyValue",l("copy"),"copy","",attr(ref))}</div>
        <div class="stOutput md" data-value="${ref}"></div>
        <details><summary>${esc(l("source"))}</summary><pre class="stOutput" data-value="${ref}"></pre></details></div>` : ""}
      ${buttons(row)}
      ${versions.length > 1 ? title(tr("Versions")) + versions.map(([id,m]) =>
        `<details><summary>${version(id)} · ${esc(date(m.at,true))}</summary>
          <pre class="stOutput" data-value="${id}"></pre></details>`).join("") : ""}
      ${attemptLog(row)}</section>`;
  }
  function draw() {
    if (stopped) return;
    const generation = ++rendering;
    const statusText = run.pause ? tr("Pausing") : status(run.state);
    display("run", tr("RunName"), `<div class="stHeader row">
      ${btn("studio","Shelf","back")}<strong class="cut">${esc(run.plan.name)}</strong>
      <span class="sp"></span><span class="stState" data-state="${run.state}" role="status">${esc(statusText)}</span>
      ${running(run.state) && !run.pause ? btn("stPause","Pause","pause") : ""}
      ${["ready","paused","approval","waiting","blocked"].includes(run.state) ? btn("stStop","Stop") : ""}
      ${final(run.state) ? main("stAgain","EditRun","compose") : ""}</div>
      <div class="stLayout">${outline()}${inspector()}</div>`);
    if (detail === "choose") bindPicker((m) => { editing = m; }, repoRow(), editing, draw);
    for (const target of $$("[data-value]")) {
      const show = () => loadValue(target.dataset.value, target).catch((e) => {
        if (open() && generation === rendering) feedback(e);
      });
      const expand = target.closest("details");
      if (expand) expand.ontoggle = () => { if (expand.open) show(); };
      else show();
    }
    next();
  }

  const repoRow = () => steps.find((s) => s.id === run.step);
  const select = (id) => { detail = null; focus = id; draw(); $(".stProps").scrollTop = 0; };
  actions.stRunStep = (el) => select(el.dataset.id);
  actions.stCurrent = () => select(run.step);
  actions.stPause = () => act("pause");
  actions.stStop = () => { detail = "stop"; draw(); };
  actions.stEnd = () => act("stop",{confirmed:true});
  actions.stCancelDetail = () => { detail = editing = null; draw(); };
  actions.stResume = () => act("resume");
  actions.stApprove = () => act("approve");
  actions.stProvide = () => act("provide",{ value:$("#stSupply").value });
  actions.stRevise = () => { detail = "back"; draw(); $("#stNote")?.focus(); };
  actions.stReturnNow = () => act("return",{ step:focus, note:$("#stNote").value });
  actions.stResolve = () => act("resolve",{ note:$("#stResolution").value, confirmed:$("#stChecked").checked,
    value:$("#stRecovered")?.value });
  actions.stAgain = () => editAgain(run);
  actions.stTask = () => { close(); return actions.open({dataset:{id:run.task}}); };
  actions.stCopyValue = async (el) => copy(await loadValue(el.dataset.id));
  actions.stChangeReceiver = () => {
    editing = structuredClone(run.bindings.members[run.step]);
    detail = "choose";
    draw();
  };
  actions.stConfirmChoice = async (el) => {
    const choice = await control("choice",{ member:editing });
    if (open() && el.isConnected) { selected = choice; detail = "choice"; draw(); }
  };
  actions.stApplyChoice = () => act("reassign",{ member:editing, confirmed:true, seal:selected.seal });
  focus = initially();
  draw();
  return () => { stopped = true; clearTimeout(timer); values.clear(); };
}
