import { l, language, number, count, date, catalog } from "./locale.js";
import {
  $,
  $$,
  actions,
  api,
  area,
  box,
  brand,
  button,
  close,
  confirm,
  copy,
  datum,
  describe,
  dialog,
  esc,
  feedback,
  field,
  hint,
  hooks,
  ib,
  icon,
  leaf,
  requestFor,
  state,
  statusIcon,
  toast,
  uid,
  warn,
} from "./widgets.js";
import { taskFolders } from "./directories.js";
import { membersButton, opinionRows } from "./routing.js";
import { apiBar } from "./api-models.js";
import { initiativeBar } from "./initiatives.js";
import { studioBar, studioTools } from "./studio.js";
import { teamActivity, roleSummary } from "./teams.js";
import { markdown } from "./markdown.js";
import { agentLabel, modeLabel, modelText, routeText, capabilities, reading } from "./settings.js";
import { planSummary, criteriaList } from "./plans.js";
import { connectDraft, fit } from "./drafts.js";

const reader = $("#reader"),
  flow = $("#flow");
const raw = (data) =>
  '<pre class="raw">' + esc(typeof data === "string" ? data : JSON.stringify(data, null, 2)) + "</pre>";
const head = (k) => "<h3>" + esc(l(k)) + "</h3>";
const historyCache = new Map();
const critical = new Set([
  "blocked",
  "question",
  "failed",
  "decision",
  "error",
  "reconcile",
  "unknown",
  "denied",
]);
const labels = {
  user: "user",
  write: "writeEvent",
  reconcile: "reconcileDone",
  check: "checks",
  review: "codeReview",
  format: "reviewFormat",
  error: "failed",
  allow: "allow",
  done: "finish",
  queued: "queued",
  plan: "plan",
};
const eventLabel = (event) =>
  l(labels[event.kind] || (Object.hasOwn(catalog, event.kind) ? event.kind : "systemEvent"));
const phaseOf = (event) =>
  ({
    restore: "restore",
    session: "session",
    check: "checks",
    review: "codeReview",
    verify: "checks",
    done: "finish",
    decision: "decisions",
    write: "writeEvent",
    allow: "allow",
    plan: "plan",
    control: "control",
    delivery: "delivery",
  })[event.kind] || "operation";
const stageName = (t, key) => t.plan.items.find((row) => row.id === key)?.title || l("stage");

function eventItem(e) {
  return (
    '<li data-n="' +
    e.n +
    '"><time title="' +
    esc(date(e.at, true)) +
    '">' +
    esc(date(e.at)) +
    "</time><div>" +
    '<span class="tiny">' +
    esc(eventLabel(e)) +
    " · #" +
    e.n +
    '</span><div class="break">' +
    esc(e.text) +
    "</div></div></li>"
  );
}
function user(text, at, n) {
  return (
    '<div class="user" data-n="' +
    n +
    '">' +
    esc(text) +
    '</div><div class="userTime metaTime">' +
    esc(date(at)) +
    "</div>"
  );
}
function run(events, t) {
  const first = events[0],
    last = events.at(-1),
    phases = [];
  for (const entry of events) {
    const type = phaseOf(entry);
    if (phases.at(-1)?.type !== type) phases.push({ type, items: [] });
    phases.at(-1).items.push(entry);
  }
  const mark = first.node ? stageName(t, first.node) : l("revision") + " " + number(first.rev || 1);
  return (
    '<details class="activity" data-n="' +
    first.n +
    '" data-key="g' +
    first.n +
    '"><summary>' +
    icon("layers", "first") +
    '<span class="first">' +
    esc(l("actions")) +
    "</span><span>·</span><span>" +
    esc(count(events.length, "actions")) +
    '</span><span class="skim cut">· ' +
    esc(mark) +
    '</span><span class="sp"></span><span class="tiny">' +
    esc(date(last.at)) +
    "</span>" +
    icon("go", "turnIt") +
    "</summary>" +
    phases
      .map(
        (phase) =>
          '<details class="phase" data-key="s' +
          phase.items[0].n +
          '"><summary>' +
          icon("go") +
          esc(l(phase.type)) +
          '<span class="sp"></span><span class="tiny">' +
          number(phase.items.length) +
          "</span></summary><ul>" +
          phase.items.map(eventItem).join("") +
          "</ul></details>",
      )
      .join("") +
    "</details>"
  );
}
function timeline(t, events) {
  const out = [];
  let group = [],
    bot = false,
    rev = null,
    node = null;
  function flush() {
    if (group.length) out.push(run(group, t));
    group = [];
  }
  function byline(event) {
    if (bot) return;
    const label = t.exerciseKind ? l("example") : t.route === "manual" ? "Stolz AI" : agentLabel(t);
    out.push(
      '<div class="row byline">' +
        brand +
        esc(label) +
        '<span class="metaTime">' +
        esc(date(event.at)) +
        "</span>" +
        '<span class="sp"></span>' +
        (event.node
          ? button("stage", stageName(t, event.node), "layers", "cut", "data-id=" + event.node)
          : "") +
        "</div>",
    );
    bot = true;
  }
  for (const e of events) {
    if (rev !== e.rev || node !== e.node || e.kind === "user") {
      flush();
      bot = false;
      node = e.node;
      rev = e.rev;
    }
    if (e.kind === "user") {
      out.push(user(e.text, e.at, e.n));
      continue;
    }
    byline(e);
    const currentHold = e.kind === "blocked" && t.reviewStep?.state === "held" &&
      e.text === t.reason && e.rev === t.revision;
    if (critical.has(e.kind) && !currentHold) {
      flush();
      out.push(
        '<div class="eventNotice ' +
          (e.kind === "decision" ? "" : "issue") +
          '" data-n="' +
          e.n +
          '"><div class="row eve">' +
          icon(e.kind === "question" ? "question" : e.kind === "decision" ? "done" : "alert") +
          esc(eventLabel(e)) +
          '<span class="sp"></span><span class="metaTime">' +
          esc(date(e.at)) +
          "</span></div>" +
          '<div class="break">' +
          esc(e.text) +
          "</div></div>",
      );
    } else group.push(e);
  }
  flush();
  return out.join("");
}
export function mergePage(page, { reset = false, older = false } = {}) {
  if (!page) return;
  state.totalEvents = page.total;
  const list = new Map((reset ? [] : state.history).map((e) => [e.n, e]));
  for (const e of page.items) list.set(e.n, e);
  state.history = [...list.values()].sort((a, b) => a.n - b.n);
  if (reset || older) state.before = page.more;
  if (!older) state.after = !reset && page.more;
}
// Bookmark a visible selection by stable event or report, never by global DOM order.
function selectionMark() {
  const sel = window.getSelection();
  if (!sel || sel.isCollapsed) return;
  function point(node, offset) {
    if (!flow.contains(node)) return;
    const owner = (node.nodeType === 1 ? node : node.parentElement).closest(
      "li[data-n],.eventNotice,.user,#report,#raw",
    );
    if (!owner) return;
    const path = [];
    let next = node;
    while (next !== owner) {
      path.unshift([...next.parentNode.childNodes].indexOf(next));
      next = next.parentNode;
    }
    return { path, offset, id: owner.id, n: owner.dataset.n };
  }
  return {
    from: point(sel.anchorNode, sel.anchorOffset),
    to: point(sel.focusNode, sel.focusOffset),
    text: sel.toString(),
  };
}
function restoreSelection(mark) {
  if (!mark?.from || !mark.to) return;
  function point({ path, offset, n, id }) {
    let el = id
      ? document.getElementById(id)
      : flow.querySelector(':is(li,.eventNotice,.user)[data-n="' + n + '"]');
    for (const i of path) el = el?.childNodes[i];
    return [el, offset];
  }
  const sel = window.getSelection();
  try {
    sel.setBaseAndExtent(...point(mark.from), ...point(mark.to));
    if (sel.toString() !== mark.text) sel.removeAllRanges();
  } catch {}
}
function position() {
  const top = reader.getBoundingClientRect().top;
  const anchor = [...flow.children].find(
    (el) => el.hasAttribute("data-n") && el.getBoundingClientRect().bottom >= top,
  );
  const el = document.activeElement,
    focus = el?.closest("details[data-key]");
  return {
    mark: selectionMark(),
    scroll: reader.scrollTop,
    bottom: reader.scrollHeight - reader.scrollTop - reader.clientHeight < 62,
    n: anchor?.dataset.n,
    delta: anchor ? anchor.getBoundingClientRect().top - top : 0,
    open: new Set($$("#flow details[open]").map((d) => d.dataset.key)),
    focus: focus?.dataset.key,
  };
}
function reposition(view, pin = false) {
  for (const el of $$("#flow details")) el.open = !!view.open?.has(el.dataset.key);
  if (view.focus)
    flow.querySelector('details[data-key="' + view.focus + '"] summary')?.focus({ preventScroll: true });
  if (view.bottom && !pin) reader.scrollTop = reader.scrollHeight;
  else {
    const found = view.n ? flow.querySelector('[data-n="' + view.n + '"]') : null;
    const main = found?.closest(".activity") || found;
    if (main)
      reader.scrollTop += main.getBoundingClientRect().top - reader.getBoundingClientRect().top - view.delta;
    else reader.scrollTop = view.scroll || 0;
  }
  restoreSelection(view.mark);
  showJump();
}
export function savePosition() {
  if (state.current) historyCache.set(state.current.id, position());
}
export function showJump() {
  $("#jumpLatest").hidden =
    !state.current || reader.scrollHeight - reader.scrollTop - reader.clientHeight < 70;
}
reader.addEventListener("scroll", showJump, { passive: true });
$("#jumpLatest").onclick = () => {
  reader.scrollTop = reader.scrollHeight;
  showJump();
};
const reviewStates = {
  ready: "reviewReady", sending: "reviewSending", returned: "reviewReturned",
  accepted: "reviewAccepted", held: "reviewHeld", manual: "reviewManual",
};
function reviewTitle(step) {
  return [step.recipient?.label, l("reviewRound") + " " + number(step.round), l(reviewStates[step.state]),
    step.model?.id].filter(Boolean).join(" · ");
}
function reviewRound(step, names) {
  const finding = (f) =>
    '<section class="reviewFinding"><strong>' + esc(f.path + ":" + f.line) +
    "</strong>" + datum(l("reviewCondition"), f.condition === "technical" ? l("reviewTechnical") : names?.[f.condition] || f.condition) +
    datum(l("reviewProblem"), f.problem) + datum(l("reviewExpected"), f.expected) +
    "</section>";
  return "<h3>" + esc(reviewTitle(step)) + "</h3>" +
    (step.model ? datum(l("applied"), modelText(step.model)) : "") +
    (step.manual ? datum(l("owner"), step.manual.note) : "") +
    (step.reviewers ? opinionRows(step, finding) : (step.output?.findings || []).map(finding).join(""));
}
function checkTitle(value) {
  if (language() === "ru") return value;
  const keys = ["reviewCheckChat", "reviewCheckBase", "reviewCheckDirect", "reviewCheckSpec", "reviewCheckReport",
    "reviewCheckRequired", "reviewCheckOwner"];
  const key = keys.find((k) => value === catalog[k][0]);
  if (key) return l(key);
  const suffix = " · " + catalog.reviewCheckCode[0];
  const prefix = catalog.reviewCheckRule[0] + " · ";
  if (value.endsWith(suffix)) return value.slice(0, -suffix.length) + " · " + l("reviewCheckCode");
  if (value.startsWith(prefix)) return l("reviewCheckRule") + " · " + value.slice(prefix.length);
  return value;
}
function reviewContent(step, choices = "") {
  return reviewRound(step, step.conditions) +
    (step.state === "held" ?
      warn(step.conflict ? l("opinionConflict") : language() === "ru" ? step.reason : l(step.messageKey)) +
      (step.complete === false ? hint(l("opinionIncomplete")) : step.conflict ? "" : hint(l("reviewRecovery"))) : "") +
    choices +
    (step.reviewers ? "<details><summary>" + esc(l("opinionDetails")) + "</summary>" +
      datum(l("opinionVersion"), step.version) + datum(l("snapshot"), step.snapshot) + "</details>"
      : datum(l("snapshot"), step.snapshot)) +
    (step.paths.length ? datum(l("reviewScope"), step.paths.join(", ")) : warn(l("reviewIncomplete"))) +
    datum(l("checks"), step.checks.map(checkTitle).join(" · ")) +
    (step.attempts.length ? "<details><summary>" + esc(l("reviewEarlier")) + "</summary>" +
      [...step.attempts].reverse().map((attempt) => reviewRound(attempt, step.conditions)).join("") +
      "</details>" : "");
}
function reviewCard(t) {
  const step = t.reviewStep;
  if (!step || t.state === "cancelled") return "";
  const summary = step.output?.findings?.[0];
  return '<section class="reviewCard"><div class="row wrap">' +
    button("reviewInfo", l("codeReview") + " · " + reviewTitle(step),
      ({held: "alert", accepted: "check", manual: "check", returned: "restore"})[step.state] || "context",
      "linkLine") +
    "</div>" +
    (summary ? '<div class="reviewExcerpt">' +
      esc(summary.path + ":" + summary.line + " · " + summary.problem) + "</div>" : "") +
    (step.state === "held" ? hint(l(step.conflict ? "opinionConflict" :
      step.complete === false ? "opinionIncomplete" : "reviewRecovery")) : "") + "</section>";
}
actions.reviewInfo = () => {
  const t = state.current;
  if (!t?.reviewStep) throw Error(l("error_stale"));
  const step = t.reviewStep;
  const choose = step.canReturn && !t.queue.length && !t.uncertain && ["paused","blocked"].includes(t.state);
  const items = choose ? headingChoices(step) : "";
  dialog(l("codeReview"), reviewContent(step, items) + hint(l("reviewRoleHelp")),
    button("dismiss",l("back")) +
    (step.state === "held" && step.complete && !t.uncertain && !t.queue.length
      ? button("reviewManually", l("reviewManually"), "check", "subButton") : "") +
    (choose ? button("reviewReturn", l("reviewReturn"), "restore", "mainButton") : ""), "codeReview");
  actions.reviewReturn = () => {
    const note = $("#opinionNote").value.trim();
    const findings = $$("#dialogText [data-finding]:checked").map((el) => Number(el.dataset.finding));
    if (!findings.length || !note || note.length > 1500) throw Error(l("opinionNeedNote"));
    return control(t, "reviewReturn", { expected: step.id, text: { note, findings } });
  };
};
function headingChoices(step) {
  return "<h3>" + esc(l("opinionChoose")) + "</h3>" +
    step.output.findings.map((row, i) => box("opinionItem" + i,
      row.path + ":" + row.line + " · " + row.problem + " → " + row.expected,
      false, 'data-finding="' + i + '"')).join("") +
    field(l("opinionReason"), area("opinionNote", "", "", 3));
}
actions.reviewManually = () => {
  const t = state.current, step = t?.reviewStep;
  if (step?.state !== "held") throw Error(l("error_stale"));
  confirm("reviewManually", l("reviewManualHelp"), () => {
    const text = $("#reviewNote").value.trim();
    if (!text || text.length > 1500) throw Error(l("error_input"));
    return control(t, "reviewManually", { expected: step.id, text });
  }, datum(l("project"), t.root) + reviewContent(step) +
    field(l("reviewCheckNote"), area("reviewNote", "", "", 4)));
};

function runControls(t, extra = false) {
  if (t.syncIntent) return button("markInspect", l("markInspect"), "alert", "mainButton");
  if (t.uncertain) return button("reconcile", l("reconcile"), "alert", "subButton");
  if (t.state === "cancelled" || t.released) return "";
  if (t.handoffWait && t.state === "paused") return button("focus", l("continue"), "compose", "subButton");
  if (t.acpUnavailable && t.state === "blocked") return button("useCli", l("useCli"), "play", "mainButton");
  if (t.plan.needsReview) return button("plan", l("planReview"), "layers", "mainButton");
  if (t.state === "planning") return button("bind", l("specBind"), "layers", "mainButton");
  if (t.question?.auto) return button("stopAuto", l("stopAuto"), "pause", "subButton");
  if (t.needsDirection && !t.queue.length) return "";
  if (t.question) return button("focus", l("answer"), "compose", "subButton");
  if (t.state === "review") {
    if (t.focus) return button("stage", l("confirmEvidence"), "check", "mainButton", "data-id=" + t.focus);
    if (!t.proofs.length || t.queue.length || t.stale) return "";
    const proof = t.proofs.at(-1);
    if (proof.conditions?.some((c) => c.method !== "owner" && !proof.criteria?.[c.id]))
      return button("rootChecks", l("remainingChecks"), "done", "mainButton");
    return button("accept", l("accept"), "check", "mainButton");
  }
  if (t.exerciseKind) return "";
  if (["running", "queued"].includes(t.state)) return button("pause", l("pause"), "pause", "subButton");
  if (["paused", "blocked"].includes(t.state)) {
    if (
      t.plan.needsReview ||
      (!t.focus && ["proposed", "draft"].includes(t.plan.status) && t.plan.items.length)
    ) {
      return button("plan", l("planReview"), "layers", "mainButton");
    }
    return (
      (t.reviewStep?.state === "held" && !t.queue.length
        ? t.reviewStep.reviewers ? button("reviewInfo", l("routeReviews"), "check", "mainButton")
          : button("reviewManually", l("reviewManually"), "check", "mainButton")
        : button("resume", l("resume"), "play", "mainButton")) +
      (extra && t.state === "blocked" ? button("refresh", l("refresh"), "restore") : "")
    );
  }
  if (t.state === "manual") return button("manual", l("manualStep"), "code", "subButton");
  return "";
}
function turnStatus(t, full = false) {
  const turn = t.turn;
  if (!turn) return "";
  const live = t.state === "running", held = t.state === "paused" || t.state === "blocked";
  const waiting = live && turn.slow;
  if (!full && !held && !waiting && !turn.resuming && !t.uncertain) return "";
  const title = [l("turn_" + turn.role), l("step") + " " + number(turn.step)];
  if (live || (!held && !["sending", "starting", "checking"].includes(turn.phase)))
    title.push(l("phase_" + turn.phase));
  const last = turn.last
    ? l("last_" + turn.last.kind) + " · " + l("step") + " " + number(turn.last.step)
    : l("turnNone");
  const budget = turn.remaining
    ? (language() === "ru" ? l("turnBudget") + " " : "") + count(turn.remaining, "recoveries")
    : l("turnSpent");
  let note = "";
  if (waiting) note = l(turn.phase === "starting" ? "turnDelay" : "turnWait");
  else if (turn.resuming && !held) note = l("turnResuming");
  else if (held && turn.checkOnly && !t.uncertain) note = l("turnCheckOnly");
  if (full)
    return datum(l(live ? "turnCurrent" : "turnStopped"), title.join(" · ")) +
      datum(l("turnPrevious"), last) + datum(l("turnLimit"), turn.limit);
  return '<div class="turnInfo break"><strong>' + esc(title.join(" · ")) +
    "</strong>" + (note ? "<div>" + esc(note) + "</div>" : "") +
    '<div class="tiny">' + esc(last + " · " + budget) + "</div></div>";
}
function notices(t) {
  const svc = state.services;
  let html = "";
  html += turnStatus(t);
  const key = t.connection?.id || "gigacode";
  if (t.route !== "manual" && (svc.connections?.find((c) => c.id === key)?.login ||
      (key === "gigacode" && svc.login))) {
    html += warn(key === "gigacode" ? l("login") : agentLabel(t) + " · " + l("signInCli")) +
      button("signed", l("signedIn"), "check", "subButton", "data-agent=" + esc(key));
  }
  if (t.stale) html += warn(l("staleResult") + (language() === "ru" ? " " + t.stale : ""));
  if (
    t.change &&
    !t.released &&
    !t.uncertain &&
    !t.syncIntent &&
    !t.exerciseKind &&
    t.stale &&
    t.state !== "cancelled" &&
    !svc.active[t.id]
  )
    html += button("coverage", l("rebind"), "layers", "subButton");
  if (t.syncIntent) html += warn(l("markLost"));
  else if (t.uncertain) html += warn(l(t.turn?.checkUnknown ? "turnCheckUnknown" :
    t.turn?.phase === "unknown" ? "turnUncertain" : "unknownResult"));
  else if (t.needsDirection && !t.queue.length) html += hint(l("turnNext"));
  else if (t.state === "planning") html += hint(l("specHelp")) + hint(l("specDraft"));
  else if (t.reason && !t.question && !["done", "cancelled", "running"].includes(t.state)) {
    const msg =
      language() === "en" && t.reviewStep?.messageKey ? l(t.reviewStep.messageKey) :
      language() === "ru"
        ? describe(t)
        : t.state === "paused"
          ? l("ownerPause")
          : t.plan.status === "proposed"
            ? l("planReview")
            : t.state === "review"
              ? l("reviewSummary")
              : describe(t);
    html += (t.state === "blocked" ? warn : hint)(msg);
  }
  if (t.waiting) html += hint(language() === "ru" ? t.waiting : l("waiting"));
  if (t.question?.background) html += Object.values(t.question.background).filter(Boolean).map(hint).join("");
  if (t.window?.notice && reading(t).percent)
    html +=
      '<div class="row wrap notice">' +
      icon("context") +
      esc(l("windowNotice")) +
      button("context", l("details")) +
      (t.change && t.route !== "steps" && !t.focus ? button("newStage", l("newStage")) : "") +
      "</div>";
  if (t.plan.items.length)
    html +=
      '<div class="row wrap stageLink">' +
      button("plan", planSummary(t), "layers", "subButton") +
      (t.focus ? button("stage", stageName(t, t.focus), "go", "cut", "data-id=" + t.focus) : "") +
      "</div>";
  const ctl = runControls(t);
  if (ctl && (!t.question || t.plan.needsReview)) html += '<div class="row runControls">' + ctl + "</div>";
  if (t.queue.length) {
    html +=
      hint(l("queueHelp")) +
      t.queue
        .map(
          (q) =>
            '<div class="queuedMessage"><div class="break">' +
            esc(q.text) +
            '</div><div class="row">' +
            icon("tick") +
            esc([q.node ? stageName(t, q.node) : l("root"), l(q.state)].join(" · ")) +
            '<span class="sp"></span>' +
            (q.state === "queued"
              ? button("withdraw", l("withdraw"), "", "", 'data-token="' + esc(q.token) + '"')
              : "") +
            "</div></div>",
        )
        .join("");
  }
  return html;
}
function resultTools(t) {
  const n = Object.keys(t.modified).length,
    c = t.proofs.reduce((sum, p) => sum + (p.checks?.length || 0), 0);
  return (
    '<div class="md" id="report"></div><pre class="raw" id="raw" hidden></pre><div class="reportTools">' +
    button("copyResult", l("copy"), "copy") +
    button("source", l("source"), "code", "", "id=srcToggle") +
    studioTools(t) +
    '<span class="sp"></span>' +
    (n ? button("diff", count(n, "files"), "file") : "") +
    (c ? button("proofs", count(c, "checks"), "done") : "") +
    '<button data-act="fromSelection" id="extract" hidden>' +
    icon("plus") +
    esc(l("selection")) +
    "</button></div>"
  );
}
function sourceMode(raw) {
  state.raw = raw;
  $("#raw").hidden = !raw;
  $("#report").hidden = raw;
  $("#srcToggle").innerHTML = icon(raw ? "doc" : "code") + esc(l(raw ? "render" : "source"));
  $("#srcToggle").setAttribute("aria-pressed", String(raw));
}
export function drawTools() {
  const t = state.current;
  if (!t) return;
  $("#profile").innerHTML = icon("sliders") + '<span class="cut">' + esc(routeText(t)) + "</span>";
  $("#profile").title = l("routeInfo");
  membersButton();
  const x = reading(t);
  $("#ctx").title = x.title;
  $("#ctx").innerHTML = icon("context") + "<span>" + esc(l("context")) + "</span> " + esc(x.percent || "");
  $("#ctx").setAttribute("aria-label", l("window") + " · " + x.title + (x.percent ? " " + x.percent : ""));
}

export async function renderTask({ switching = false, pin = false } = {}) {
  const t = state.current;
  if (!t) return;
  const view = switching ? historyCache.get(t.id) || { bottom: true } : position();
  document.body.classList.remove("new");
  $("#pageTitle").textContent = t.rootGoal.split("\n")[0];
  $("#pageTitle").title = t.rootGoal;
  $("#currentState").innerHTML =
    statusIcon(t) + '<span class="topStatusText">' + esc(l(t.stale ? "stale" : t.state)) + "</span>";
  $("#currentState").classList.toggle(
    "attention",
    !!t.question || ["blocked", "review", "planning"].includes(t.state),
  );
  $("#currentState").title = l("control");
  const history = state.history;
  const prior = history.some((x) => x.kind === "user" && x.text === t.rootGoal);
  flow.innerHTML =
    (t.exerciseKind ? '<div class="demoTip">' + icon("info") + esc(l("demoNote")) + "</div>" : "") +
    (t.legacy ? hint(l("historyGap")) : "") +
    (state.before
      ? '<div class="row archiveBar">' +
        button(
          "earlier",
          l("earlier") + " · " + number(Math.max(0, state.totalEvents - history.length)),
          "restore",
        ) +
        "</div>"
      : "") +
    (prior || state.before ? "" : user(t.rootGoal, t.created, "0")) +
    timeline(t, history) +
    (state.after ? button("later", l("loadChanges"), "down", "subButton") : "") +
    (t.result && ["ready", "sending", "held", "returned"].includes(t.reviewStep?.state)
      ? hint(l("reviewDraft")) : "") +
    (t.result ? resultTools(t) : "") +
    initiativeBar(t) +
    studioBar(t) +
    apiBar(t) +
    teamActivity(t) +
    reviewCard(t) +
    (t.revision > 1 ? button("results", l("earlierResults"), "archive", "historyLink") : "") +
    '<div class="notices" role="status">' +
    notices(t) +
    "</div>";
  if (t.result) {
    markdown($("#report"), t.result);
    $("#raw").textContent = t.result;
    sourceMode(!!state.raw);
  }
  const readonly = t.released || t.exerciseKind || t.state === "cancelled";
  $("#composer").hidden = !!readonly;
  $("#footHint").innerHTML = readonly
    ? esc(l("readOnly"))
    : (t.focus
        ? button("switchTarget", l(state.toRoot ? "targetStage" : "sendRoot"), "layers")
        : t.route === "auto"
          ? icon("alert") + esc(l("trustedWarning"))
          : t.feature
            ? icon("branch") + esc(t.feature.branch)
            : t.state === "running" && t.route !== "manual"
              ? esc(l("externalLogin"))
              : t.change
                ? icon("layers") + esc(t.change)
                : esc(l(t.withoutSpec ? "specFree" : "specWait"))) +
      '<span class="sp"></span>' +
      button("plan", l("stages"), "layers", "stageEntry");
  drawTools();
  await connectDraft();
  if (state.current === t) reposition(view, pin);
}
actions.focus = () => {
  close();
  $("#entry").focus();
};
actions.switchTarget = () => hooks.target(!state.toRoot);
actions.copyResult = () => copy(state.current.result);
actions.source = () => sourceMode(!state.raw);
actions.earlier = async () => {
  const id = state.view,
    page = await api("history", { id, before: state.history[0].n });
  if (state.view !== id) return;
  mergePage(page, { older: true });
  await renderTask({ pin: true });
};
actions.later = async () => {
  const id = state.view,
    page = await api("history", { id, after: state.history.at(-1).n });
  if (state.view !== id) return;
  mergePage(page);
  await renderTask();
};
document.addEventListener("selectionchange", () => {
  const extract = $("#extract"),
    t = state.current;
  if (!extract || !t) return;
  const s = window.getSelection();
  extract.hidden =
    !t.change ||
    t.route === "steps" ||
    !!t.released ||
    !!t.exerciseKind ||
    t.state === "cancelled" ||
    s.isCollapsed ||
    !flow.contains(s.anchorNode) ||
    !flow.contains(s.focusNode) ||
    !s.toString().trim();
});
document.addEventListener("mousedown", (e) => {
  if (e.target.closest("#extract, [data-act=studioUse], [data-act=apiCompose], [data-act=teamDocument]")) e.preventDefault();
});

function memory(p) {
  const list = (rows) =>
    [...rows]
      .reverse()
      .map((v) => '<div class="observation">' + datum(l("step") + " " + v.step, v.text) + "</div>")
      .join("");
  return (
    datum(l("revision"), p.revision) +
    datum(l("snapshot"), p.epoch) +
    datum(l("observed"), p.observed) +
    (p.lastError ? datum(l("lastError"), p.lastError.text) : "") +
    (p.lastCheck ? datum(l("lastCheck"), p.lastCheck.text) : "") +
    list(p.events) +
    (p.previous?.events?.length
      ? "<details><summary>" + esc(l("past")) + "</summary>" + list(p.previous.events) + "</details>"
      : "")
  );
}
function decisions(t) {
  const log = t.decisionLog || [];
  const retire = (i, root = false) => {
    const replacement = (root ? t.rootWithdrawn : t.withdrawnDecisions)?.[i];
    if (replacement) return datum(l("withdrawn"), replacement);
    return !t.queue.length &&
      !t.syncIntent &&
      !t.uncertain &&
      !t.released &&
      !t.exerciseKind &&
      !state.services.active[t.id] &&
      !["queued", "cancelled", "running"].includes(t.state)
      ? button(
          "withdrawDecision",
          l("withdrawDecision"),
          "restore",
          "linkLine",
          'data-root="' + (root ? "1" : "0") + '" data-index="' + i + '"',
        )
      : "";
  };
  actions.withdrawDecision = (el) => {
    const i = +el.dataset.index,
      root = el.dataset.root === "1",
      decision = (root ? t.rootDecisions : t.decisions)[i];
    confirm(
      "withdrawDecision",
      l("withdrawNotice"),
      async () => {
        await api("withdraw-decision", {
          ...requestFor(t),
          index: i,
          decision,
          node: root ? "" : t.focus || "",
          reason: $("#withdrawWhy").value,
        });
        close();
        await hooks.refresh(true);
      },
      hint(decision) + field(l("revocationReason"), area("withdrawWhy")),
    );
  };
  const sources = (item) =>
    Object.entries(item.sources || {})
      .map(([id, name]) => {
        const meta = item.materials?.[id] || {},
          cited = item.cited?.includes(id);
        return (
          '<div class="sourceLine">' +
          datum(l(cited ? "cited" : "shared"), name) +
          (meta.limited ? warn(l("part")) : "") +
          (Object.keys(meta).length ? raw(meta) : "") +
          "</div>"
        );
      })
      .join("");
  return (
    (t.focus && t.rootDecisions.length
      ? head("root") + t.rootDecisions.map((value, i) => hint(value) + retire(i, true)).join("")
      : "") +
    t.decisions
      .map((answer, i) => {
        const item = log.find((e) => e.decision === i && !e.withdrawn);
        return (
          '<section class="workRow"><strong>' +
          esc(
            item ? l("decisionRole") + " · " + l("revision") + " " + item.rev : l("decision") + " " + (i + 1),
          ) +
          '</strong><div class="break">' +
          esc(answer) +
          "</div>" +
          retire(i) +
          (item
            ? "<details open><summary>" +
              esc(l("sources")) +
              " · " +
              Object.keys(item.sources || {}).length +
              "</summary>" +
              sources(item) +
              "</details>"
            : "") +
          "</section>"
        );
      })
      .reverse()
      .join("") +
    log
      .filter((x) => x.withdrawn)
      .map((x) => datum(l("withdrawn"), x.question))
      .join("")
  );
}
function diff(t) {
  return (
    (t.feature
      ? datum(l("branch"), t.feature.branch) +
        datum(l("base"), t.feature.base + " · " + t.feature.sha) +
        (!t.released ? button("checkIndex", l("checkIndex"), "done", "linkLine") : "") +
        hint(l("noPublish"))
      : "") +
    Object.keys(t.modified)
      .map((k) => datum(l("files"), k === "@note" ? t.note : k))
      .join("") +
    [...(t.diffs || [])]
      .reverse()
      .map(
        (d) =>
          "<h3>" +
          esc(d.path === "@note" ? leaf(t.note) : d.path) +
          '</h3><pre class="diff">' +
          d.diff
            .split("\n")
            .map(
              (x) =>
                '<span class="' +
                (x.startsWith("+") ? "add" : x.startsWith("-") ? "del" : "") +
                '">' +
                esc(x) +
                "</span>",
            )
            .join("\n") +
          "</pre>",
      )
      .join("")
  );
}
function proofs(items) {
  return items
    .map(
      (p) =>
        datum(l("snapshot"), p.snapshot) +
        (p.review ? reviewRound(p.review) : "") +
        p.checks.map((text) => '<p class="row proofEntry">' + icon("check") + esc(checkTitle(text)) + "</p>").join("") +
        criteriaList(state.current, p),
    )
    .join("");
}
function route(t) {
  const role = (key) =>
    head(key) +
    datum(l("selected"), modelText(t.models?.[key])) +
    datum(l("applied"), t.appliedModels?.[key] ? modelText(t.appliedModels[key]) : l("appliedUnknown"));
  return (
    datum(l("route"), modeLabel(t)) +
    datum(l("mode"), l(t.mode)) +
    (t.route === "auto" ? warn(l("scopeAuto")) : "") +
    datum(l("session"), t.sessionHint ? t.sessionHint + "…" : l("noSession")) +
    (t.team ? roleSummary(t.team, t) : t.route === "manual"
      ? hint(l("noAgent"))
      : role("primary") +
        datum(l("by"), l(t.answerBy === "agent" ? "delegate" : "myself")) +
        (t.answerBy === "agent" ? role("delegate") : "")) +
    (!t.team && t.reviewer?.enabled
      ? head("codeReview") + datum(l("selected"), modelText(t.reviewer.model)) +
        datum(l("applied"), t.appliedModels?.reviewer ? modelText(t.appliedModels.reviewer) : l("appliedUnknown")) +
        datum(l("reviewRounds"), t.reviewer.rounds) + hint(l("reviewRoleHelp")) : "") +
    datum(l("preferences"), t.preferences.map((k) => l(k + "Pref")).join(", ") || l("none")) +
    datum(l("libraries"), Object.values(t.libraries || {}).join(", ") || l("none")) +
    button("context", l("window"), "context", "linkLine") +
    head("optionalFeatures") +
    capabilities(t)
  );
}
function about(t) {
  const terminal = ["done", "cancelled"].includes(t.state);
  return (
    datum(l("liveTask"), l(t.state)) +
    (t.reason ? datum(l("original"), t.reason) : "") +
    '<div class="row wrap">' +
    runControls(t, true) +
    "</div>" +
    (t.focus ? datum(l("activeStage"), t.goal) : "") +
    datum(l("project"), t.feature?.source || t.root) +
    taskFolders(t) +
    (t.feature ? datum(l("workingTree"), t.root) + datum(l("branch"), t.feature.branch) : "") +
    datum(l("revision"), t.revision) +
    datum(l("step"), t.steps + " / " + state.services.limit) +
    datum(l("resets"), t.restarts + " / " + state.services.maxRestarts) +
    turnStatus(t, true) +
    datum("OpenSpec", t.change || l(t.withoutSpec ? "specFree" : "notLinked")) +
    '<div class="row wrap">' +
    (t.change ? button("coverage", l("bindings"), "layers") : "") +
    (!t.exerciseKind ? button("plan", l("stages"), "layers") : "") +
    (!t.exerciseKind && ["paused", "blocked", "manual"].includes(t.state) && !t.focus && !t.uncertain
      ? button("bind", l("specBind"), "restore")
      : "") +
    "</div>" +
    datum(l("write"), t.write.join(", ") || l("readonly")) +
    datum(l("skills"), Object.keys(t.skills).join(", ") || l("none")) +
    datum(l("testRule"), t.check || l("notSet")) +
    datum(l("requirements"), t.required.join(" · ") || l("none")) +
    button("results", l("earlierResults"), "archive", "linkLine") +
    (!state.services.disabled.includes("drafts")
      ? button("earlierDrafts", l("earlierDrafts"), "compose", "linkLine")
      : "") +
    '<hr><div class="row wrap">' +
    (terminal && t.feature && !t.released
      ? button("releaseTree", l("releaseTree"), "branch", "subButton") : "") +
    (!terminal ? button("cancel", l("cancel"), "close", "subButton") : "") +
    button("removeTask", l("removeTask"), "trash", "danger", 'data-id="' + esc(t.id) + '"') +
    "</div>"
  );
}
export function details(tab = "control") {
  const t = state.current;
  if (!t) return;
  const tabs = ["control", "sessionInfo", "diff", "proofs", "decisions", "memory", "actions"];
  const pages = {
    control: () => about(t),
    sessionInfo: () => route(t),
    memory: () => memory(t.progress),
    decisions: () => decisions(t),
    diff: () => diff(t),
    proofs: () => proofs(t.proofs),
    actions: () => '<div id="transcript"></div>',
  };
  dialog(
    l("details"),
    '<div class="subtabs">' +
      tabs.map((k) => button("taskTab", l(k), "", tab === k ? "selected" : "", "data-tab=" + k)).join("") +
      "</div>" +
      (pages[tab]() || hint(l("noData"))),
    button("dismiss", l("close")),
    "details",
  );
  if (tab === "actions") historyViewer(t, "", true).catch(feedback);
  actions.taskTab = (el) => details(el.dataset.tab);
  actions.checkIndex = async () => {
    const result = await api("check-index", { id: t.id });
    dialog(l("checkIndex"), hint(l("noPublish")) + raw(result), button("diff", l("back")));
  };
  // Destructive commands always capture the revision the user saw.
  for (const key of ["accept", "cancel", "releaseTree", "refresh", "reconcile"]) {
    actions["dialog-" + key] = () => askControl(t, key);
    const el = $('#dialogText button[data-act="' + key + '"]');
    if (el) el.dataset.act = "dialog-" + key;
  }
}
actions.diff = () => details("diff");
actions.proofs = () => details("proofs");

async function historyViewer(t, node, all = false) {
  if (!all)
    dialog(
      l("stageHistory"),
      '<div id="transcript"></div>',
      button("stage", l("back"), "back", "", "data-id=" + node),
    );
  const body = $("#transcript");
  body.innerHTML = hint(l("loading"));
  let before;
  const rows = [];
  const load = async () => {
    const page = await api("history", { id: t.id, before });
    if (!body.isConnected) return;
    before = page.items[0]?.n;
    rows.push(...page.items.filter((e) => all || e.node === node).reverse());
    body.innerHTML =
      datum(l("activityCount"), number(page.total)) +
      '<ol class="timeline">' +
      rows.map(eventItem).join("") +
      "</ol>" +
      (page.more ? button("moreHistory", l("moreHistory"), "restore") : "");
  };
  actions.moreHistory = load;
  await load();
}
hooks.transcript = historyViewer;
actions.results = async () => {
  const t = state.current;
  dialog(
    l("earlierResults"),
    hint(l("oldProof")) + '<div id="previous"></div>',
    button("dismiss", l("close")),
  );
  const target = $("#previous");
  let before;
  async function load() {
    const page = await api("results", { id: t.id, before });
    if (!target.isConnected) return;
    $("[data-act=olderResults]")?.remove();
    if (!page.items.length) target.innerHTML = hint(l("noData"));
    for (const entry of page.items) {
      before = entry.n;
      const item = document.createElement("details");
      item.innerHTML =
        "<summary>" +
        esc(
          [
            l("revision") + " " + entry.rev,
            date(entry.at, true),
            entry.node ? stageName(t, entry.node) : l("root"),
          ].join(" · "),
        ) +
        '</summary><div class="md"></div><details><summary>' +
        esc(l("source")) +
        "</summary>" +
        raw(entry.text) +
        "</details>" +
        datum(l("fileCount"), entry.modified.join(", ") || l("none")) +
        (entry.review && !entry.proofs.some((proof) => proof.review) ? reviewRound(entry.review) : "") +
        proofs(entry.proofs) +
        (entry.decisions?.length ? head("decisions") + entry.decisions.map(hint).join("") : "") +
        (entry.memory
          ? "<details><summary>" + esc(l("memory")) + "</summary>" + memory(entry.memory) + "</details>"
          : "");
      markdown(item.querySelector(".md"), entry.text);
      target.append(item);
    }
    if (page.more) target.insertAdjacentHTML("beforeend", button("olderResults", l("more"), "restore"));
  }
  actions.olderResults = load;
  await load();
};
async function control(t, op, extra = {}) {
  await api("control", { ...requestFor(t), op, ...extra });
  close();
  await hooks.refresh(true);
}
function askControl(t, op) {
  const guard = op === "accept" ? t.proofs.at(-1)?.snapshot : t.generation;
  const extra =
    datum(l("project"), t.root) +
    datum(l("prompt"), t.rootGoal) +
    (op === "accept"
      ? proofs(t.proofs) + (t.proofs.at(-1)?.conditions?.length ? hint(l("manualConditions")) : "")
      : "") +
    (op === "reconcile" ? field(l("explain"), area("explain")) : "");
  confirm(
    op,
    l(op === "reconcile" ? "unknownResult" : op === "releaseTree" ? "releaseHelp" : op + "Help"),
    () => control(t, op, { expected: guard, text: $("#explain")?.value || "" }),
    extra,
  );
}
for (const op of ["accept", "cancel", "releaseTree", "refresh", "reconcile"])
  actions[op] = () => askControl(state.current, op);
actions.useCli = () => {
  const t = state.current;
  confirm(
    "useCli",
    l("useCliHint"),
    () => control(t, "useCli", { expected: t.generation }),
    datum(l("project"), t.root),
  );
};
actions.pause = () => control(state.current, "pause");
actions.stopAuto = actions.pause;
actions.resume = () => control(state.current, "resume");
actions.withdraw = async (el) => {
  const t = state.current,
    q = t.queue.find((item) => item.token === el.dataset.token);
  if (!q) throw Error(l("error_stale"));
  await api("withdraw", { ...requestFor(t), node: q.node, token: q.token });
  await hooks.refresh(true);
};
actions.manual = () => {
  const t = state.current;
  dialog(
    l("manualStep"),
    hint(l("manualHint")) +
      field(l("operation"), area("command", '{"op":"list"}', "", 6)) +
      '<pre class="raw" id="reply" hidden></pre>',
    button("dismiss", l("close")) +
      button("manualContext", l("showContext")) +
      button("perform", l("perform"), "play", "mainButton"),
  );
  const invoke = async (perform) => {
    let action;
    if (perform) {
      try {
        action = JSON.parse($("#command").value);
      } catch {
        throw Error(l("error_input"));
      }
    }
    const result = await api(perform ? "manual" : "context", { ...requestFor(t), action });
    const reply = $("#reply");
    if (reply) {
      reply.hidden = false;
      reply.textContent = result.context || JSON.stringify(result.result, null, 2);
      feedback(null);
    }
    await hooks.refresh(true);
    if (reply && state.current?.state !== "manual") close();
  };
  actions.manualContext = () => invoke(false);
  actions.perform = () => invoke(true);
};
