import { l, number, count, date } from "./locale.js";
import {
  $,
  $$,
  actions,
  api,
  area,
  box,
  button,
  close,
  confirm,
  copy,
  datum,
  dialog,
  esc,
  feedback,
  field,
  hint,
  hooks,
  ib,
  icon,
  input,
  requestFor,
  select,
  state,
  toast,
  uid,
  warn,
} from "./widgets.js";
import { markdown } from "./markdown.js";
import { windowAction } from "./views.js";

const head = (k) => "<h3>" + esc(l(k)) + "</h3>";
const checklist = (id, text, on, kind, disabled = false) =>
  box(id, text, on, 'class="' + kind + '" ' + (disabled ? "disabled" : ""));
const raw = (source) =>
  '<pre class="raw">' + esc(typeof source === "string" ? source : JSON.stringify(source, null, 2)) + "</pre>";
function rowOf(t, key) {
  return t.plan.items.find((x) => x.id === key);
}
export function planSummary(t) {
  const p = t.plan;
  return p?.items.length
    ? l("stages") + " " + number(p.complete) + " / " + number(p.items.length)
    : l("plan");
}
function term(item) {
  return (
    "<strong>" +
    esc(item.name) +
    "</strong>" +
    hint(item.requirement) +
    (item.platform ? datum(l("platformName"), item.platform) : "") +
    hint("WHEN · " + item.when) +
    hint("THEN · " + item.then) +
    (item.criteria?.length ? hint(item.criteria.join(" · ")) : "") +
    "<code>" +
    esc(item.path) +
    "</code>"
  );
}
function work(entry) {
  return (
    '<div class="tiny">' +
    esc(entry.path + " · " + l("lines") + " " + entry.line) +
    "</div>" +
    (entry.dor ? hint("DoR · " + entry.dor) : "") +
    (entry.dod ? hint("DoD · " + entry.dod) : "")
  );
}
export function changePicker(info, change, id = "change") {
  const list = info?.changes || [];
  return (
    field("OpenSpec", select(id, [["", l(info?.requireSpec ? "specPrepare" : "specFree")], ...list.map((x) => [x, x])], change || "")) +
    (list.length || !info?.requireSpec ? "" : hint(l("specNone")))
  );
}
export async function scopePicker(t = null) {
  const info = t ? await api("inspect", { id: t.id }) : state.info;
  if (!info) throw Error(l("choose"));
  const chosen = t ? t.change : state.selectedChange;
  const initial = t ? t.scopeChoice : state.scope;
  const available = info.changes.includes(chosen);
  dialog(
    l(t ? "specBind" : "pickWork"),
    changePicker(info, available ? chosen : info.requireSpec && info.changes.length === 1 ? info.changes[0] : "") +
      '<div id="workSelection"></div>',
    button("dismiss", l("back")) + button("assignScope", l(t ? "specLink" : "apply"), "check", "mainButton"),
    "coverage",
  );
  let book, selected, links, change;
  const container = $("#workSelection");
  async function load() {
    change = $("#change").value;
    book = null;
    const value = change;
    const save = $("[data-act=assignScope]");
    save.disabled = !!(value || t);
    container.innerHTML = hint(l(value ? "loading" : info.requireSpec ? "specHelp" :
      info.changes.length ? "specFreeHelp" : "specFreeFolder"));
    if (!value) return;
    const catalog = await api(
      "coverage",
      t ? { id: t.id, change: value } : { root: info.root, change: value },
    );
    if (value !== change || !container.isConnected) return;
    book = catalog;
    const existing = value === chosen && initial?.version === book.version ? initial : null;
    const revised = !!(t && initial?.version && value === chosen && !existing);
    selected = new Set(
      existing?.tasks ||
        book.tasks.filter((x) => (revised ? initial.tasks?.includes(x.id) : !x.done)).map((x) => x.id),
    );
    links = Object.fromEntries(
      book.tasks.map((x) => [x.id, new Set(existing?.links?.[x.id] || x.scenarios)]),
    );
    if (revised) {
      const ids = new Set(book.scenarios.map((s) => s.id));
      for (const row of book.tasks)
        for (const sid of initial.links?.[row.id] || []) if (ids.has(sid)) links[row.id].add(sid);
    }
    const prior = revised
      ? t.plan.items
          .map(
            (row) =>
              "<details><summary>" +
              esc(row.title) +
              "</summary>" +
              row.dod.map(term).join("") +
              "</details>",
          )
          .join("")
      : "";
    save.textContent = l(revised ? "rebind" : t ? "specLink" : "apply");
    if (t && t.plan.items.length && !revised) {
      save.disabled = true;
      container.innerHTML = hint(l("scopeHelp")) + button("coverage", l("bindings"), "layers");
      return;
    }
    container.innerHTML =
      (revised ? warn(l("rebindHelp")) + (prior ? head("rebindPrior") + prior : "") : "") +
      hint(l("scopeHelp")) +
      '<div class="row wrap">' +
      button("openScope", l("allSelected")) +
      button("clearScope", l("scopeClear")) +
      '<span id="scopeCounter" class="tiny"></span></div><div id="workRows"></div>';
    renderWork();
    save.disabled = false;
  }
  function renderWork() {
    $("#workRows").innerHTML = book.tasks
      .map(
        (x, i) =>
          '<section class="workRow">' +
          checklist(
            "work-" + i,
            x.text + (x.done ? " · " + l("marked") : ""),
            selected.has(x.id),
            "workPick",
          ) +
          '<details data-i="' +
          i +
          '"><summary>' +
          esc(l("allScenarios")) +
          ' · <span id="count-' +
          i +
          '">' +
          links[x.id].size +
          "</span></summary>" +
          work(x) +
          '<div class="scenarioList"></div></details></section>',
      )
      .join("");
    for (const d of $$("#workRows details")) {
      d.ontoggle = () => {
        if (!d.open) return;
        const i = +d.dataset.i,
          x = book.tasks[i],
          list = d.querySelector(".scenarioList");
        if (list.childElementCount) return;
        list.innerHTML =
          field(l("scenarioFind"), input("findScenario-" + i)) +
          book.scenarios
            .map(
              (s, j) =>
                '<div class="scenarioItem">' +
                checklist(
                  "scenario-" + i + "-" + j,
                  s.requirement + " · " + s.name,
                  links[x.id].has(s.id),
                  "scenarioPick",
                  x.scenarios.includes(s.id),
                ) +
                hint(s.then) +
                "</div>",
            )
            .join("");
        list.querySelector("input").oninput = (e) => {
          const filter = e.target.value.toLowerCase();
          for (const row of list.querySelectorAll(".scenarioItem"))
            row.hidden = !row.textContent.toLowerCase().includes(filter);
        };
      };
    }
    refresh();
  }
  function refresh() {
    $("#scopeCounter").textContent = l("scopeOnly") + " " + number(selected.size);
    for (const [i, x] of book.tasks.entries()) {
      $("#count-" + i).parentElement.classList.toggle("danger", selected.has(x.id) && !links[x.id].size);
    }
  }
  container.onchange = (e) => {
    const el = e.target,
      [key, i, j] = el.id.split("-");
    if (!["work", "scenario"].includes(key)) return;
    const x = book.tasks[i];
    if (key === "work") el.checked ? selected.add(x.id) : selected.delete(x.id);
    else {
      const k = book.scenarios[j].id;
      el.checked ? links[x.id].add(k) : links[x.id].delete(k);
      $("#count-" + i).textContent = links[x.id].size;
      if (el.checked) {
        selected.add(x.id);
        $("#work-" + i).checked = true;
      }
    }
    refresh();
  };
  actions.openScope = () => {
    selected = new Set(book.tasks.filter((x) => !x.done).map((x) => x.id));
    renderWork();
  };
  actions.clearScope = () => {
    selected.clear();
    renderWork();
  };
  actions.assignScope = async () => {
    if (change && (!book || !selected.size || [...selected].some((key) => !links[key]?.size)))
      throw Error(l("noConditions"));
    const scope = change
      ? {
          version: book.version,
          tasks: [...selected],
          links: Object.fromEntries([...selected].map((key) => [key, [...links[key]]])),
        }
      : null;
    if (t) {
      if (initial?.version && change === chosen && book.version !== initial.version) {
        const payload = {
          ...requestFor(t),
          change,
          scope,
          rebind: true,
          previousVersion: initial.version,
          planRevision: t.plan.revision,
        };
        const details =
          datum("OpenSpec", change) +
          datum(l("rebindFrom"), initial.version.slice(0, 12)) +
          datum(l("rebindTo"), book.version.slice(0, 12)) +
          book.tasks
            .filter((x) => selected.has(x.id))
            .map(
              (x) =>
                hint(x.text) +
                book.scenarios
                  .filter((s) => links[x.id].has(s.id))
                  .map(term)
                  .join(""),
            )
            .join("");
        confirm(
          "rebind",
          l("rebindConfirm"),
          async () => {
            const receipt = await api("bind", payload);
            close();
            await hooks.refresh(true);
            toast(l("rebindCount") + " · " + number(receipt.retired));
          },
          details,
        );
        return;
      }
      await api("bind", { ...requestFor(t), change, scope });
      close();
      await hooks.refresh(true);
    } else {
      state.selectedChange = change;
      state.scope = scope;
      close();
      hooks.form();
    }
  };
  $("#change").onchange = () => load().catch(feedback);
  await load();
}
actions.bind = () => scopePicker(state.current);
actions.chooseScope = () => scopePicker();

async function mark(t, item, files, inspect = false) {
  const request = {
    ...requestFor(t),
    request: uid(),
    task: item.id,
    files,
    confirmed: true,
    inspect,
    intent: t.syncIntent?.nonce,
    snapshot: t.proofs.at(-1)?.snapshot,
  };
  confirm(
    inspect ? "markInspect" : "markProgress",
    l(inspect ? "markLost" : "markExplain"),
    async () => {
      const receipt = await api("mark", request);
      close();
      await hooks.refresh(true);
      toast(l(receipt.outcome === "marked" ? "marked" : "markUnchanged"));
    },
    datum("OpenSpec", t.change) + hint(item.text || ""),
  );
}
actions.markInspect = () => {
  const t = state.current;
  return mark(t, { id: t.syncIntent.task }, null, true);
};
export async function coverage(t) {
  const info = await api("coverage", { id: t.id });
  const picks = new Set(t.scopeChoice?.tasks || []),
    assigned = new Map();
  for (const entry of t.plan.items) for (const d of entry.dod) assigned.set(d.id, entry);
  const selected = (x) => !picks.size || picks.has(x.id);
  const others = info.tasks.filter((x) => !selected(x));
  const rows = info.tasks
    .filter(selected)
    .map((x) => {
      const verified = info.confirmed.includes(x.id);
      return (
        '<section class="workRow"><strong>' +
        esc(x.text) +
        "</strong>" +
        (x.done ? (verified ? hint(l("marked")) : warn(l("markUnproven"))) : "") +
        work(x) +
        info.outcomes
          .filter((e) => e.tasks.includes(x.id))
          .map((e) => {
            const row = assigned.get(e.id),
              record = info.evidence[e.id];
            const proof = info.stale ? "stale" : record ? "verified" : row?.state || "remainingWork";
            return (
              "<details><summary>" +
              esc((record && !info.stale ? "✓ " : "") + e.name + " · " + (row ? row.title : l(proof))) +
              "</summary>" +
              term(e) +
              datum(l("proof"), l(proof)) +
              (record ? raw(record) : "") +
              (row ? button("stage", row.title, "go", "linkLine", dataKey(row)) : "") +
              "</details>"
            );
          })
          .join("") +
        (!x.done && verified && info.canMark
          ? button("markProgress", l("markProgress"), "check", "subButton", dataKey(x))
          : "") +
        "</section>"
      );
    })
    .join("");
  const revisionChanged = t.scopeChoice?.version && info.version !== t.scopeChoice.version;
  dialog(
    l("bindings"),
    datum("OpenSpec", t.change) +
      (revisionChanged
        ? warn(l("rebindHelp")) +
          (editable(t) && !t.uncertain && !state.services.active[t.id]
            ? button("bind", l("rebind"), "restore", "mainButton") +
              (["done", "blocked", "review", "paused", "manual"].includes(t.state)
                ? button("refresh", l("refresh"), "restore", "subButton")
                : "")
            : "")
        : "") +
      (t.syncIntent
        ? warn(l("markLost")) + button("markInspect", l("markInspect"), "restore", "mainButton")
        : info.stale || (picks.size && !rows)
          ? warn(l("error_stale"))
          : t.state === "done" && !info.canMark
            ? hint(l("markNotGranted"))
            : "") +
      rows +
      (others.length
        ? "<details><summary>" +
          esc(l("outOfScope")) +
          " · " +
          others.length +
          "</summary>" +
          others.map((x) => hint(x.text + (x.done ? " · " + l("marked") : ""))).join("") +
          "</details>"
        : ""),
    button("plan", l("plan"), "layers") + button("dismiss", l("close")),
  );
  actions.markProgress = (el) =>
    mark(
      t,
      info.tasks.find((x) => x.id === el.dataset.id),
      info.files,
    );
}
actions.coverage = () => coverage(state.current);

let selectedTask;
const editable = (t) => !t.released && !t.syncIntent && !t.exerciseKind && t.state !== "cancelled";
function planBlock(t) {
  if (t.route === "steps") return "planSteps";
  if (t.uncertain) return "unknownResult";
  if (t.question) return t.question.auto ? "waitingPlan" : "planQuestion";
  if (t.queue.length) return "planQueue";
  if (["ready", "sending", "returned", "held"].includes(t.reviewStep?.state)) return "planDuringReview";
  if (state.services.active[t.id] || t.state === "running") return "waitingPlan";
  return "";
}
const canEdit = (t) => editable(t) && !planBlock(t);
const dataKey = (row) => 'data-id="' + esc(row.id) + '"';
async function commit(t, op, extra = {}, request = uid()) {
  await api("plan", { ...requestFor(t), op, request, planRevision: t.plan.revision, ...extra });
  close();
  await hooks.refresh(true);
}
export function planDialog() {
  const t = (selectedTask = state.current),
    p = t.plan,
    write = canEdit(t);
  const readonly = !editable(t),
    has = p.items.length > 0;
  if (!t.change || t.route === "steps") {
    const bind = !readonly && write && !t.change && ["planning", "paused", "blocked", "manual"].includes(t.state);
    dialog(
      l("stages"),
      hint(l(t.route === "steps" ? "planSteps" : t.withoutSpec ? "planOpt" : "planLimit")) +
        (!t.withoutSpec && t.route !== "steps" && planBlock(t) ? hint(l(planBlock(t))) : ""),
      button("dismiss", l("close")) + (bind ? button("bind", l("specBind"), "layers", "mainButton") : ""),
      "plan",
    );
    return;
  }
  const rows = p.items
    .map((row, i) => {
      const attr = dataKey(row),
        done = Object.keys(row.evidence).length;
      return (
        '<div class="planRow"><button class="stageName" data-act="stage" ' +
        attr +
        '><span class="rank">' +
        (i + 1) +
        "</span><span>" +
        "<strong>" +
        esc(row.title) +
        '</strong><span class="tiny">' +
        esc(
          [
            l(row.readiness),
            l(row.author === "planner" ? "autoAuthor" : "owner"),
            "DoD " + done + " / " + row.dod.length,
          ].join(" · "),
        ) +
        '</span></span></button><span class="sp"></span>' +
        (write && i ? ib("moveUp", l("up"), "back", attr) : "") +
        (write && i < p.items.length - 1 ? ib("moveDown", l("down"), "go", attr) : "") +
        windowAction(row.title, t.projectKey, t.id, row.id) +
        ib("stage", l("open"), "go", attr) +
        ib("removeStage", l("removeStage") + " · " + row.title, "trash", attr + ' data-task="' + esc(t.id) + '"') +
        "</div>"
      );
    })
    .join("");
  dialog(
    l("stages"),
    datum(l("root"), t.rootGoal) +
      (t.change
        ? datum("OpenSpec", t.change) + button("coverage", l("bindings"), "layers", "linkLine")
        : hint(l("planLimit"))) +
      (has
        ? datum(l("plan"), l(p.status)) + datum(l("doneCount"), p.complete + " / " + p.items.length)
        : hint(l("noPlan")) + (!readonly ? hint(l("planFirst")) : "")) +
      datum(l("remaining"), number(Math.max(0, state.services.limit - t.steps))) +
      (p.needsReview || p.status === "proposed" ? warn(l("planReview")) : "") +
      (p.needsReview ? t.rootDecisions.map(hint).join("") : "") +
      (editable(t) && !write && !p.needsReview ? hint(l(planBlock(t))) : "") +
      rows +
      (p.retired?.length
        ? "<details><summary>" +
          esc(l("retired")) +
          "</summary>" +
          p.retired.map((row) => button("retired", row.title, "archive", "linkLine", dataKey(row))).join("") +
          "</details>"
        : "") +
      (p.skipped.length
        ? "<details><summary>" +
          esc(l("skipped")) +
          "</summary>" +
          [...new Set(p.skipped.map((x) => x.reason))].map((k) => hint(l(k))).join("") +
          "</details>"
        : "") +
      (!readonly && has
        ? button("newStage", l("newStage"), "plus", "linkLine")
        : "") +
      hint(l("planTerms")),
    !readonly && !has
      ? button("dismiss", l("back")) + button("newStage", l("newStage"), "plus", "mainButton")
      : p.needsReview && !readonly && !state.services.active[t.id]
        ? button("approve", l("confirmPlan"), "check", "mainButton")
        : write && has && !t.focus && p.status !== "integrated"
          ? (!p.items.some((x) => x.attempt) ? button("single", l("single")) : "") +
            button("approve", l("approve"), "play", "mainButton")
          : button("dismiss", l("close")),
    "plan",
  );
}
actions.plan = planDialog;
actions.approve = async () => commit(selectedTask, "approve");
actions.single = () => {
  const t = selectedTask;
  confirm("single", l("dropPlan"), () => commit(t, "single"));
};
function move(el, by) {
  const t = selectedTask,
    order = t.plan.items.map((i) => i.id),
    at = order.indexOf(el.dataset.id);
  if (at < 0 || !order[at + by]) return;
  [order[at], order[at + by]] = [order[at + by], order[at]];
  return commit(t, "order", { order }).then(planDialog);
}
actions.moveUp = (el) => move(el, -1);
actions.moveDown = (el) => move(el, 1);
function evidence(t, row, c) {
  const proof = row.evidence[c.id];
  return (
    '<details class="condition" ' +
    (row.state === "review" && !proof ? "open" : "") +
    "><summary>" +
    esc((proof ? "✓ " : "") + c.name + " · " + l(c.method)) +
    "</summary>" +
    term(c) +
    (proof
      ? datum(l("reviewer"), proof.by) + hint(proof.note || "") + raw(proof)
      : row.state === "review" && canEdit(t)
        ? button(
            c.method === "check" ? "retryCheck" : "attest",
            l(c.method === "check" ? "retryCheck" : "confirmEvidence"),
            "check",
            "subButton",
            'data-id="' + c.id + '"',
          )
        : "") +
    "</details>"
  );
}
async function stageDialog(t, key) {
  const row = rowOf(t, key);
  if (!row) throw Error(l("error_stale"));
  const extra = await api("stage", { id: t.id, node: key });
  const edit = canEdit(t);
  const cancel = edit && !["cancelled", "verified"].includes(row.state);
  const replace =
    edit && (!row.attempt || row.state === "cancelled") && ["pending", "cancelled"].includes(row.state);
  const reopen = edit && !t.focus && ["stale", "verified", "suspended"].includes(row.state);
  dialog(
    row.title,
    datum(l("readiness"), l(row.readiness)) +
      hint(row.goal) +
      windowAction(row.title, t.projectKey, t.id, row.id, true) +
      (extra.sessionHint ? datum(l("session"), extra.sessionHint + "…") : "") +
      (extra.result ? '<div class="md" id="stageResult"></div>' : "") +
      (t.focus === row.id ? button("target", l("targetStage"), "compose", "linkLine") : "") +
      button("transcript", l("readTranscript"), "timeline", "linkLine") +
      "<h3>DoR</h3>" +
      row.dor.terms.map(hint).join("") +
      (edit && Object.keys(row.unconfirmedInputs || {}).length
        ? button("readiness", l("confirmReadiness"), "check", "subButton")
        : "") +
      Object.values(row.inputProofs || {})
        .map((v) => datum(l("owner"), v.note))
        .join("") +
      datum(l("after"), row.after.map((id) => rowOf(t, id)?.title).join(", ") || l("none")) +
      datum(l("skills"), row.dor.skills.join(", ") || l("none")) +
      datum(l("write"), row.write.join(", ") || l("readonly")) +
      (row.review ? datum(l("codeReview"),
        l(row.review.state === "manual" ? "reviewManual" : "reviewAccepted") +
        " · " + l("reviewRound") + " " + number(row.review.round)) : "") +
      "<h3>DoD</h3>" +
      row.dod.map((c) => evidence(t, row, c)).join("") +
      head("package") +
      button("preview", l("preview"), "context", "linkLine") +
      (edit && row.previewVersion && !extra.packages.some((a) => a.phase === "delivered")
        ? button("unpinInputs", l("nowUnpinned"), "close", "linkLine")
        : "") +
      (extra.packages.length
        ? "<details><summary>" +
          esc(l("sentRecords")) +
          "</summary>" +
          [...extra.packages]
            .reverse()
            .map((x) => datum(date(x.at, true), l(x.phase) + " · " + number(x.chars)) + raw(x))
            .join("") +
          "</details>"
        : "") +
      (extra.diffs?.length ? head("diff") + raw(extra.diffs) : "") +
      (extra.decisions?.length ? head("decisions") + extra.decisions.map(hint).join("") : "") +
      (extra.proofs?.length ? head("proofs") + raw(extra.proofs) : ""),
    button("plan", l("allStages"), "back") +
      button("removeStage", l("removeStage"), "trash", "danger", dataKey(row) + ' data-task="' + esc(t.id) + '"') +
      (cancel ? button("cancelStage", l("cancelStage"), "", "danger") : "") +
      (replace ? button("replace", l("replace"), "compose", "subButton") : "") +
      (reopen ? button("reopen", l("reopen"), "restore", "mainButton") : ""),
    "stage",
  );
  if (extra.result) markdown($("#stageResult"), extra.result);
  const mutate = (op, patch) => commit(t, op, { node: key, ...patch });
  actions.readiness = () => {
    const inputs = row.unconfirmedInputs;
    dialog(
      l("confirmReadiness"),
      Object.values(inputs).map(hint).join("") + field(l("readinessNote"), area("inputNote")),
      button("stage", l("back"), "back", "", dataKey(row)) +
        button("verifyInputs", l("confirmReadiness"), "check", "mainButton"),
    );
    actions.verifyInputs = async () => {
      await mutate("readiness", { terms: Object.keys(inputs), note: $("#inputNote").value });
      planDialog();
    };
  };
  actions.reopen = () => mutate("reopen");
  actions.transcript = () => hooks.transcript(t, key);
  actions.target = () => {
    close();
    hooks.target(false);
  };
  actions.retryCheck = () => mutate("retryCheck");
  actions.cancelStage = () => confirm("cancelStage", l("cancelStageHelp"), () => mutate("cancel"));
  actions.unpinInputs = () => mutate("unpin", { version: row.previewVersion });
  actions.preview = async () => {
    const packet = await api("package", { id: t.id, node: key });
    const canPin =
      edit &&
      ["pending", "suspended", "running"].includes(row.state) &&
      !extra.packages.some((a) => a.phase === "delivered");
    const pinned = packet.version === row.previewVersion;
    dialog(
      l("package"),
      hint(l("materialPreview")) +
        datum(l("route"), l(t.route)) +
        datum(l("remaining"), packet.remaining) +
        datum(l("write"), packet.permissions.join(", ") || l("readonly")) +
        datum(l("skills"), packet.skills.join(", ") || l("none")) +
        datum(l("scope"), packet.requiredRules.join(", ") || l("none")) +
        datum(l("sourceVersion"), packet.version.slice(0, 12)) +
        (pinned ? hint(l("previewPinned")) : row.previewVersion ? warn(l("error_stale")) : "") +
        (packet.content.excerpts || [])
          .map((part) =>
            part.included
              ? "<details open><summary>" +
                esc(part.path + " · " + part.offset) +
                "</summary>" +
                raw(part.data) +
                "</details>"
              : warn(part.path + " · " + l("materialExcluded")),
          )
          .join("") +
        "<details><summary>" +
        esc(l("package")) +
        "</summary>" +
        raw(packet.content) +
        "</details>",
      button("stage", l("back"), "back", "", dataKey(row)) +
        (canPin && !pinned ? button("pinInputs", l("confirmPackage"), "check", "mainButton") : ""),
    );
    actions.pinInputs = () => mutate("pin", { version: packet.version });
  };
  actions.replace = () => editStage(t, row);
  actions.attest = (el) => {
    const criterion = row.dod.find((c) => c.id === el.dataset.id);
    dialog(
      l("confirmEvidence"),
      term(criterion) +
        datum(l("snapshot"), row.snapshot) +
        field(l("reviewNote"), area("proofNote")) +
        (["independent", "external"].includes(criterion.method)
          ? field(l("reviewer"), input("reviewer")) + field(l("reference"), input("reference"))
          : ""),
      button("stage", l("back"), "back", "", dataKey(row)) +
        button("record", l("confirmEvidence"), "check", "mainButton"),
    );
    actions.record = () =>
      mutate("evidence", {
        snapshot: row.snapshot,
        condition: criterion.id,
        note: $("#proofNote").value,
        reviewer: $("#reviewer")?.value,
        reference: $("#reference")?.value,
      });
  };
}
actions.stage = (el) => stageDialog(state.current, el.dataset.id);
actions.retired = async (el) => {
  const data = await api("stage", { id: state.view, node: el.dataset.id });
  dialog(l("retired"), hint(data.goal) + raw(data), button("plan", l("back"), "back"));
};
export function criteriaList(t, proof, allow = false) {
  return (proof?.conditions || [])
    .map((c) => {
      const receipt = proof.criteria?.[c.id];
      return (
        '<details class="condition" ' +
        (allow && !receipt ? "open" : "") +
        "><summary>" +
        esc((receipt ? "✓ " : "") + c.name + " · " + l(c.method)) +
        "</summary>" +
        term(c) +
        (receipt
          ? raw(receipt)
          : allow && c.method !== "owner"
            ? button(
                c.method === "check" ? "rootRetry" : "rootAttest",
                l(c.method === "check" ? "retryCheck" : "confirmEvidence"),
                "check",
                "subButton",
                'data-id="' + c.id + '"',
              )
            : "") +
        "</details>"
      );
    })
    .join("");
}
export function rootChecks(t) {
  const proof = t.proofs.at(-1);
  dialog(
    l("criteriaNeeded"),
    datum(l("snapshot"), proof.snapshot) + hint(l("evidenceRequired")) + criteriaList(t, proof, true),
    button("dismiss", l("close")),
    "rootChecks",
  );
  actions.rootRetry = () => commit(t, "retryCheck");
  actions.rootAttest = (el) => {
    const c = proof.conditions.find((x) => x.id === el.dataset.id);
    dialog(
      l("confirmEvidence"),
      term(c) +
        datum(l("snapshot"), proof.snapshot) +
        warn(l("reviewExternal")) +
        field(l("reviewer"), input("reviewer")) +
        field(l("reference"), input("reference")) +
        field(l("reviewNote"), area("proofNote")),
      button("dismiss", l("back")) + button("saveExternal", l("confirmEvidence"), "check", "mainButton"),
    );
    actions.saveExternal = () =>
      commit(t, "evidence", {
        node: "",
        condition: c.id,
        snapshot: proof.snapshot,
        reviewer: $("#reviewer").value,
        reference: $("#reference").value,
        note: $("#proofNote").value,
      });
  };
}
actions.rootChecks = () => rootChecks(state.current);

function material(m = {}, n = 0) {
  return (
    '<div class="material" data-version="' +
    esc(m.version || "") +
    '"><div class="row">' +
    field(l("optionalMaterial"), input("path-" + n, m.path || "")) +
    field(l("offset"), input("offset-" + n, m.offset || 0, "", 'type="number" min="0" step="1"')) +
    ib("removeMaterial", l("remove"), "close") +
    "</div>" +
    box("required-" + n, l("pinMaterial"), m.required) +
    button("previewExcerpt", l("previewMaterial"), "context", "linkLine") +
    '<div class="excerpt"></div></div>'
  );
}
async function editStage(t, row = null, selection = "") {
  const address = ["task", t.id, row?.id || "", "stage"].join(":");
  const [book, draft] = await Promise.all([
    api("coverage", { id: t.id }),
    api("draft", { address }).catch(() => null),
  ]);
  const used = new Map();
  for (const entry of t.plan.items)
    if (row?.id !== entry.id) for (const d of entry.dod) used.set(d.id, entry);
  const obligations = book.outcomes.filter((c) => !used.has(c.id));
  const others = t.plan.items.filter((e) => e.id !== row?.id);
  const write = t.rootWrite || t.write;
  const init = row
    ? { ...row, outcomes: row.dod.map((c) => c.id), method: row.dod[0].method }
    : {
        goal: selection,
        after: [],
        outcomes: [],
        materials: [],
        write: [],
        method: t.check ? "check" : "owner",
      };
  const previous = () => {
    try {
      const data = JSON.parse(draft?.body);
      return data.version === book.version && typeof data.item?.goal === "string" ? data.item : null;
    } catch {
      return null;
    }
  };
  function render(item) {
    let idx = item.materials.length;
    const methods = [...(t.check ? [["check", t.check]] : [["owner", l("ownReview")]]), "independent"];
    dialog(
      l(row ? "replace" : "newStage"),
      (canEdit(t) ? "" : warn(l(planBlock(t) || "waitingPlan"))) +
        (previous() ? button("draftStage", l("draftRestore"), "restore", "linkLine") : "") +
        field(l("title"), input("stageTitle", item.title || "", l("optional"))) +
        field(l("goal"), area("stageGoal", item.goal, l("stageGoal"), 4)) +
        datum("OpenSpec", t.change) +
        head("outcomes") +
        (obligations.length
          ? hint(l("separateChoice")) +
            obligations
              .map(
                (c, i) =>
                  '<section class="workRow">' +
                  checklist(
                    "out-" + i,
                    c.name + " · " + c.platform,
                    item.outcomes.includes(c.id),
                    "outcome",
                    row?.dod.some((x) => x.id === c.id),
                  ) +
                  "<details><summary>DoR / DoD</summary>" +
                  c.inputs.map(hint).join("") +
                  term(c) +
                  "</details></section>",
              )
              .join("")
          : warn(l(book.outcomes.length ? "noAssignments" : "noConditions"))) +
        field(l("method"), select("stageMethod", methods, item.method)) +
        (others.length
          ? head("after") +
            others
              .map((e, i) =>
                checklist("dep-" + i, e.title, item.after.includes(e.id), "dep", row?.after.includes(e.id)),
              )
              .join("")
          : "") +
        (t.route === "auto"
          ? warn(l("trustedPlan"))
          : write.length
            ? head("write") +
              write
                .map((path, i) => checklist("target-" + i, path, item.write.includes(path), "stageWrite"))
                .join("")
            : hint(l("readonly"))) +
        head("stageContext") +
        '<div id="materials">' +
        item.materials.map(material).join("") +
        "</div>" +
        button("addMaterial", l("addMaterial"), "plus", "linkLine") +
        hint(l("waitMaterials")),
      button("plan", l("back")) +
        (draft && !state.services.disabled.includes("drafts") ? button("saveStage", l("saveDraft")) : "") +
        (canEdit(t) && obligations.length
          ? button("addStage", l(row ? "replace" : "add"), "plus", "subButton") +
            (!t.focus && !row ? button("addStage", l("addRun"), "play", "mainButton", "data-start") : "")
          : ""),
      "editStage",
    );
    $("#materials").oninput = (e) => {
      if (e.target.type === "checkbox") return;
      const row = e.target.closest(".material");
      delete row.dataset.version;
      row.querySelector(".excerpt").replaceChildren();
    };
    actions.previewExcerpt = async (el) => {
      const row = el.closest(".material");
      const value = () => ({
        path: row.querySelector('[id^="path-"]').value.trim(),
        offset: Number(row.querySelector("[type=number]").value),
        required: row.querySelector("[type=checkbox]").checked,
      });
      const selected = value();
      const reply = await api("material", { id: t.id, material: selected });
      if (!row.isConnected || value().path !== selected.path || value().offset !== selected.offset) return;
      row.dataset.version = reply.material.version;
      row.querySelector(".excerpt").innerHTML =
        datum(l("sourceVersion"), reply.material.version.slice(0, 12)) + raw(reply.excerpt);
    };
    actions.addMaterial = () => {
      $("#materials").insertAdjacentHTML("beforeend", material({}, idx));
      $("#path-" + idx++).focus();
    };
  }
  actions.draftStage = () => render(previous());
  actions.removeMaterial = (el) => el.closest(".material").remove();
  const read = () => ({
    title: $("#stageTitle").value,
    goal: $("#stageGoal").value,
    method: $("#stageMethod").value,
    outcomes: obligations.filter((x, i) => $("#out-" + i).checked).map((x) => x.id),
    after: others.filter((x, i) => $("#dep-" + i).checked).map((x) => x.id),
    write: t.route === "auto" ? write : write.filter((x, i) => $("#target-" + i).checked),
    materials: $$(".material").map((el) => ({
      path: el.querySelector('[id^="path-"]').value.trim(),
      offset: Number(el.querySelector("[type=number]").value),
      version: el.dataset.version || undefined,
      required: el.querySelector("[type=checkbox]").checked,
    })),
  });
  const save = async (body) => {
    const reply = await api("draft", { address, body, request: uid(), revision: draft.revision });
    draft.revision = reply.revision;
    draft.body = body;
  };
  actions.saveStage = async () => {
    await save(JSON.stringify({ version: book.version, item: read() }));
    toast(l("draftStored"));
    close();
  };
  actions.addStage = async (el) => {
    const item = read();
    if (!item.goal.trim() || !item.outcomes.length) throw Error(l("error_plan"));
    await commit(t, row ? "replace" : "add", {
      specVersion: book.version,
      node: row?.id || "",
      item,
      start: el.hasAttribute("data-start"),
    });
    if (draft?.body) await save("").catch(() => toast(l("draftConflict")));
  };
  render(init);
}
actions.newStage = () => editStage(state.current);
actions.fromSelection = () => editStage(state.current, null, window.getSelection().toString().slice(0, 4000));
