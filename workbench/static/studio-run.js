// An open run follows durable receipts. No polling path can initiate a model call.
import { l, language, date, number } from "./locale.js";
import { markdown } from "./markdown.js";
import { historyFor } from "./studio-history.js";
import { bindMap, diagram, viewSwitch } from "./studio-map.js";
import {
  binary, bindEntry, checkUploads, clearUploads, download, entry, fileBlob, keepUploads, typeName,
} from "./studio-materials.js";
import {
  $, $$, actions, api, area, box, button, close, copy, datum, esc, feedback, field,
  hint, icon, state, warn,
} from "./widgets.js";

const running = (s) => ["ready", "author", "intent", "sending", "remote", "polling"].includes(s);
const final = (s) => ["done", "stopped"].includes(s);
const compact = (value) => "<pre class=\"stOutput\">" + esc(value) + "</pre>";

export function watchRun(initial, tools) {
  const { display, live, tr, status, symbol, label, title, main, btn, dest, address, counter,
    editAgain, picker, bindPicker, attr, changed, map } = tools;
  let compare, picked, supplied, stale;
  const previews = new Map();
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
  const history = () => historyFor(run,{name,dest,version});
  const clearDraft = (value) => {
    clearUploads(value ? [value.upload] : []);
    supplied = picked = compare = stale = undefined;
    detail = selected = editing = null;
  };
  const dispose = () => {
    for (const promise of previews.values()) promise.then((url) => URL.revokeObjectURL(url)).catch(()=>{});
    previews.clear();
  };
  const fieldValue = (id) => document.getElementById(id)?.type === "file" ?
      supplied : document.getElementById(id)?.value;

  async function loadValue(ref, target) {
    if (["IMG", "AUDIO", "VIDEO"].includes(target?.tagName)) {
      if (!previews.has(ref)) previews.set(ref,fileBlob(run,ref,open).then((blob) => URL.createObjectURL(blob)));
      const url = await previews.get(ref);
      if (open() && target.isConnected && target.dataset.value === ref) {
        if (target.tagName === "IMG") {
          target.src = url;
          await target.decode();
          target.dataset.ready = "true";
        } else {
          const unsupported = () => {
            target.hidden = true;
            if (target.nextElementSibling) target.nextElementSibling.hidden = false;
          };
          target.onerror = unsupported;
          target.onloadedmetadata = () => { target.dataset.ready = "true"; };
          if (!target.canPlayType(run.materials[ref].mime)) unsupported();
          else target.src = url;
        }
      }
      return;
    }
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
    checkUploads();
    if (stale) throw Error(tr("RefreshRun"));
    const current = run.rev;
    let fresh;
    try { fresh = await control(action,data); }
    catch (e) { await sync(); throw e; }
    if (!open() || run.rev !== current && fresh.rev < run.rev) return;
    run = fresh;
    changed(run);
    clearDraft(data.value);
    if (!["replace","access","select"].includes(action)) focus = initially();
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
      if (detail || supplied || $(".stUpload[aria-busy]")) {
        stale = fresh;
        $("#stChangedRun").hidden = false;
        return;
      }
      const follow = focus === run.step;
      run = fresh;
      changed(run);
      clearDraft();
      if (follow) focus = initially();
      draw();
    } catch (error) { if (open()) feedback(error); }
    finally { next(); }
  }
  function outline() {
    const counts = number(steps.filter((s) => run.selected[s.id]).length)+" / "+number(steps.length);
    const calls = tr("Calls")+" · "+number(run.calls)+" / "+number(run.limit);
    if (map.active) return diagram({view:map,plan:run.plan,focus,run:true,symbol,
      describe:(row) => {
        const ref = run.selected[row.id], m = run.materials[ref], active = row.id === run.step;
        const phase = active ? status(run.state) : run.pendingApproval[row.id] ? tr("approval") :
          ref ? tr("Received") : tr("NotStarted");
        return { subtitle:row.mode ? phase : m?.name || tr("ByOwner"), badge:version(ref),
          bad:m?.restricted ? tr("Private") : active && ["unknown","blocked"].includes(run.state) ? phase : "",
          active:active && running(run.state), received:!!ref };
      },footer:label(calls)});
    return `<section class="stBoard" aria-label="${esc(tr("Status"))}">
      ${viewSwitch(map,label(tr("Steps")+" · "+counts))}
      <div class="stBoardContent"><div class="stRunInputs">${run.plan.inputs.map((r) =>
        `<button type="button" class="cut" data-act="stRunStep" ${attr(r.id)} aria-current="${r.id===focus?"step":"false"}">
          ${icon("file")}${esc(r.name)} · ${version(run.selected[r.id])}</button>`).join("")}</div>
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
  function spending(item) {
    if (!item.sent) return "";
    const u = item.actual?.usage || {};
    const details = [u.tokens != null ? tr("Tokens")+" · "+number(u.tokens) : "",
      u.usd !== undefined ? tr("ReportedCost")+" · "+u.usd+" USD" : tr("CostUnknown")];
    return hint(details.filter(Boolean).join(" · "));
  }
  function remoteInfo(job) {
    if (!job) return "";
    const status = (v) => l("spJob_"+v);
    return `<section class="spRemote">
      <strong>${esc(l("spRemoteOrder"))}${job.jobId ? " · "+esc(job.jobId) : ""}</strong>
      ${job.upload !== "none" ? datum(l("spUploaded"),status(job.upload)+(job.fileId ? " · "+job.fileId : "")) : ""}
      ${job.deletion !== "none" ? datum(l("spDelete"),status(job.deletion)) : ""}
      ${datum(l("spGeneration"),status(job.generation))}
      ${job.cancel !== "none" ? datum(l("spCancel"),status(job.cancel)) : ""}
      ${job.retrieval !== "none" ? datum(l("spRetrieval"),status(job.retrieval)) : ""}
      ${datum(l("spExternal"),l(job.expense === "held" ? "spHeld" : "spUsed"))}
      ${job.expense === "held" ? hint(l("spDeadline")+" "+date(job.until,true)) : ""}
    </section>`;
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
        ${spending(a)}${remoteInfo(a.remote)}
        ${a.chosen ? hint(tr("Chosen")+" · "+name(run.materials[a.chosen].origin)+" "+version(a.chosen)) : ""}
        ${Object.keys(a.uses).length ? hint(history().references(a.uses)) : ""}
        ${a.note ? hint(a.note) : ""}${a.resolution ? hint(a.resolution) : ""}</div>`).join("")}</details>` : "";
  }
  function buttons(row) {
    const current = run.selected[row.id];
    const cancel = btn("stCancelDetail","Back");
    if (detail === "replace") return title(tr("Replace")) + history().impacts(current) +
      entry("stReplacement",row.name,row.type,supplied,5) +
      `<div class="row wrap">${cancel}${main("stPutVersion","KeepVersion")}</div>`;
    if (detail === "select") return title(tr("PickVersion")+" · "+version(picked)) + history().impacts(current) +
      `<div class="row wrap">${cancel}${main("stPutSelection","Apply")}</div>`;
    if (detail === "access") {
      const restore = run.materials[picked].restricted;
      return title(tr(restore?"Permit":"Restrict")+" · "+version(picked)) +
        hint(tr(restore?"AllowNote":"DenyNote")) + cancel + main("stPutAccess","Apply");
    }
    const attempt = run.attempts.at(-1), job = attempt?.step === run.step ? attempt.remote : null;
    if (detail === "cancelRemote") return warn(l("spCancelHint")) + cancel +
      button("spConfirmCancel", l("spCancelRequest"), "pause", "danger");
    if (detail === "stop") return warn(job ? l("spLocalHint") : tr("StopInfo")) + btn("stCancelDetail","Back") +
      button("stEnd",tr("Stop"),"pause","danger");
    if (detail === "back") return hint(tr("ReturnHelp")) + field(tr("Why"), area("stNote","",tr("Do"),3)) +
      `<div class="row wrap">${btn("stCancelDetail","Back")}${main("stReturnNow","RequestChange","back")}</div>`;
    if (detail === "choose") return title(tr("Reassign")) + hint(tr("OnlyHere")) + picker(row,editing) +
      `<div class="row wrap">${btn("stCancelDetail","Back")}${main("stConfirmChoice","Verify")}</div>`;
    if (detail === "choice") return title(dest(selected.recipient)) + hint(address(selected.recipient)) +
      hint(tr("OnlyHere")) + btn("stCancelDetail","Back") + main("stApplyChoice","Apply");
    const active = row.id === run.step;
    let contents = active ? remoteInfo(job) : "";
    if (active && job && ["remote","polling","remotePaused","sending"].includes(run.state)) {
      if (run.reason) contents += warn(language() === "ru" ? run.reason : l("spResumeHint"));
      if (job.stop) return contents + hint(l("spStopping"));
      if (run.state === "remotePaused") contents += hint(l("spResumeHint")) +
        button("spContinue",l(job.stage === "order" ? "spSubmitAfterUpload" : "spContinueOrder"),"play","mainButton");
      if (["remote","remotePaused"].includes(run.state) && job.jobId &&
          job.stage === "status" && attempt.assignment.videoCancel)
        contents += button("spCancelRemote",l("spCancelRequest"),"pause","subButton");
      return contents + button("stStop",l("spStopLocal"),"pause","subButton");
    }
    if (active && run.reason) contents += warn(language() === "ru" ? run.reason : tr(run.state === "unknown" ? "NoRetry" : "Errors"));
    if (active && run.state === "unknown") {
      const ask = run.trial || job?.stop || row.mode === "author" || run.attempts.at(-1)?.superseded;
      return contents + hint(ask ? tr("NoRetry") : tr("ResolveHint")) +
        field(tr("Resolution"),area("stResolution")) + (!ask ? entry("stRecovered",tr("Recovered"),row.type,supplied) : "") +
        box("stChecked",tr("Resolved")) + main("stResolve","Resolve");
    }
    if (run.trial) {
      if (!active) return contents;
      if (run.state === "approval") return contents + hint(l("spVerifySample")) +
        button("stApprove",l("spAcceptSample"),"check","mainButton");
      if (run.state === "paused" && !run.calls) return contents + main("stResume","Continue","play");
      return contents + (run.state === "blocked" ? hint(l("spVerifyAgain")) : "");
    }
    if (active && run.state === "waiting") {
      contents += entry("stSupply",tr("Output")+" · "+typeName(row.type),row.type,supplied,6) + main("stProvide","Provide");
    }
    if (active && run.state === "approval") contents += hint(tr("ReviewResult"));
    const edit = row.mode && run.selected[row.id] && ["waiting","done","approval","blocked","paused"].includes(run.state);
    return contents + `<div class="row wrap stActions">
      ${active && run.state === "approval" ? main("stApprove","Check") : ""}
      ${active && ["paused","blocked"].includes(run.state) ? main("stResume","Continue","play") : ""}
      ${active && ["paused","blocked"].includes(run.state) && ["api","agent"].includes(row.mode) ?
        btn("stChangeReceiver","Reassign","sliders") : ""}
      ${edit ? btn("stRevise","Return","restore") : ""}
      ${active && !current && ["sending","blocked","paused"].includes(run.state) ? btn("stReplace","OwnResult","compose") : ""}
      </div>`;
  }
  function inspector() {
    const row = rows.find((s) => s.id === focus) || steps[0], a = run.recipients[row.id];
    const part = history();
    return `<section class="stProps"><div class="stTop row">${label(row.mode ?
      tr("Step")+" "+counter(steps.indexOf(row)+1) : tr("Origin"))}
      <span class="sp"></span>${label(row.mode ? tr(row.mode) : typeName(row.type))}</div>
      <h3>${esc(row.name)}</h3>
      ${dest(a) ? hint(dest(a) + " · " + address(a)) : ""}
      ${row.instruction ? compact(row.instruction) : ""}
      ${row.accept ? datum(tr("Accept"),row.accept) : ""}
      ${run.feedback[row.id] ? warn(run.feedback[row.id]) : ""}
      ${part.inputs(row)}${part.result(row,compare)}
      <div id="stActions">${buttons(row)}</div>
      ${part.log(row)}${attemptLog(row)}
      ${map.active ? hint(tr(run.calls?"Price":"NoModel"))+(run.task ? btn("stTask","BackToTask","folder") : "") : ""}
      </section>`;
  }
  function draw() {
    if (stopped) return;
    const generation = ++rendering;
    const statusText = run.pause ? tr("Pausing") : status(run.state);
    display("run", tr("RunName"), `<div class="stHeader row">
      ${btn("studio","Shelf","back")}<strong class="cut">${esc(run.plan.name)}</strong>
      <span class="sp"></span><span class="stState" data-state="${run.state}" role="status">${esc(statusText)}</span>
      ${focus !== run.step && run.step && !running(run.state) ? btn("stCurrent","Proceed","go") : ""}
      ${running(run.state) && !run.pause ? btn("stPause","Pause","pause") : ""}
      ${["ready","paused","approval","waiting","blocked"].includes(run.state) ? btn("stStop","Stop") : ""}
      ${final(run.state) && !run.trial ? main("stAgain","EditRun","compose") : ""}</div>
      <div id="stChangedRun" class="stChanged" ${stale?"":"hidden"}>${esc(tr("RefreshRun"))}
        ${btn("stRefreshRun","Refresh","restore")}</div>
      <div class="stLayout${map.active?" stMapped":""}">${outline()}${inspector()}</div>`);
    bindMap({view:map,plan:run.plan,focus,draw,pick:select});
    const row = rows.find((s) => s.id === focus);
    for (const id of ["stSupply","stReplacement","stRecovered"]) {
      if ($("#"+id)) bindEntry(id,row.type,(v) => { supplied = v; keepUploads({supplied}); });
    }
    if (detail === "choose") bindPicker((m) => { editing = m; }, repoRow(), editing, draw);
    const blend = $("#stBlend");
    if (blend) blend.oninput = () => $(".stSlide").style.setProperty("--split",blend.value+"%");
    const assets = $$("#modal [data-value]");
    const visible = new Set(assets.map((n) => n.dataset.value));
    for (const [ref,promise] of previews) if (!visible.has(ref)) {
      promise.then((url) => URL.revokeObjectURL(url)).catch(()=>{});
      previews.delete(ref);
    }
    for (const target of assets) {
      const show = () => loadValue(target.dataset.value, target).catch((e) => {
        if (open() && generation === rendering && target.isConnected) feedback(e);
      });
      const expand = target.closest("details");
      if (expand) expand.ontoggle = () => { if (expand.open && !target.src) show(); };
      if (!expand || expand.open) show();
    }
    next();
  }

  const repoRow = () => steps.find((s) => s.id === run.step);
  const select = (id) => {
    if (stale) return feedback(tr("RefreshRun"));
    clearDraft();
    focus = id;
    draw();
    $(".stProps").scrollTop = 0;
    $(".stBoard [aria-current=step]")?.focus({preventScroll:true});
    if (window.innerWidth <= 760) $(".stProps").scrollIntoView({block:"start"});
  };
  actions.stRefreshRun = () => {
    if (stale) { run = stale; changed(run); }
    clearDraft();
    select(initially());
  };
  actions.stDownload = async (el) => {
    const ref = el.dataset.id;
    const blob = await fileBlob(run,ref,() => open() && el.isConnected);
    if (open() && el.isConnected) download(blob,run.materials[ref].name);
  };
  actions.stCompare = (el) => {
    compare = el.dataset.id === compare ? "" : el.dataset.id;
    draw();
    $(".stCompare")?.scrollIntoView({block:"nearest"});
    ($(".stCompare [data-act=stSelectVersion]") || $(".stVersionList button"))?.focus({preventScroll:true});
  };
  const ask = (mode,el) => {
    detail = mode;
    picked = el.dataset.id;
    supplied = undefined;
    draw();
    $("#stActions").scrollIntoView({block:"nearest"});
    ($("#stReplacement") || $("#stActions .mainButton"))?.focus();
  };
  actions.stReplace = (el) => ask("replace",el);
  actions.stSelectVersion = (el) => ask("select",el);
  actions.stAccess = (el) => ask("access",el);
  actions.stPutSelection = () => act("select",{step:focus,ref:picked,confirmed:true});
  actions.stPutAccess = () => act("access",{step:focus,ref:picked,allowed:!!run.materials[picked].restricted,confirmed:true});
  actions.stPutVersion = () => act("replace",{step:focus,value:fieldValue("stReplacement"),confirmed:true});
  actions.stUsePicked = (el) => act("provide",{chosen:el.dataset.id});
  actions.stRunStep = (el) => select(el.dataset.id);
  actions.stCurrent = () => select(run.step);
  actions.stPause = () => act("pause");
  actions.stStop = () => { detail = "stop"; draw(); };
  actions.spCancelRemote = () => { detail = "cancelRemote"; draw(); };
  actions.spConfirmCancel = () => act("cancelRemote",{confirmed:true});
  actions.spContinue = () => act("continueRemote",{confirmed:true});
  actions.stEnd = () => act("stop",{confirmed:true});
  actions.stCancelDetail = () => { if (stale) return actions.stRefreshRun(); clearDraft(); draw(); };
  actions.stResume = () => act("resume");
  actions.stApprove = () => act("approve");
  actions.stProvide = () => act("provide",{ value:fieldValue("stSupply") });
  actions.stRevise = () => { detail = "back"; draw(); $("#stNote")?.focus(); };
  actions.stReturnNow = () => act("return",{ step:focus, note:$("#stNote").value });
  actions.stResolve = () => act("resolve",{ note:$("#stResolution").value, confirmed:$("#stChecked").checked,
    value:fieldValue("stRecovered") });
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
  return () => { stopped = true; clearTimeout(timer); values.clear(); dispose(); };
}
