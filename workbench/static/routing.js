// Per-task assignments live with the current draft. They never become service-wide defaults.
import { date, l } from "./locale.js";
import {
  $, actions, api, area, box, button, close, datum, dialog, esc, field, hint, hooks, icon,
  requestFor, select, setting, state, toast, uid, warn,
} from "./widgets.js";
import { useFolders } from "./directories.js";
import { selectionKit } from "./teams.js";

const cli = ["gigacode", "codex", "qwen"];
const text = ["chat", "messages", "responses"];
const heading = (s) => "<h3>" + esc(s) + "</h3>";
const option = (a) => [a.label || a.connection, a.model?.id || l("native"), a.model?.effort]
  .filter(Boolean).join(" · ");
const current = (t) => {
  const s = t || setting(), connection = t ? t.connection.id : s.connectionId || "gigacode";
  return {
    connection, label: state.services.connections.find((row) => row.id === connection)?.label || connection,
    model: structuredClone(s.models?.primary || {}), ...(s.agentProfile && { agentProfile: s.agentProfile }),
  };
};
const activeMode = () => setting().route === "auto" ? "agent" : state.mode;
const stamp = () => JSON.stringify([state.info?.key, state.info?.directoryRevision,
  useFolders(), state.conditions.feature, activeMode(), setting().route,
  setting().team, setting().reviewer, current(null)]);
const bound = (t) => !!(t && (t.focus || t.plan?.items?.length || t.initiative || t.released ||
  t.exerciseKind || t.state === "cancelled"));
const available = (t) => !bound(t) && (!t || ["paused", "blocked", "review", "done"].includes(t.state) &&
  !t.question && !t.uncertain && !t.queue?.length &&
  !["returned", "held", "sending", "ready"].includes(t.reviewStep?.state));
const asLine = (row) => [option(row), row.recipient || row.agentProfile?.recipient].filter(Boolean).join(" · ");
const count = (cfg) => (cfg?.reviews?.length || 0) + Number(!!cfg?.inherited);

export function membersButton() {
  const el = $("#members"), t = state.current, cfg = t?.routing || state.conditions.routePlan?.value;
  const route = t?.route || setting().route;
  el.hidden = state.services.disabled?.includes("teams") || (t
    ? t.exerciseKind || t.released || t.state === "cancelled" || route === "manual"
    : !state.info || !["cli", "auto"].includes(route) && !cfg);
  const extra = count(cfg) + Number(!!cfg?.fallback);
  el.title = l("routeMembers");
  el.setAttribute("aria-label", l("routeMembers"));
  el.classList.toggle("configured", !!extra);
  el.innerHTML = icon("layers") + "<span>" + esc(l("routeMembers")) + "</span>" +
    (extra ? "<b>" + extra + "</b>" : "");
}

export function routeRequest() {
  const plan = state.conditions.routePlan;
  if (!plan) return {};
  if (plan.stamp !== stamp()) throw Error(l("routeReviewAgain"));
  return { routing: plan.value, confirmRouting: true };
}

export function opinionRows(step, finding) {
  if (!step.reviewers) return "";
  return '<div class="opinionRows">' + step.reviewers.map((entry, i) => {
    const report = step.reports?.[i], verdict = report?.output?.decision;
    const label = verdict === "accept" ? "opinionYes" : verdict === "revise" ? "opinionFix"
      : report?.skipped === "revoked" ? "opinionRevoked" : report?.skipped === "invalid" ? "opinionInvalid" : report?.skipped ? "opinionSkip"
      : step.state === "held" ? "opinionMissing" : "opinionWait";
    const note = [entry.role.recipient, l(entry.required ? "opinionRequired" : "opinionOptional"),
      entry.endpoint || l("opinionUnknown"), entry.shared && l("opinionShared")].filter(Boolean).join(" · ");
    return '<section class="opinionRow ' + label + '"><div class="row wrap"><strong>' +
      esc((i + 1) + " · " + option(entry.role)) + '</strong><span class="sp"></span><b>' +
      esc(l(label)) + "</b></div>" + hint(note) +
      (report?.model ? datum(l("applied"), [report.model.id, report.model.effort].filter(Boolean).join(" · ") ||
        l("teamUnknown")) : "") +
      (report?.output?.findings || []).map(finding).join("") + "</section>";
  }).join("") + "</div>";
}

function history(t) {
  const rows = t?.routing?.changes;
  if (!rows?.length) return "";
  return '<details class="routeLog"><summary>' + esc(l("routeHistory")) + "</summary>" +
    [...rows].reverse().map((r) =>
      datum(date(r.at) + " · " + l(r.reason === "quota" ? "routeQuota" : "owner"),
        option(r.origin) + " → " + option(r.destination))).join("") + "</details>";
}

function preview(view) {
  const ctx = view.context;
  return '<div class="routePreview">' +
    (view.switching ? datum(l("routeBefore"), option(view.before)) : "") +
    datum(l("teamPrimary"), asLine(view.author)) +
    (view.route === "auto" ? warn(l("routeDirect")) :
      datum(l("write"), view.write.length ? view.write.join(", ") : l("readonly"))) +
    (view.note ? datum(l("note"), view.note) : "") +
    datum(l("routeRoots"), view.directories.join("\n")) +
    (view.change ? datum("OpenSpec", view.change) : "") +
    datum(l("routeRemaining"), view.remaining) +
    datum(l("routeAnswers"), l(view.answerBy === "agent" ? "routeDelegate" : "owner")) +
    (ctx ? heading(l("routePackage")) + hint(l("routeContext")) +
      datum(l("routeDecisions"), view.decisions) +
      (ctx.confirmed.length ? datum(l("routeChanges"), ctx.confirmed.join(", ")) : "") +
      (ctx.checks.length ? datum(l("checks"), ctx.checks.join(" · ")) : "") +
      (ctx.conditions.length ? datum(l("routeOutstanding"), ctx.conditions.join(" · ")) : "") +
      (ctx.previousResult ? '<blockquote>' + esc(ctx.previousResult) + "</blockquote>" : hint(l("routeExcluded"))) : "") +
    (view.fallback ? datum(l("routeFallback"), asLine(view.fallback)) + hint(l("routeBackupHelp")) : "") +
    (view.reviewPaths?.length ? datum(l("reviewScope"), view.reviewPaths.join(", ")) : "") +
    (view.inherited ? (view.firstReviewer ? datum(l("teamReviewer"), asLine(view.firstReviewer)) : "") +
      hint(l("opinionInherited")) : "") +
    view.reviewers.map((x) => datum(l(x.required ? "opinionRequired" : "opinionOptional"), asLine(x.role))).join("") +
    (view.reviewers.length ? hint(l("reviewRoleHelp")) : "") +
    (view.switching || view.reviewsChanged ? hint(l(view.switching ? "routeNext" : "routeRecheck")) : "") + "</div>";
}

actions.routeMembers = async (el) => {
  const task = state.current, draft = state.conditions, s = task || setting();
  const saved = task?.routing || draft.routePlan?.value || {};
  const initial = current(task), settingsStamp = task ? null : stamp();
  const title = l("routeMembers"), cancel = button("dismiss", l("back"));
  if (!available(task) || task && state.services.disabled?.includes("teams")) {
    dialog(title, datum(l("teamPrimary"), option(initial)) + hint(l("routeBusy")) + history(task),
      cancel + (task?.reviewStep ? button("reviewInfo", l("codeReview"), "check", "mainButton") : ""), "routing");
    return;
  }
  const { profiles, claude } = await api("api-profiles");
  if (state.current?.id !== task?.id || !task && state.conditions !== draft) return;
  const kit = selectionKit(profiles.filter((p) => text.includes(p.protocol)), claude);
  const members = structuredClone(saved.reviews || []);
  const inherited = saved.inherited ?? !!s.reviewer?.enabled;
  const common = { author: null, reserve: structuredClone(saved.fallback || null) };
  let direct = s.route === "auto", include = false, paths = "", distinct = !!saved.distinct;
  let rounds = saved.rounds || s.reviewer?.rounds || 3;
  const group = () => members.length + Number(inherited);
  const primary = () => common.author || initial;
  const workingMode = () => s.route === "auto" && !direct ? paths.trim() ? "code" : "analysis"
    : task?.mode || activeMode();
  const reviewable = () => ["code", "agent"].includes(workingMode());
  const allowedBackup = () => !direct && (task || s.route === "cli");
  const live = (x) => x.isConnected && $("#modal").open && $("#modal").dataset.kind === "routing";
  function chooser(id, item, reviewer = false) {
    const list = kit.items(!reviewer, reviewer ? "reviewer" : "primary")
      .filter(([key]) => reviewer ? true : cli.includes(key));
    if (item && !list.some(([key]) => key === kit.keyFor(item))) list.unshift([kit.keyFor(item), l("teamMissing")]);
    if (id !== "writer") list.unshift(["", l(id === "backup" ? "teamOff" : "choose")]);
    return field(l("routeConnection"), select(id + "Source", list, kit.keyFor(item))) +
      (item ? kit.controls(item, id, "routeLoad", 'data-slot="' + id + '"') : "");
  }
  function bind(id, item, update) {
    const source = $("#" + id + "Source");
    if (source) source.onchange = () => {
      const row = kit.create(source.value, state.services.limit);
      update(row);
      if (id === "writer" && row?.connection !== "gigacode") direct = false;
      render(id + "Source");
    };
    const model = $("#" + id + "Model"), effort = $("#" + id + "Effort");
    if (model) model.onchange = () => {
      item.model = model.value ? { id: model.value } : {};
      render(id + "Model");
    };
    if (effort) effort.onchange = () => {
      if (effort.value) item.model.effort = effort.value;
      else delete item.model.effort;
    };
  }
  function authorForm() {
    if (!task) return hint(l("routeNew"));
    const on = common.author;
    return box("switchAuthor", l("routeChange"), !!on) + (!on ? "" :
      chooser("writer", on) +
      (s.route === "auto" && on.connection === "gigacode" ?
        box("writerDirect", l("routeStayDirect"), direct) : "") +
      (s.route === "auto" ? direct ? warn(l("routeDirect")) :
        field(l("routePaths"), area("writerTargets", paths, l("relative"))) + hint(l("routeRead")) : "") +
      (task.result ? box("writerResult", l("routeInclude"), include) : "") + hint(l("routeContext")));
  }
  function opinionForm() {
    if (!reviewable() && !members.length) return hint(l("routeNoReview"));
    const added = members.map(({role, required}, i) =>
      '<section class="assignmentSlot">' +
      '<div class="row wrap"><strong>' + esc(l("teamReviewer") + " " + (i + 1 + Number(inherited))) +
      '</strong><span class="sp"></span>' + button("routeRemove", l("routeRemove"), "close", "linkLine",
        'data-index="' + i + '"') + "</div>" +
      chooser("op" + i, role, true) + box("op" + i + "Must", l("opinionRequired"), required) + "</section>"
    ).join("");
    return (inherited ? (saved.firstReviewer ? datum(l("teamReviewer"), asLine(saved.firstReviewer)) : "") +
      hint(l("opinionInherited")) : "") + added +
      (group() < 3 && reviewable() ? button("routeAdd", l("routeAdd"), "plus", "subButton") : "") +
      (group() ? hint(l("reviewRoleHelp")) : "") +
      (group() && !(s.team && inherited) ? field(l("reviewRounds"),
        select("routeRounds", [1,2,3,4,5].map((n) => [n,n]), rounds)) : "") +
      (group() >= 2 ? box("routeDistinct", l("opinionDistinct"), distinct) + hint(l("opinionIndependence")) : "");
  }
  function render(focus) {
    const scroll = $("#dialogText").scrollTop;
    const dest = $("#routeEdit");
    dest.innerHTML = '<section class="assignmentSlot">' +
      '<div class="routePerson">' + icon("compose") + "<div>" + hint(l("teamPrimary")) +
      "<strong>" + esc(option(initial)) + "</strong></div></div>" + authorForm() + "</section>" +
      (allowedBackup() || common.reserve ? heading(l("routeFallback")) +
        chooser("backup", common.reserve) + hint(l("routeBackupHelp")) : hint(l("routeBackupMode"))) +
      heading(l("routeReviews") + " · " + group() + "/3") + opinionForm() + history(task);
    const change = (id, fn) => { if ($("#" + id)) $("#" + id).onchange = (e) => fn(e.target); };
    change("switchAuthor", (e) => {
      common.author = e.checked ? structuredClone(initial) : null;
      direct = s.route === "auto";
      include = false;
      render("switchAuthor");
    });
    change("writerDirect", (e) => { direct = e.checked; render("writerDirect"); });
    change("writerResult", (e) => { include = e.checked; });
    const files = $("#writerTargets");
    if (files) files.oninput = () => {
      const was = reviewable(), start = files.selectionStart, end = files.selectionEnd;
      paths = files.value;
      if (was !== reviewable()) {
        render("writerTargets");
        $("#writerTargets").setSelectionRange(start, end);
      }
    };
    bind("writer", common.author, (role) => { common.author = role; });
    bind("backup", common.reserve, (role) => { common.reserve = role; });
    members.forEach((value, i) => {
      bind("op" + i, value.role, (role) => { value.role = role; });
      change("op" + i + "Must", (e) => { value.required = e.checked; });
    });
    change("routeDistinct", (e) => { distinct = e.checked; });
    change("routeRounds", (e) => { rounds = Number(e.value); });
    $("#dialogError").hidden = true;
    $("#dialogText").scrollTop = scroll;
    if (focus) $("#" + focus)?.focus({ preventScroll: true });
  }
  function edit() {
    dialog(title, '<div id="routeEdit"></div>', cancel +
      (!task && draft.routePlan ? button("routeReset", l("routeReset")) : "") +
      button("routePreview", l("routePreview"), "check", "mainButton"), "routing");
    render();
  }
  actions.routeAdd = () => {
    if (group() >= 3) return;
    members.push({ role: null, required: true });
    render("op" + (members.length - 1) + "Source");
    $("#op" + (members.length - 1) + "Source").scrollIntoView({ block: "nearest" });
  };
  actions.routeRemove = (target) => {
    members.splice(Number(target.dataset.index), 1);
    if (group() < 2) distinct = false;
    render();
  };
  actions.routeReset = () => {
    delete draft.routePlan;
    close();
    hooks.form();
  };
  actions.routeLoad = async (target) => {
    const id = target.dataset.slot;
    const slot = id === "writer" ? common.author : id === "backup" ? common.reserve :
      members[Number(id.slice(2))]?.role;
    if (!slot) return;
    target.textContent = l("loading");
    try {
      await kit.load(slot);
      if (live(target)) render(id + "Model");
    } finally { if (live(target)) target.textContent = l("teamCheck"); }
  };
  const stillHere = () => {
    if (task ? task.id !== state.current?.id : state.current || state.conditions !== draft ||
      stamp() !== settingsStamp) throw Error(l("routeReviewAgain"));
  };
  actions.routeEdit = edit;
  actions.routePreview = async (target) => {
    stillHere();
    if (common.author) kit.validate(common.author);
    if (!task && common.reserve && kit.keyFor(common.reserve) === kit.keyFor(initial) &&
        (common.reserve.model?.id || "") === (initial.model?.id || "") &&
        (common.reserve.model?.effort || "") === (initial.model?.effort || ""))
      throw Error(l("error_routeSame"));
    if (common.reserve) {
      if (!allowedBackup()) throw Error(l("routeBackupMode"));
      kit.validate(common.reserve);
    }
    if (members.length && (!reviewable() || !(inherited || members.some((x) => x.required))))
      throw Error(l("error_opinionRequired"));
    members.forEach(({role}) => {
      if (!role) throw Error(l("routePick"));
      kit.validate(role);
    });
    const options = { fallback: common.reserve, reviews: members, distinct: group() >= 2 && distinct, rounds };
    const choice = common.author ? { author: common.author, direct, includeResult: include,
      targets: !direct && s.route === "auto" ? paths.split(/\r?\n/).map(x => x.trim()).filter(Boolean) : [] } : {};
    const configured = !!(members.length || common.reserve || saved.reviews?.length || saved.fallback ||
      inherited && rounds !== s.reviewer?.rounds);
    if (!configured && !common.author) throw Error(l("routeNothing"));
    if (configured) choice.options = options;
    const data = task ? { ...requestFor(task), choice } : null;
    const view = task ? await api("handoff-preview", data) : {
      author: primary(), mode: activeMode(), route: s.route, write: activeMode() === "code" ? (draft.write || "").split(/\r?\n/).filter(Boolean) : [],
      note: activeMode() === "document" ? draft.note : draft.extraNote,
      directories: [state.info.root, ...(useFolders() ? (state.info.directories || []).map(x => x.path) : [])], remaining: state.services.limit, answerBy: s.answerBy,
      inherited, firstReviewer: inherited && (s.team?.roles?.reviewer ||
        { ...primary(), model: s.reviewer?.model !== "inherit" && s.reviewer?.model || primary().model }),
      ...options, reviewers: members,
    };
    if (!live(target)) return;
    stillHere();
    const savedData = task ? { ...data, seal: view.seal, request: uid() } : null;
    dialog(l("routeCheck"), preview(view) + box("allowRouting", l("routeConsent")),
      button("routeEdit", l("back")) + button("routeApply", l("save"), "check", "mainButton"), "routing");
    actions.routeApply = async (b) => {
      stillHere();
      if (!$("#allowRouting").checked) throw Error(l("routeConsent"));
      if (task) {
        await api("handoff-apply", savedData);
        if (live(b)) close();
        await hooks.refresh(true);
      } else {
        draft.routePlan = { stamp: settingsStamp, value: options };
        close();
        hooks.form();
      }
      toast(l("routeSaved"));
    };
  };
  edit();
};
