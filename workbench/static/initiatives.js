// A project-level controller. Nothing typed in a form is sent to a model on navigation or save.
import { l, date } from "./locale.js";
import {
  $, $$, actions, api, area, box, button, close, copy, datum, dialog, esc, feedback, field, hint, hooks,
  ib, icon, lines, select, state, toast, uid, warn,
} from "./widgets.js";
import {
  archive, attr, blank, bullets, catalog, collect, details, destination, gap, goalForm, handoff, heading,
  issue, itemForm, main, merge, note, outcome, outline, permissionsPreview, progressRow,
  rowBy, similar, status, sub, summary, tone, tr, wrap,
} from "./initiative_forms.js";

let project, cfg, group, draft, current = "", view = "", dirty = false, stamp = 0, pending = 0;
let confirm, back, approval, closedByOwner, timer, changes = 0, pendingSave, notes;
const captureNotes = () => {
  if ($("#iniEvidence")) return {
    evidence: $("#iniEvidence").value, summary: $("#iniText").value,
    files: lines("#iniFiles"), share: lines("#iniShare"), index: $("#iniAttachment")?.value,
  };
  if ($("#iniNote0")) return $$(".iniDetail textarea").map((el, i) => ({
    criterion: group.plan.checks[i], ok: $("#iniOK" + i).checked, note: el.value,
  }));
  return notes;
};
function trackNotes() {
  const panel = $(".iniDetail");
  panel.oninput = () => {
    change();
    notes = captureNotes();
  };
}
const modal = $("#modal");
const active = () => modal.open && modal.dataset.kind === "initiatives";
const currentRow = () => rowBy(draft || group.plan, current);
const backBtn = (key = "Back") => button("inBack", tr(key), "back");
const allBtn = () => button("inAll", tr("All"), "back");
const refreshBtn = () => ib("inReload", tr("Update"), "restore");
const presence = () => `<span id="iniSaved" role="status" class="small">${esc(dirty ? tr("Unsaved") :
  group.rev && group.draft ? tr("Saved") : tr("Draft"))}</span>`;
const locked = () => Boolean(pending && pending === stamp);
const change = () => {
  dirty = true;
  changes++;
  if ($("#iniSaved")) $("#iniSaved").textContent = tr("Unsaved");
};
function show(page, title, html, footer = "") {
  clearTimeout(timer);
  stamp++;
  pending = 0;
  view = page;
  modal.dataset.iniView = page;
  dialog(title, '<div id="iniLeave" hidden></div><div id="iniConflict" hidden></div>' + html, footer, "initiatives");
}
function notice(card, loss = false) {
  const panel = $("#iniConflict");
  const latest = card?.current;
  const ids = latest?.plan?.items.map((r) => r.title + " · " + r.task);
  if (!panel) return;
  panel.hidden = false;
  panel.innerHTML = warn(loss ? tr("SendError") : (draft || notes ? tr("Stale") : status("stale"))) +
    (ids?.length ? details(tr("OpenCurrent"), bullets(ids)) : "") +
    wrap((draft || notes ? sub("inCopy", "Copy", "copy") : "") + sub("inReload", "Retry", "restore"));
  $("#dialogText").scrollTop = 0;
}
async function request(op, body = {}, extra = {}) {
  const mark = stamp;
  if (locked() || pendingSave && pendingSave === draft) return null;
  const owner = draft;
  pending = mark;
  if (op === "save") pendingSave = owner;
  const edit = changes;
  const params = op === "list" ? {} : { id: group.id, rev: group.rev };
  try {
    const result = await api("initiative-" + op, { ...params, ...body });
    if (!active()) return null;
    // Structural edits can re-render the form while save is in flight. Advance the base
    // of that very same draft, but never overwrite an edit or a newly opened plan.
    if (op === "save" && owner === draft && !result.error && result.id === group.id) group = result;
    if (mark !== stamp) return null;
    if (edit !== changes && op !== "get") {
      feedback(tr("Unsaved"));
      return null;
    }
    if (result.error === "stale") {
      notice(result);
      return null;
    }
    if (result.error) {
      const rows = draft?.items || group?.plan?.items || [];
      if (extra.issue && result.nodes?.length && draft) {
        group.issue = { code: result.error, nodes: result.nodes };
        current = result.nodes.find((id) => rowBy(draft, id)) || "";
        editor();
      }
      feedback(issue(result.error, result.nodes, rows));
      return null;
    }
    return result;
  } catch (e) {
    if (active() && stamp === mark) {
      if (e.lost) notice(null, true);
      else feedback(e);
    }
    return null;
  } finally {
    if (pending === mark) pending = 0;
    if (op === "save" && pendingSave === owner) pendingSave = null;
  }
}
function form(key, html, footer, fn, fallback = render) {
  confirm = fn;
  back = fallback;
  show("detail", tr(key), '<div class="iniDetail">' + html + "</div>", backBtn() + gap + footer);
}
actions.inBack = () => !locked() && (notes && ($("#iniNote0") || $("#iniEvidence")) ? leave(back) : back?.());
actions.inConfirm = () => !locked() && confirm?.();
actions.inCopy = () => {
  if ($("#inGoal") || $("#inPart")) collect(draft, currentRow());
  return copy(JSON.stringify(draft || captureNotes(), null, 2));
};

function leave(fn) {
  if (!dirty) return fn();
  const panel = $("#iniLeave");
  if (!panel.hidden) return;
  closedByOwner = fn;
  panel.innerHTML = warn(tr("UnsavedLeave")) + wrap(
    sub("inCopy", "Copy", "copy") + button("inLeave", tr("Leave"), "close", "danger") +
    main("inStay", "Retain", "back"));
  panel.hidden = false;
  $("#dialogText").scrollTop = 0;
  $("#iniLeave [data-act=inStay]").focus();
}
actions.inStay = () => {
  $("#iniLeave").hidden = true;
  closedByOwner = null;
};
actions.inLeave = () => {
  dirty = false;
  notes = null;
  return closedByOwner();
};
modal.addEventListener("cancel", (e) => {
  if (active() && dirty) {
    e.preventDefault();
    leave(close);
  }
});
modal.addEventListener("click", (e) => {
  if (active() && dirty && e.target.closest("#dismiss")) {
    e.preventDefault();
    e.stopPropagation();
    leave(close);
  }
}, true);
modal.addEventListener("close", () => {
  if (modal.open || view === "") return;
  clearTimeout(timer);
  stamp++;
  view = "";
  dirty = false;
  group = draft = approval = pending = cfg = confirm = back = closedByOwner = notes = null;
  current = "";
  delete modal.dataset.iniView;
});
hooks.keepInitiative = () => active() && dirty;
hooks.initiativeRelabel = () => {
  if (!active()) return;
  if (dirty && notes) {
    // Preserve the text, invalidate a consent prompt in the previous language.
    notice();
    const action = $("#dialogFoot [data-act=inConfirm]");
    if (action) action.disabled = true;
    return;
  }
  if (dirty && draft) {
    if (view === "editor") collect(draft, currentRow());
    editor();
  } else close();
  toast(l("savedElsewhere"));
};

export function initiativeBar(t) {
  const item = t.initiative;
  if (!item) return "";
  return `<button type="button" class="stReceipt iniReceipt" data-act="initiatives" ${attr(item.id)}
    data-node="${esc(item.node)}" data-project="${esc(t.projectKey || state.selected?.projectKey)}">
    ${icon("layers")}<span class="stReceiptText"><strong class="cut">${esc(item.goal)}</strong>
    <small class="cut">${esc([tr("Title"), status(item.state), tr("QueueWaiting")].join(" · "))}</small></span>
    ${icon("go")}</button>`;
}

async function library(key, id, node = "") {
  const all = hooks.projects().filter((p) => !p.hidden || p.key === key);
  project = all.find((p) => p.key === key) || all[0];
  dirty = false;
  notes = null;
  current = "";
  group = draft = approval = null;
  if (!project) {
    show("list", tr("Name"), '<div class="iniGallery">' + hint(tr("Pick")) + "</div>",
      button("addProject", l("addProject"), "folderplus", "mainButton"));
    return;
  }
  show("list", tr("Name"), '<div class="iniGallery">' + hint(tr("BusyList")) + "</div>", refreshBtn());
  const data = await request("list", { root: project.root, project: project.key });
  if (!data) return;
  cfg = data;
  if (id) return open(id, node);
  show("list", tr("Name"), catalog(project, all, cfg.items));
  $("#iniProject").onchange = (e) => library(e.target.value).catch(feedback);
}

actions.initiatives = (el) => library(el.dataset.project || state.current?.projectKey ||
  (state.current && state.selected?.projectKey) || state.project?.key,
  el.dataset.id, el.dataset.node);
actions.inAll = () => leave(() => library(project.key));
actions.inOpen = (el) => open(el.dataset.id);
actions.inNew = () => {
  group = { id: uid(), rev: 0, state: "draft", version: 0, rows: [], plan: null };
  draft = { goal: "", decisions: "", checks: [], items: [] };
  current = "";
  editor();
  $("#inGoal").focus();
};
async function open(id, node = "") {
  group = { id };
  const incoming = await request("get");
  if (incoming) install(incoming, node);
}
function install(data, node = current) {
  group = data;
  notes = null;
  draft = data.draft ? structuredClone(data.draft) : null;
  dirty = false;
  current = node && rowBy(draft || data.plan, node) ? node : "";
  approval = null;
  render();
}
actions.inReload = () => leave(() => {
  if (!group || (!group.rev && !draft)) return library(project.key);
  return library(project.key, group.id, current);
});
function render() {
  if (group.planner) return plannerState();
  if (draft) return editor();
  progress();
}

function split(body, edit) {
  return `<div class="iniLayout">${outline(group, draft || group.plan, current, edit)}
    <div class="iniMain">${body}</div></div>`;
}
function stay(el) {
  if (el) $("#dialogText").scrollTop = el;
  const focus = $("#dialogText .iniNode[aria-pressed=true]");
  if (focus && (focus.parentElement.scrollHeight > focus.parentElement.clientHeight || focus.parentElement.scrollWidth > focus.parentElement.clientWidth))
    focus.scrollIntoView({ block: "nearest", inline: "nearest" });
}
function editor(scroll) {
  const row = currentRow(), bound = !!rowBy(group.plan || { items: [] }, current);
  const title = [tr(group.rev ? "Draft" : "New"), project.name].join(" · ");
  const message = group.issue && !dirty ? warn(issue(group.issue.code, group.issue.nodes, draft.items)) : "";
  const top = !row && group.rev ? wrap((group.plan ? sub("inDiscard", "Discard", "restore") : "") +
    button("inImpact", tr("Delete"), "trash", "danger")) : "";
  show("editor", title, split(message + (row ? itemForm(draft, row, cfg, bound) : goalForm(draft, cfg)) + top, true),
    allBtn() + presence() + gap + (group.rev ? refreshBtn() : "") +
    sub("inSave", "Save", "doc") + main("inReview", "ReviewPlan", "check"));
  stay(scroll);
  const body = $(".iniMain");
  body.oninput = (e) => {
    if (e.target.id === "inPlanner") return;
    change();
    if (row && ["inPart", "inOutcome"].includes(e.target.id)) {
      const title = $("#inPart").value;
      $(".iniSide [aria-pressed=true] strong").textContent = title || tr("Untitled");
      if (!bound) {
        const other = similar({ ...row, title, outcome: $("#inOutcome").value }, cfg.existing)[0];
        $("#iniSimilar").innerHTML = other ? hint(tr("Same") + " · " + other.goal) : "";
      }
    }
  };
  body.onchange = (e) => {
    if (!["inMode", "inExecutor", "inExisting", "inSelected", "inRequired"].includes(e.target.id)) return;
    const pos = $("#dialogText").scrollTop;
    collect(draft, row);
    editor(pos);
  };
}
actions.inFocus = (el) => {
  if (locked()) return;
  if (draft) collect(draft, currentRow());
  current = el.dataset.id;
  render();
  if (current && draft) $("#inPart")?.focus({ preventScroll: true });
};
actions.inEdit = async () => {
  const cfg2 = await request("list", { root: project.root, project: project.key });
  if (!cfg2) return;
  cfg = cfg2;
  draft = structuredClone(group.plan);
  current = "";
  editor();
};
actions.inAdd = () => {
  collect(draft, currentRow());
  if (draft.items.length >= 64) return feedback(tr("LimitInfo"));
  const row = blank();
  draft.items.push(row);
  current = row.id;
  change();
  editor();
  $("#inPart").focus({ preventScroll: true });
};
actions.inDrop = () => {
  const row = currentRow();
  collect(draft, row);
  if (rowBy(group.plan || { items: [] }, row.id)) return;
  draft.items.splice(draft.items.indexOf(row), 1);
  current = "";
  change();
  editor();
};
function move(delta) {
  collect(draft, currentRow());
  const index = draft.items.indexOf(currentRow());
  if (index + delta < 0 || index + delta >= draft.items.length) return;
  draft.items.splice(index + delta, 0, ...draft.items.splice(index, 1));
  change();
  editor();
}
actions.inEarlier = () => move(-1);
actions.inLater = () => move(1);
actions.inMerge = () => {
  const row = currentRow();
  collect(draft, row);
  const choices = draft.items.filter((r) => r !== row).map((r) => [r.id, r.title || tr("Untitled")]);
  form("Merge", hint(tr("MergeInfo")) + field(tr("Target"), select("iniMerge", choices, choices[0][0])),
    main("inConfirm", "Merge", "layers"), () => {
      const target = rowBy(draft, $("#iniMerge").value);
      merge(draft, row, target);
      current = target.id;
      change();
      editor();
      toast(tr("Merged"));
    });
};

async function save() {
  collect(draft, currentRow());
  if (!draft.goal.trim()) {
    current = "";
    editor();
    $("#inGoal").focus();
    feedback(tr("OneNotice"));
    return false;
  }
  if (group.rev && !dirty && group.draft) return true;
  const data = await request("save", { project: project.key, root: project.root, plan: draft });
  if (!data) return false;
  install(data);
  return true;
}
actions.inSave = async () => { if (await save()) toast(tr("Saved")); };
actions.inOne = async () => {
  collect(draft, currentRow());
  if (!draft.goal.trim()) return feedback(tr("OneNotice"));
  if (dirty && !(await save())) return;
  const prompt = [draft.goal, draft.decisions, draft.checks.join("\n")].filter(Boolean).join("\n\n");
  return hooks.oneTask(project, prompt);
};
async function perform(op, params = {}, node = current) {
  const data = await request(op, { confirmed: true, ...params });
  if (!data) return;
  if (data.removed) return library(project.key);
  install(data, node);
  if (["approve", "remove", "cancel-detach"].includes(op)) hooks.refresh(true).catch(feedback);
  return true;
}
actions.inDiscard = () => {
  collect(draft, currentRow());
  form("Discard", warn(tr("DiscardHint")), main("inConfirm", "Discard", "restore"),
    () => group.draft ? perform("discard") : install(group));
};
actions.inReview = async () => {
  if (!(await save())) return;
  const card = await request("preview", {}, { issue: true });
  if (!card) return;
  approval = { seal: card.seal, token: uid() };
  form("ApproveHeading", hint(tr("ApproveHint")) + datum(tr("Folder"), project.root) +
    permissionsPreview(card, draft) + (card.auto ? box("iniDirect", tr("Direct")) : ""),
    main("inConfirm", "Approve", "check", card.auto ? "disabled" : ""),
    () => perform("approve", { ...approval, direct: !!$("#iniDirect")?.checked }, ""));
  if (card.auto) $("#iniDirect").onchange = (e) => {
    $("#dialogFoot [data-act=inConfirm]").disabled = !e.target.checked;
  };
};
actions.inRequest = async () => {
  const executor = $("#inPlanner").value;
  if (!(await save())) return;
  const card = await request("planner-preview", { executor });
  if (!card) return;
  form("Request", hint(tr("Assist")) + datum(tr("Recipients"), destination(card.recipient)) +
    note(card.prompt), main("inConfirm", "Ask", "send"), async () => {
      show("waiting", tr("Planner"), '<div class="iniDetail" role="status">' + hint(tr("Wait")) + "</div>");
      const updated = await request("planner-ask", { confirmed: true, executor, seal: card.seal });
      if (updated) install(updated);
      else if (active() && view === "waiting") {
        $("#dialogFoot").hidden = false;
        $("#dialogFoot").innerHTML = allBtn() + refreshBtn();
      }
    });
};
function plannerState() {
  const p = group.planner;
  const wait = ["preparing", "sending"].includes(p.state);
  show("planner", tr("Planner"), '<div class="iniDetail">' + heading(group.goal) +
    datum(tr("Recipients"), destination(p.recipient)) +
    (wait ? hint(tr("Wait")) : warn(p.state === "failed" ? tr("PlannerFailure") : status(p.state))) +
    "</div>", allBtn() + gap + refreshBtn() + (wait ? "" : sub("inClear", "Clear", "check")));
  if (wait) watch();
}
actions.inClear = () => perform("planner-clear");

hooks.initiativesChanged = () => {
  if (!active() || view !== "progress" || group.state !== "paused" || dirty || locked()) return;
  watch(120);
};
function watch(delay = 1850) {
  clearTimeout(timer);
  const mark = stamp;
  timer = setTimeout(async () => {
    if (!active() || mark !== stamp) return;
    if (document.hidden || locked()) return watch(delay);
    let card;
    try {
      card = await api("initiative-get", { id: group.id });
    } catch (e) {
      if (active() && mark === stamp) {
        feedback(e);
        watch(5000);
      }
      return;
    }
    if (locked()) return watch();
    if (card?.error && active() && mark === stamp) {
      if (card.error === "missing") return library(project.key);
      feedback(status(card.error));
      return;
    }
    if (mark !== stamp || !active() || !card) return;
    if (JSON.stringify(card) === JSON.stringify(group)) {
      if (view === "planner" || group.state !== "paused" || group.rows.some((r) => r.active)) watch();
      else if (group.review || group.count) watch(25000);
      return;
    }
    const top = $("#dialogText").scrollTop, side = $(".iniTrail")?.scrollTop || 0;
    const focus = document.activeElement?.dataset;
    const expanded = $$(".iniMain details").map((el) => el.open);
    install(card);
    if (view === "progress") {
      $("#dialogText").scrollTop = top;
      $(".iniTrail").scrollTop = side;
      $$(".iniMain details").forEach((el, i) => { if (i < expanded.length) el.open = expanded[i]; });
      const keep = $$("#modal [data-act]").find((el) => focus && el.dataset.act === focus.act && el.dataset.id === focus.id);
      keep?.focus({ preventScroll: true });
    }
  }, delay);
}

function progress() {
  const g = group, row = currentRow(), cursor = rowBy(g.plan, g.cursor);
  const isLive = g.state === "running", retiring = g.state === "retiring";
  const resolved = !isLive && g.count === g.total && g.total > 0 && g.verdict === "passed";
  const reason = g.reason && !isLive && !resolved && g.reason !== "paused" ? status(g.reason) : "";
  const live = g.rows.some((r) => r.active);
  const statusBar = `<div class="iniBanner">
    ${tone(resolved ? status("passed") : status(g.state))}
    ${row && !resolved && g.verdict !== "open" ? tone(status(g.verdict)) : ""}
    ${cursor && !resolved ? button("inFocus", (isLive ? tr("Now") + " · " : "") + cursor.title,
      isLive ? "play" : "focus", "iniLink", attr(cursor.id)) : ""}
    ${reason ? '<span class="small">' + esc(reason) + "</span>" : ""}
    ${!isLive && live ? hint(tr("StillRunning")) : ""}
    ${gap}${!row && g.version ? sub("inHistory", "History", "restore") : ""}
    ${refreshBtn()}</div>`;
  const canReview = g.total > 0 && g.total === g.count && !live && !retiring && !isLive;
  const hasNext = g.rows.some((s) => s.reason === "ready");
  const controls = isLive ? main("inPause", "Pause", "pause") :
    retiring ? sub("inKeep", "Keep", "restore") :
      (canReview ? main("inFinal", "Final", "check") : "") +
      (hasNext && !live ? (canReview ? sub : main)("inRun", "Run", "play") : "");
  show("progress", [tr("Title"), project.name].join(" · "),
    split(statusBar + (row ? progressRow(g, row) : summary(g)), false),
    allBtn() + gap + controls);
  stay();
  if (isLive || live || retiring) watch();
  else if (g.review || g.count) watch(25000);
}
actions.inDiscuss = (el) => hooks.initiativeTask(el.dataset.id);
actions.inHistory = async () => {
  const showVersion = async (version) => {
    const v = await request("history", { version });
    if (!v) return;
    const choices = Array.from({ length: group.version }, (_, i) => [group.version - i, tr("Version") + " " + (group.version - i)]);
    form("History", field(tr("Version"), select("iniVersion", choices, version)) + archive(v), "");
    $("#iniVersion").onchange = (e) => showVersion(Number(e.target.value)).catch(feedback);
  };
  return showVersion(group.version);
};
actions.inOutput = async (el) => {
  const v = await request("output", { ref: el.dataset.id });
  if (v) form("Previous", heading(currentRow().title) +
    tone(tr("Version") + " " + v.version + " · " + date(v.changed)) +
    datum(tr("Proof"), v.evidence) + bullets(Object.keys(v.files)) + outcome(v.content), "");
};
actions.inImpact = async (el) => {
  const node = el.dataset.id || "";
  const card = await request("impact", { node });
  if (!card) return;
  const label = node ? "Exclude" : "Delete";
  const affected = card.affected.length ? heading(tr("Affected")) + bullets(card.affected) : "";
  const name = node ? currentRow().title : group.goal;
  if (draft && view === "editor") collect(draft, currentRow());
  form(label, heading(name) + warn(tr(label + "Info")) + affected +
    (node && group.rows.some((r) => r.active) ? hint(status("retiring")) : ""),
    button("inConfirm", tr(label), "trash", "danger deleteConfirm"),
    () => perform("remove", { node, seal: card.seal }, ""));
};
actions.inKeep = () => perform("cancel-detach");
actions.inPause = () => perform("pause");

async function run(node, serial) {
  const card = await request("run-preview", { node, serial });
  if (!card) return;
  const r = rowBy(group.plan, card.node);
  form("Run", heading(card.title) + note(r.outcome) + datum(tr("Recipients"), destination(card.recipient)) +
    datum(tr("Folder"), project.root) + datum(tr("Ready"), r.ready) +
    box("iniSerial", tr("Serial"), serial) + hint(tr("SerialHint")),
    main("inConfirm", "Start", "play"), () => perform("run", { node, seal: card.seal, serial }, card.node));
  $("#iniSerial").onchange = (e) => {
    $("#dialogFoot [data-act=inConfirm]").disabled = true;
    run(node, e.target.checked).catch(feedback);
  };
}
actions.inRun = () => run("", true);
actions.inStart = () => run(current, false);
actions.inGrant = async () => {
  const card = await request("transfer-preview", { node: current });
  if (!card) return;
  form("Grant", handoff(card), main("inConfirm", "Allow", "check"),
    () => perform("transfer", { node: current, seal: card.seal }));
};
actions.inCalls = async () => {
  const node = current;
  const data = await request("calls-preview", { node });
  if (!data) return;
  const reports = data.calls.map((r) =>
    [r.name || r.role, r.model, date(r.at, true), r.id].filter(Boolean).join(" · "));
  form("Calls", warn(tr("CallWarning")) + bullets(reports) + box("iniReviewed", tr("CallChecked")),
    main("inConfirm", "RecordCheck", "check", "disabled"),
    () => perform("calls-resolve", { node, seal: data.seal, reviewed: $("#iniReviewed").checked }));
  $("#iniReviewed").onchange = (e) => {
    $("#dialogFoot [data-act=inConfirm]").disabled = !e.target.checked;
  };
};
actions.inRevoke = async () => {
  if (await perform("revoke", { node: current })) toast(tr("Revoked"));
};

actions.inAccept = async () => {
  const node = current, r = currentRow();
  const data = await request("result", { node });
  if (!data) return;
  const attachments = data.attachments.map((item, i) => [String(i), item.name + " · " + item.kind]);
  const answer = details(tr("Answer"), note(data.result));
  const edit = (values = {}) => {
    form("Accept", heading(r.title) + hint(r.verify) + answer + hint(tr("AcceptInfo")) +
      field(tr("Proof"), area("iniEvidence", values.evidence)) +
      field(tr("Summary"), area("iniText", values.summary)) +
      details(tr("OutcomeExtras"), hint(tr("FilesPrompt")) +
        field(tr("Inspect"), area("iniFiles", values.files?.join("\n") || "",
          data.files.filter((p) => p !== "@note").slice(0, 3).join("\n"), 2)) +
        field(tr("Attach"), area("iniShare", values.share?.join("\n") || "", "", 2)) +
        (attachments.length ? field(tr("Attachment"),
          select("iniAttachment", [["", tr("NoAttachment")], ...attachments], values.index ?? "")) : ""),
        !!(values.files?.length || values.scenario)),
      main("inConfirm", "PreviewResult", "check"), async () => {
        const index = $("#iniAttachment")?.value;
        const material = data.attachments[index];
        const params = {
          node, evidence: $("#iniEvidence").value, summary: $("#iniText").value,
          files: lines("#iniFiles"), share: lines("#iniShare"),
          scenario: material ? { run: material.run, ref: material.ref } : null,
        };
        if (!params.evidence.trim() || !params.summary.trim()) return feedback(status("criteria"));
        notes = captureNotes();
        const preview = await request("accept-preview", params);
        if (!preview) return;
        form("Accept", heading(r.title) + note(r.verify) + datum(tr("Proof"), preview.evidence) +
          bullets(preview.files) + outcome(preview.content), main("inConfirm", "Accept", "check"),
          async () => {
            if (await perform("accept", { ...params, seal: preview.seal })) toast(tr("Checked"));
          }, () => edit({ ...params, index }));
      });
    trackNotes();
  };
  edit();
};

actions.inFinal = async () => {
  const card = await request("final-preview");
  if (!card) return;
  const data = card.basis;
  const rows = group.rows.filter((r) => data.results[r.id]);
  const checklist = data.checks.map((s, i) =>
    '<section class="iniGroup">' + heading((i + 1) + ". " + s) + box("iniOK" + i, tr("Pass")) +
    field(tr("FinalNote"), area("iniNote" + i, "", "", 2)) + "</section>").join("");
  const record = rows.map((r) => {
    const item = rowBy(group.plan, r.id);
    return details(item.title + " · " + tr("Version") + " " + r.approved,
      datum(tr("Verify"), item.verify) + datum(tr("Proof"), r.evidence) + bullets(r.files));
  }).join("");
  form("Final", heading(group.goal) + hint(tr("FinalInfo")) + datum(tr("Folder"), project.root) +
    record + checklist, main("inConfirm", "Record", "check"), () => {
      const decisions = data.checks.map((s, i) => ({ ok: $("#iniOK" + i).checked, note: $("#iniNote" + i).value }));
      if (decisions.some((d) => !d.note.trim())) return feedback(status("criteria"));
      return perform("final", { decisions, seal: card.seal }, "");
    });
  trackNotes();
};
