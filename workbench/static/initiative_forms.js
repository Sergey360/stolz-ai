// Initiative editor and read-only previews. All project and model text goes through esc().
import { l, available, date } from "./locale.js";
import {
  $, $$, area, box, button, datum, esc, field, hint, ib, icon, input, lines, select, uid, warn,
} from "./widgets.js";

export const tr = (key) => l("in" + key);
export const status = (key) =>
  available("in_" + key) ? tr("_" + key) : available(key) ? l(key) : tr("_alert");
export const attr = (id) => 'data-id="' + esc(id) + '"';
export const gap = '<span class="sp"></span>';
export const tone = (s) => '<span class="iniTone">' + esc(s) + "</span>";
export const heading = (s) => "<h3>" + esc(s) + "</h3>";
export const note = (s) => '<div class="iniNote">' + esc(s) + "</div>";
export const wrap = (s) => '<div class="iniRow">' + s + "</div>";
export const main = (act, k, symbol = "arrow", extra = "") => button(act, tr(k), symbol, "mainButton", extra);
export const sub = (act, k, symbol = "", extra = "") => button(act, tr(k), symbol, "subButton", extra);
export const details = (label, body, open = false) =>
  `<details class="iniMore"${open ? " open" : ""}><summary>${esc(label)}</summary>${body}</details>`;
const tag = (s) => '<span class="iniTag">' + esc(s) + "</span>";
const quiet = (s) => '<span class="small">' + esc(s) + "</span>";
const uniq = (items) => [...new Set(items)];
const map = { outcome: "Outcome", why: "Why", ready: "Ready", verify: "Verify", sources: "Sources" };
const name = (items, id) => items.find((r) => r.id === id)?.title || tr("ImpactMissing");
const selection = (d) => d.items.filter((r) => r.selected).length + " / " + d.items.length;
const list = (items) => items.map((s) => "<li>" + esc(s) + "</li>").join("");
export const bullets = (items) => '<ul class="iniList">' + list(items) + "</ul>";
export const rowBy = (d, key) => d.items.find((r) => r.id === key);
const model = (m) => typeof m === "string" ? m : [m?.id, m?.effort].filter(Boolean).join(" · ");
export const destination = (v) => {
  if (!v) return "—";
  if (v.route === "manual") return l("manual");
  const route = v.route && (v.route === "auto" || !v.name) ? l(v.route) : "";
  return uniq([v.team, route, v.name || v.label, v.target || v.recipient, model(v.model)].filter(Boolean)).join(" · ");
};
export const profile = (v) =>
  [v.id === "default" ? tr("Default") : "", v.route === "manual" ? tr("Manual") : v.name, model(v.model)]
    .filter(Boolean).join(" · ");
export const issue = (code, nodes = [], items = []) => {
  const links = nodes.map((k) => name(items, k));
  return [status(code), links.join(code === "cycle" ? " → " : " · ")].filter(Boolean).join(" ");
};

export function meter(g) {
  if (!g.total) return tag(status(g.state));
  const value = g.count + " / " + g.total;
  return `<span class="iniMeter" title="${esc(tr("Progress"))}">
    <progress value="${g.count}" max="${g.total}" aria-label="${esc(tr("Progress"))}">${value}</progress>
    <strong>${value}</strong></span>`;
}
export function catalog(project, projects, groups) {
  const opts = projects.map((p) => [p.key, [p.name, p.suffix].filter(Boolean).join(" · ")]);
  return `<div class="iniGallery"><div class="iniProject">
    ${field(l("project"), select("iniProject", opts, project.key))}
    ${main("inNew", "New", "plus")}</div><div class="small iniPath">${esc(project.root)}</div>
    ${groups.length ? groups.map((g) =>
      `<button type="button" class="iniCard" data-act="inOpen" ${attr(g.id)}>
         <span class="iniStamp">${icon(g.verdict === "passed" ? "check" : g.state === "draft" ? "compose" : "layers")}</span>
         <span class="iniCardTitle"><strong>${esc(g.goal)}</strong>
         ${quiet([status(g.state), date(g.changed)].join(" · "))}</span>
         ${meter(g)}${icon("go")}</button>`).join("") :
      `<div class="iniBlank">${icon("layers")}${heading(tr("Empty"))}${hint(tr("Intro"))}</div>`}
  </div>`;
}
export function blank() {
  return {
    id: uid(), task: "", title: "", outcome: "", why: "", ready: "", verify: "", sources: "",
    required: true, selected: true, after: [], mode: "analysis", executor: "default",
    write: [], skills: [], note: "", check: "", change: "",
  };
}

function itemState(g, r) {
  if (!r) return "";
  if (r.active) return status("running");
  if (r.unclear) return tr("Calls");
  if (r.status === "accepted") return status("accepted");
  if (r.missing.length) {
    const names = r.missing.map((id) => name(g.plan.items, id));
    return tr("After") + " · " + names.join(" · ");
  }
  if (r.reason === "permission") return tr("Grant");
  if (["removed", "review", "cancelled", "done"].includes(r.state) && r.reason !== "ready")
    return status(r.state === "done" ? r.status : r.state);
  return status(r.reason || r.state || g.state);
}
export function outline(g, d, current, edit = false) {
  const issues = new Set(g.issue?.nodes || []);
  const rows = new Map((g.rows || []).map((r) => [r.id, r]));
  const goal = edit ? tr("Goal") : tr("Whole");
  const entry = (key, badge, title, info, cls) =>
    `<button type="button" data-act="inFocus" ${attr(key)} class="iniNode ${cls}"
      aria-pressed="${key === current}">
       <span class="iniPoint">${badge}</span>
       <span class="iniCardTitle"><strong>${esc(title)}</strong>${info ? quiet(info) : ""}</span></button>`;
  const nodes = d.items.map((row, i) => {
    const s = rows.get(row.id);
    const ok = !edit && s?.status === "accepted";
    const flags = [row.required ? tr("Required") : tr("Optional")];
    if (edit && row.after.length) flags.push(tr("After") + " · " + row.after.length);
    const info = edit ? flags.join(" · ") : itemState(g, s);
    const cls = edit && !row.selected ? "isOff" : edit && issues.has(row.id) ? "isIssue" :
      ok ? "isOk" : s?.active ? "isLive" : "";
    return entry(row.id, ok ? icon("check") : i + 1, row.title || tr("Untitled"), info, cls);
  }).join("");
  return `<nav class="iniSide" aria-label="${esc(tr("Parts"))}">
    ${entry("", icon("layers"), goal, edit ? "" : tr("Version") + " " + g.version, "isGoal")}
    <div class="iniRow iniColHead">${esc(tr("Parts"))}${gap}${edit ? quiet(selection(d)) : meter(g)}</div>
    <div class="iniTrail">${nodes}</div>
    ${edit ? sub("inAdd", "Add", "plus") : ""}
  </nav>`;
}
export function goalForm(d, cfg) {
  const available = cfg.planners.length > 0;
  return `<div class="iniGoalForm">
    ${field(tr("Goal"), area("inGoal", d.goal, tr("GoalHint")))}
    ${hint(tr("GoalHelp"))}
    ${field(tr("Decisions"), area("inDecisions", d.decisions, "", 2))}
    ${field(tr("Criteria"), area("inChecks", d.checks.join("\n"), tr("CriteriaHint")))}
    ${wrap(sub("inAdd", "Add", "plus") + button("inOne", tr("One"), "compose", "", 'title="' + esc(tr("OneHint")) + '"'))}
    ${available ? details(tr("PlanWith"), field(tr("Planner"), select("inPlanner",
      cfg.planners.map((x) => [x.id, profile(x)]), cfg.planners[0].id)) +
      hint(tr("Assist")) + sub("inRequest", "Preview", "send")) : ""}
    ${d.items.length > 1 ? hint(tr("MergeHint")) : ""}
  </div>`;
}
const normalize = (s) => (s || "").toLowerCase().replace(/[^\p{L}\d]+/gu, " ").trim();
function match(s, t) {
  const a = normalize(s), b = normalize(t);
  return a.length >= 5 && (b.includes(a) || (b.length >= 5 && a.includes(b)));
}
export function similar(row, items) {
  return items.filter((r) => r.id !== row.task && (match(row.title, r.goal) || match(row.outcome, r.goal)));
}

function permissions(r, cfg) {
  const options = cfg.executors.map((x) => [x.id, profile(x)]);
  if (!options.some(([k]) => k === r.executor)) options.push([r.executor, status("recipient")]);
  const modes = ["analysis", "document", "code"];
  if ((cfg.auto && r.executor === "default") || r.mode === "agent") modes.push("agent");
  const controls = field(tr("Agent"), select("inExecutor", options, r.executor)) +
    field(tr("Route"), select("inMode", modes, r.mode));
  const scope = (r.mode === "code" ? field(tr("Files"), area("inWrite", r.write.join("\n"), "", 2)) : "") +
    (r.mode === "document" ? field(tr("Note"), input("inNote", r.note)) : "");
  return `<div class="iniPair">${controls}</div>${scope}${details(tr("Extra"),
    field(tr("Change"), input("inChange", r.change)) + hint(tr("ChangeHint")) +
    field(tr("Skills"), area("inSkills", r.skills.join("\n"), "", 2)) +
    field(tr("Check"), input("inCheck", r.check)), !!(r.change || r.skills.length || r.check))}`;
}
function dependencies(row, d) {
  const ids = uniq([...d.items.map((r) => r.id), ...row.after]).filter((id) => id !== row.id);
  if (!ids.length) return "";
  return '<fieldset class="iniDeps"><legend>' + esc(tr("After")) + "</legend>" +
    ids.map((id) => {
      const other = rowBy(d, id);
      return box("inDep-" + id, other ? (other.title || tr("Untitled")) : tr("Lost"), row.after.includes(id),
        'data-dep="' + esc(id) + '" ' + (!other || !other.selected ? 'class="iniLost"' : ""));
    }).join("") + "</fieldset>";
}

export function itemForm(d, row, cfg, bound) {
  const index = d.items.indexOf(row);
  const cur = cfg.existing.find((r) => r.id === row.task);
  const free = cfg.existing.map((r) => [r.id, r.goal + " · " + status(r.state)]);
  if (row.task && !cur && !bound) free.unshift([row.task, status("owner")]);
  const assignment = bound ? hint(tr("ByTask")) :
    free.length ? details(tr("Existing"), hint(tr("ExistingHelp")) +
      field(tr("Existing"), select("inExisting", [["", tr("None")], ...free], row.task)), !!row.task) : "";
  const matches = !bound && similar(row, cfg.existing);
  return `<div class="iniRow iniLine">
    ${bound ? "" : box("inSelected", tr("Selection"), row.selected)}
    ${box("inRequired", tr("Required"), row.required)}
    ${gap}
    ${ib("inEarlier", tr("Earlier"), "arrow", index ? "" : "disabled")}
    ${ib("inLater", tr("Later"), "down", index + 1 === d.items.length ? "disabled" : "")}
    ${!bound && d.items.length > 1 ? sub("inMerge", "Merge", "layers") : ""}
    ${bound ? "" : ib("inDrop", tr("Exclude"), "trash")}
  </div>
  ${field(tr("Part"), input("inPart", row.title, "", 'maxlength="120"'))}
  <div id="iniSimilar">${matches?.length ? hint(tr("Same") + " · " + matches[0].goal) : ""}</div>
  ${field(tr("Outcome"), area("inOutcome", row.outcome, "", 2))}
  ${field(tr("Why"), area("inWhy", row.why, "", 2))}
  <div class="iniPair">
    ${field(tr("Ready"), area("inReady", row.ready, "", 2))}
    ${field(tr("Verify"), area("inVerify", row.verify, "", 2))}
  </div>
  ${field(tr("Sources"), area("inSources", row.sources, tr("SourcesHint"), 2))}
  ${dependencies(row, d)}
  ${assignment}
  ${row.task ? (cur ? datum(tr("Agent"), destination(cur.executor)) : "") : permissions(row, cfg)}`;
}

export function collect(d, row) {
  if ($("#inGoal")) {
    d.goal = $("#inGoal").value;
    d.checks = lines("#inChecks");
    d.decisions = $("#inDecisions").value;
  }
  if (!row || !$("#inPart")) return;
  row.title = $("#inPart").value;
  for (const [k, key] of Object.entries(map)) row[k] = $("#in" + key).value;
  row.required = $("#inRequired").checked;
  row.selected = $("#inSelected")?.checked ?? true;
  row.after = $$("#dialogText [data-dep]:checked").map((el) => el.dataset.dep);
  if ($("#inExisting")) row.task = $("#inExisting").value;
  if (!$("#inMode")) return;
  row.executor = $("#inExecutor").value;
  row.mode = $("#inMode").value;
  if (row.executor !== "default" && row.mode === "agent") row.mode = "analysis";
  row.write = row.mode === "code" && $("#inWrite") ? lines("#inWrite") : [];
  row.note = row.mode === "document" && $("#inNote") ? $("#inNote").value : "";
  row.change = $("#inChange").value.trim();
  row.skills = lines("#inSkills");
  row.check = $("#inCheck").value.trim();
}

export function merge(d, source, target) {
  for (const k of Object.keys(map))
    target[k] = uniq([target[k], source[k]].filter(Boolean)).join("\n");
  target.required ||= source.required;
  target.selected ||= source.selected;
  target.after = uniq([...target.after, ...source.after].filter((k) => ![source.id, target.id].includes(k)));
  d.items = d.items.filter((r) => r !== source);
  for (const row of d.items) row.after = uniq(row.after.map((k) => k === source.id ? target.id : k));
}

export function permissionsPreview(preview, d) {
  return preview.rows.map((r, i) => {
    const row = rowBy(d, r.id);
    return `<section class="iniGroup">${heading((i + 1) + ". " + r.title)}
      ${hint(row.outcome)}
      ${datum(tr("Agent"), destination(r.recipient))}
      ${datum(tr("Route"), [l(r.mode), r.recipient.route === "cli" ? tr("CLI") : l(r.recipient.route)].join(" · "))}
      ${datum(tr("Existing"), r.task || tr("None"))}
      ${r.write.length ? datum(tr("Files"), r.write.join("\n")) : ""}
      ${r.note ? datum(l("note"), r.note) : ""}
      ${r.change ? datum("OpenSpec", r.change) : ""}
      ${r.mandatory ? warn(tr("Spec")) : ""}
      ${r.skills.length ? datum(l("skills"), r.skills.join(" · ")) : ""}
      ${r.check ? datum(tr("Check"), r.check) : ""}
      ${datum(l("reviewer"), l(r.reviewer ? "reviewOn" : "reviewOff"))}
      ${datum(tr("AnswerBy"), l(r.answerBy === "user" ? "user" : "delegate"))}
      ${row.after.length ? datum(tr("After"), row.after.map((k) => name(d.items, k)).join(" · ")) : ""}
      ${details(tr("ShowAll"), describe(row))}
    </section>`;
  }).join("");
}
export const describe = (r) => Object.entries(map)
  .map(([k, key]) => r[k] ? datum(tr(key), r[k]) : "").join("");

export function summary(g) {
  const d = g.plan;
  const first = g.state === "paused" && !g.rows.some((r) => r.active) && g.rows.find((r) => r.reason === "ready");
  const previous = g.review ? details(tr("LastCheck") + " · " + date(g.review.at),
    g.review.decisions.map((r, i) =>
      datum(g.review.basis.checks[i], status(r.ok ? "accepted" : "failed") + " · " + r.note)).join(""),
    ["changed", "failed"].includes(g.verdict)) : "";
  const remaining = g.pending.map((id) => {
    const r = g.rows.find((row) => row.id === id);
    return `<button type="button" class="iniJump" data-act="inFocus" ${attr(id)}>
      ${icon("focus")}<span>${esc(name(d.items, id))}</span>${gap}${quiet(itemState(g, r))}${icon("go")}</button>`;
  }).join("");
  return `${g.verdict === "passed" ? "" : tone(status(g.verdict))}${heading(d.goal)}
    ${d.decisions ? note(d.decisions) : ""}
    ${heading(tr("Criteria"))}${bullets(d.checks)}
    ${first ? datum(tr("Next"), name(d.items, first.id)) : ""}
    ${remaining ? heading(tr("ReviewNeeded")) + remaining :
      !g.total ? warn(status("empty")) :
        g.verdict === "open" ? hint(tr("AcceptedNow")) : ""}
    ${previous}
    ${g.state === "retiring" ? warn(status("retiring")) :
      wrap(sub("inEdit", "Edit", "compose", g.state !== "paused" ? "disabled" : "") +
        button("inImpact", tr("Delete"), "trash", "danger", g.state === "paused" ? "" : "disabled"))}`;
}

export function progressRow(g, row) {
  const s = g.rows.find((s) => s.id === row.id);
  const items = g.plan.items, active = g.state === "running", retiring = g.state === "retiring";
  const deps = row.after.map((dep) => {
    const item = g.rows.find((v) => v.id === dep);
    if (!item) return warn(tr("Lost"));
    const text = s.missing.includes(dep) ? status(item.status) : tr("Version") + " " + item.approved;
    return `<button type="button" class="iniJump" data-act="inFocus" ${attr(dep)}>
      ${icon("layers")}<span>${esc(name(items, dep))}</span>${gap}${quiet(text)}${icon("go")}</button>`;
  }).join("");
  const versions = s.versions.map((v) => sub("inOutput", "Version", "doc", attr(v.ref))
    .replace("</button>", " " + v.version + " · " + esc(date(v.changed)) + "</button>")).join("");
  const why = s.reason === "paused" ? tr("Resume") : status(s.reason);
  const actionable = s.state !== "removed" && !retiring;
  return `${wrap(tone(itemState(g, s)) + tag(tr(row.required ? "Required" : "Optional")) + gap +
      (s.state !== "removed" ? sub("inDiscuss", "Discuss", "go", attr(row.task)) : ""))}
    ${heading(row.title)}${note(row.outcome)}
    ${s.recipient ? datum(tr("Agent"), destination(s.recipient)) : ""}
    ${details(tr("ShowAll"), describe(row), false)}
    ${why !== itemState(g, s) ? hint(why) : ""}
    ${deps ? heading(tr("After")) + deps : ""}
    ${s.evidence ? datum(tr("Proof"), s.evidence) : ""}
    ${s.files.length ? bullets(s.files) : ""}
    ${versions ? details(tr("Previous"), wrap(versions)) : ""}
    ${wrap(
      (s.unclear && !s.active && !active ? sub("inCalls", "Calls", "alert") : "") +
      (actionable && deps && !s.missing.length && !s.active ? sub("inGrant", "Grant", "send") : "") +
      (s.permitted ? button("inRevoke", tr("Disable"), "close", "danger") : "") +
      (actionable && s.state === "done" && !s.missing.length && !s.active ?
        main("inAccept", s.approved ? "AcceptAgain" : "Accept", "check") : "") +
      (!retiring && !active && s.reason === "ready" ? sub("inStart", "StartAt", "play") : ""))}
    ${!retiring ? wrap(button("inImpact", tr("Exclude"), "close", "danger", attr(row.id))) : ""}`;
}

export function outcome(content) {
  const values = Object.entries(content.files || {});
  return heading(tr("Summary")) + note(content.summary) +
    values.map(([path, value]) => heading(path) + note(value)).join("") +
    (content.scenario ? heading([tr("Attachment"), content.scenario.name, content.scenario.type].join(" · ")) +
      note(content.scenario.text) : "");
}

export function handoff(card) {
  const data = card.payload;
  return hint(tr("Handoff")) + datum(tr("Recipients"), destination(card.recipient)) +
    heading(tr("Goal")) + note(data.goal) + (data.decisions ? note(data.decisions) : "") +
    heading(data.part.title) + describe(data.part) + heading(tr("Shared")) +
    data.materials.map((m) =>
      '<section class="iniGroup">' + tone(tr("Version") + " " + m.version) +
      heading(m.source) + outcome(m.content) + "</section>").join("");
}
export function archive(v) {
  return heading(v.plan.goal) + quiet(date(v.changed)) + note(v.plan.decisions) +
    bullets(v.plan.checks) + v.plan.items.map((row) => details(row.title,
      datum(tr("Existing"), row.task) + describe(row) +
      datum(tr("After"), row.after.map((id) => name(v.plan.items, id)).join(" · ")))).join("");
}
