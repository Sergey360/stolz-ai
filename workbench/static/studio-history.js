// Read-only views of version provenance, past choices and the reach of a proposed change.
import { l, number, date } from "./locale.js";
import { button, esc, hint, icon, warn } from "./widgets.js";
import { binary, fileLabel, measures, typeName } from "./studio-materials.js";

const tr = (k) => l("st" + k);
const tag = (id) => 'data-id="'+esc(id)+'"';
const v = (m) => "v"+number(m.version);

export function historyFor(run, describe) {
  const {name,dest,version} = describe;
  const meta = (ref) => run.materials[ref];
  const known = (ref) => {
    const m = meta(ref);
    if (m.by === "owner") return tr("ByOwner");
    const a = run.attempts.find((r) => r.id === m.by);
    return a?.actual?.id || dest(a?.assignment) || tr(a?.mode || "manual");
  };
  const canChange = !run.trial && !["unknown","author","stopped","polling","remote","remotePaused","cancelling"].includes(run.state);
  function denied(ref) {
    const seen = new Set(), todo = [ref];
    while (todo.length) {
      const current = todo.pop();
      if (seen.has(current)) continue;
      seen.add(current);
      const m = meta(current);
      if (m.restricted) return current;
      if (m.based) todo.push(m.based);
      todo.push(...Object.values(m.uses));
    }
    return "";
  }
  function affected(ref) {
    const changed = new Set([ref]);
    const consumers = [];
    for (const step of run.plan.steps) {
      const output = run.selected[step.id];
      if (output && Object.values(meta(output).uses).some((r) => changed.has(r))) {
        consumers.push(step.name);
        changed.add(output);
      }
    }
    return consumers;
  }
  function references(uses) {
    return Object.entries(uses).map(([k,ref]) => name(k)+" "+version(ref)).join(", ");
  }
  function historyLine(ref) {
    const m = meta(ref);
    const info = [known(ref),date(m.at,true),measures(m)].join(" · ");
    return `<p class="stOrigin">${esc(info)}</p>`;
  }
  function content(ref, full=false) {
    const m = meta(ref);
    const save = button("stDownload",tr("GetFile"),"down","subButton",tag(ref));
    if (binary(m.type)) return `<div class="stAttachment">${fileLabel(m)}
      ${m.type === "image" ? `<img data-value="${ref}" class="stPreviewImage" alt="${esc(m.name)}">` : ""}
      ${["audio","video"].includes(m.type) ? `<${m.type} controls preload="metadata" playsinline
        class="stPlayer" data-value="${ref}" aria-label="${esc(m.name+" · "+v(m))}"></${m.type}>
        <p role="status" hidden>${esc(l("spUnsupported"))}</p>` : ""}
      ${save}</div>`;
    if (full && m.type === "text") return `<div class="stOutput md" data-value="${ref}"></div>
        <details><summary>${esc(l("source"))}</summary><pre class="stOutput" data-value="${ref}"></pre></details>`;
    return `<pre class="stOutput stData" data-value="${ref}"></pre>`;
  }
  function pair(chosen,ref) {
    const m = meta(chosen), other = meta(ref);
    const columns = (content) => `<div class="stPair">${[chosen,ref].map((k) =>
      `<div><b>${esc(v(meta(k)))}</b> · ${esc(known(k))}${content(k)}</div>`).join("")}</div>`;
    if (m.type !== "image" || m.width !== other.width || m.height !== other.height)
      return columns((k) => content(k));
    return `<figure class="stSlide"><div class="stOverlay">
      <img data-value="${ref}" class="stPreviewImage" alt="${esc(other.name+" "+v(other))}">
      <img data-value="${chosen}" class="stPreviewImage" alt="${esc(m.name+" "+v(m))}">
      <span class="stDivider"></span></div>
      <figcaption class="row"><b>${v(m)}</b>
      <input id="stBlend" type="range" min="0" max="100" step="1" value="50" aria-label="${esc(tr("Slide"))}">
      <b>${v(other)}</b></figcaption>${hint(tr("SlideHint"))}</figure>`;
  }
  function versions(row, compare) {
    const chosen = run.selected[row.id];
    const list = Object.keys(run.materials).filter((ref) => meta(ref).origin === row.id && ref !== chosen).reverse();
    if (!list.length) return "";
    const ref = list.includes(compare) ? compare : "";
    const stale = ref && Object.entries(meta(ref).uses).some(([step,id]) =>
      run.selected[step] !== id || run.pendingApproval[step]);
    const wasRestricted = ref && denied(ref);
    return `<section class="stVersions"><h4>${esc(tr("Versions"))}</h4>
      <div class="stVersionList" role="group" aria-label="${esc(tr("Compare"))}">
        ${list.map((k) => button("stCompare", version(k)+" · "+known(k),"","",
          tag(k)+` aria-pressed="${k === ref}"`)).join("")}</div>
      ${ref ? `<div class="stCompare"><div class="row"><strong>${esc(tr("Compare")+" · "+version(ref))}</strong>
        <span class="sp"></span>${button("stCompare",l("close"),"close","","data-id=''")}</div>
        ${historyLine(ref)}${chosen ? pair(chosen,ref) : content(ref)}
        ${references(meta(ref).uses) ? hint(tr("InputsUsed")+" · "+references(meta(ref).uses)) : ""}
        ${stale ? warn(tr("EarlierInputs")) : wasRestricted ? warn(tr("Private")) :
          canChange && (chosen || row.id===run.step) ? button("stSelectVersion",tr("PickVersion"),"check","subButton",tag(ref)) : ""}
        ${access(ref)}</div>` : ""}</section>`;
  }
  function access(ref) {
    if (run.state === "stopped" || run.trial) return "";
    return button("stAccess",tr(meta(ref).restricted ? "Permit":"Restrict"),"","stAccess",tag(ref));
  }
  function result(row, compare) {
    const ref = run.selected[row.id];
    if (!ref) return versions(row, compare);
    const m = meta(ref), reason = denied(ref);
    const title = [typeName(m.type),version(ref),tr("Chosen")].join(" · ");
    const recipients = run.plan.steps.filter((s) => s.enabled && s.needs.includes(row.id));
    const who = recipients.map((r) => r.name+" ("+(dest(run.recipients[r.id]) || tr(r.mode))+")");
    const edit = canChange && !reason;
    const comparing = compare && ref !== compare && meta(compare)?.origin === row.id;
    return `<div class="stResult"><div class="row wrap"><span class="stLabel">${esc(title)}</span>
      <span class="sp"></span>${!binary(m.type)?button("stCopyValue",l("copy"),"copy","",tag(ref)):""}</div>
      ${historyLine(ref)}
      ${reason ? warn(tr("Private")+" · "+name(meta(reason).origin)+" "+version(reason)) : ""}
      ${!comparing ? content(ref,true) : ""}
      ${m.based ? hint(tr("BasedOn")+" "+version(m.based)) : ""}
      ${who.length && !comparing ? hint(tr("Recipients")+" · "+who.join(", ")) : ""}
      <div class="row wrap stChanges">
        ${edit ? button("stReplace",tr("Replace"),"compose","subButton",tag(ref)) : ""}
        ${access(ref)}</div>${versions(row,compare)}</div>`;
  }
  function impacts(ref) {
    const list = ref ? affected(ref) : [];
    return (list.length ? warn(tr("Invalidates")+" · "+list.join(", ")) : hint(tr("Preserve"))) +
      (run.state === "sending" ? warn(tr("InTransit")) : "");
  }
  function inputs(row) {
    const ref = run.selected[row.id];
    const refs = ref ? meta(ref).uses : Object.fromEntries((row.needs || []).map((n) => [n,run.selected[n]]));
    const visible = Object.entries(refs).filter(([,v]) => v);
    const decision = row.mode === "manual" && run.state === "waiting" && run.step === row.id;
    return visible.length ? `<div class="stMaterialList"><span class="stLabel">${esc(tr("InputsUsed"))}</span>
      ${visible.map(([source,id]) => {
        const m = meta(id);
        const item = [name(source),v(m),typeName(m.type),measures(m)].join(" · ");
        const pick = decision && m.type === row.type && !denied(id);
        return `<details${pick && visible.length <= 3 ? " open":""}><summary>${esc(item)}</summary>
          ${hint(known(id))}${content(id)}
          <div class="row wrap">${pick ? button("stUsePicked",tr("PickVersion"),"check","subButton",tag(id)) : ""}
          ${button("stRunStep",tr("AtSource"),"go","",tag(source))}</div></details>`;
      }).join("")}</div>` : "";
  }
  function log(row) {
    const events = (run.changes || []).filter((c) => c.origin === row.id).slice().reverse();
    return events.length ? `<details class="stLog"><summary>${esc(tr("HistoryLog"))} · ${number(events.length)}</summary>
      ${events.map((c)=>`<div class="stTry">${icon("timeline")}<time>${esc(date(c.at,true))}</time>
        <b>${esc(tr("Log_"+c.action))} ${version(c.ref)}</b>
        ${c.invalidated.length ? hint(tr("Invalidated")+" · "+c.invalidated.map((r) =>
          name(meta(r).origin)+" "+version(r)).join(", ")) : ""}</div>`).join("")}</details>` : "";
  }
  return { log, impacts, result, inputs, references };
}
