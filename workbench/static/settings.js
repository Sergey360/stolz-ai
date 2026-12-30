import { connections, describeConnection } from "./readiness.js";
import { apiSettings } from "./api-models.js";
import { teamSettings } from "./teams.js";
import { l, language, number, date, available } from "./locale.js";
import {
  $,
  $$,
  actions,
  api,
  button,
  close,
  confirm,
  datum,
  dialog,
  esc,
  feedback,
  field,
  hint,
  hooks,
  icon,
  input,
  requestFor,
  select,
  setting,
  state,
  toast,
  warn,
} from "./widgets.js";

const yes = (b) => l(b ? "yes" : "no");
const primaryKeys = ["connectionId", "agentProfile", "route", "answerBy", "models", "window", "split", "reviewer"];
let draft,
  once,
  initial,
  tab,
  models = null;
const flat = (values) => Object.fromEntries(primaryKeys.map((k) => [k, values[k]]));
const managed = (item) => item.route !== "manual" &&
  !["manual", "gigacode"].includes(item.connectionId || item.connection?.id || "gigacode");
export function agentLabel(item) {
  if (item.route === "manual") return l("manual");
  const key = item.connectionId || item.connection?.id || "gigacode";
  return item.connection?.label || state.services.connections?.find((row) => row.id === key)?.label ||
    (key === "gigacode" ? "GigaCode CLI" : key);
}
export function modeLabel(item) {
  return managed(item)
    ? [agentLabel(item), item.agentProfile?.recipient].filter(Boolean).join(" · ")
    : l(item.route);
}
export function modelText(choice) {
  if (choice === "inherit") return l("inherit");
  return choice?.id ? [choice.id, choice.effort].filter(Boolean).join(" · ") : l("native");
}
export function routeText(t) {
  return [
    modeLabel(t),
    t.models?.primary?.id,
    t.models?.primary?.effort,
    t.answerBy === "agent" ? l("delegate") : "",
    t.reviewer?.enabled && ["code", "agent"].includes(t.mode) ? l("codeReview") : "",
  ]
    .filter(Boolean)
    .join(" · ");
}
const tabs = (list) =>
  '<div class="subtabs">' +
  list.map((k) => button("settingsTab", l(k), "", k === tab ? "selected" : "", "data-tab=" + k)).join("") +
  "</div>";
const grid = (...elems) => '<div class="grid">' + elems.join("") + "</div>";
const numeric = (id, value, min, max) =>
  input(id, value, "", 'type="number" step="1" min="' + min + '" max="' + max + '" required');

function windowForm(x) {
  return (
    field(
      l("compression"),
      select("windowMode", [["cli", l("byCli")], "suggest", ["auto", l("automatic")]], x.mode),
    ) +
    grid(
      field(l("suggestAt"), numeric("lowMark", x.suggest, 1, 98)),
      field(l("autoAt"), numeric("highMark", x.auto, 2, 99)),
    ) +
    hint(l("windowHelp")) +
    hint(l("noCompress"))
  );
}
function readWindow() {
  const cfg = {
    mode: $("#windowMode").value,
    suggest: Number($("#lowMark").value),
    auto: Number($("#highMark").value),
  };
  if (
    !Number.isInteger(cfg.suggest) ||
    !Number.isInteger(cfg.auto) ||
    cfg.suggest < 1 ||
    cfg.auto > 99 ||
    cfg.suggest >= cfg.auto
  )
    throw Error(l("invalidThreshold"));
  return cfg;
}
function connectionForm() {
  const choices = (state.services.connections || []).map((row) => [row.id, row.label]);
  const key = draft.connectionId || "gigacode";
  const selector = field(l("agentConnection"),
    select("connectionId", [...choices, ["manual", l("manual")]], key)) +
    (key === "manual" ? "" : '<p class="small" id="rdConnection" role="status"></p>' +
      (once ? "" : button("settingsTab", l("rdConnections"), "sliders", "linkLine", "data-tab=rdConnections")));
  if (managed(draft)) {
    const recipient = draft.agentProfile;
    return selector +
      (recipient
        ? datum(l("agentRecipient"), recipient.recipient + " · " + recipient.version) + hint(l("agentData"))
        : hint(l(key === "qwen" ? "qwenHelp" : "agentHelp"))) +
      (key === "qwen" && recipient ? hint(l("qwenScope")) : "") +
      button("loadModels", l("checkAgent"), "restore", "subButton");
  }
  return selector + field(l("route"),
    select("route", ["cli", "auto", "acp", "steps", "manual"], draft.route)) +
    (draft.route === "auto"
      ? warn(l("scopeAuto"))
      : draft.route === "acp"
        ? warn(l("acpCaution"))
        : hint(l(draft.route === "manual" ? "noAgent" : "projectData")));
}
function general() {
  return (
    (once
      ? ""
      : field(
          l("language"),
          select(
            "language",
            [
              ["ru", "Русский"],
              ["en", "English"],
            ],
            draft.language,
          ),
        ) + hint(l("languageSoon")) +
        field(l("scale"), select("scale", [100, 125, 150].map((n) => [n, n + "%"]), draft.scale)) +
        hint(l("scaleHelp"))) +
    connectionForm() +
    field(
      l("split"),
      select("split", [["manual", l("byHand")], "suggest", ["auto", l("automatic")]], draft.split),
    ) +
    hint(l("splitHelp")) +
    button("toRoles", l("roles") + " · " + modelText(draft.models.primary), "sliders", "linkLine") +
    hint(l(once ? "oneTask" : "defaultHelp"))
  );
}

function modelField(role) {
  const agent = role !== "primary",
    v = (role === "reviewAgent" ? draft.reviewer.model : draft.models[role]) || {};
  const selected = v === "inherit" ? "=" : v.id ? "@" + v.id : "",
    list = Array.isArray(models) ? models : [];
  const found = list.find((m) => m.id === v.id);
  const known = !(v.id && models && (!found || (v.effort && !found.efforts?.includes(v.effort))));
  const choices = [
    ...(agent ? [["=", l("inherit")]] : []),
    ["", l("native")],
    ...(v.id && !found ? [["@" + v.id, v.id]] : []),
    ...list.map((row) => ["@" + row.id, row.id]),
  ];
  const efforts = [...(found?.efforts || [])];
  if (v.effort && !efforts.includes(v.effort)) efforts.push(v.effort);
  return (
    grid(
      field(l(role), select(role + "Model", choices, selected)),
      efforts.length
        ? field(
            l("effort"),
            select(role + "Effort", [["", l("default")], ...efforts.map((e) => [e, e])], v.effort || ""),
          )
        : "",
    ) + (known ? "" : warn(l("changed")))
  );
}
function reviewerForm() {
  const available = ["cli", "auto"].includes(draft.route) &&
    !["review", "subagent", "steps", "cli", "read", "verify", "finish"].some((op) =>
      state.services.disabled.includes(op),
    );
  const { enabled, rounds } = draft.reviewer;
  const toggle = field(
    l("codeReview"),
    select("reviewEnabled", [["off", l("reviewOff")], ["on", l("reviewOn")]],
      enabled ? "on" : "off", !available && !enabled ? "disabled" : ""),
  );
  return "<hr>" + (enabled
    ? grid(toggle, field(l("reviewRounds"),
        select("reviewRounds", [1,2,3,4,5].map((n) => [n, number(n)]), rounds))) + modelField("reviewAgent")
    : toggle) +
    (available ? hint(l(managed(draft) ? "agentReview" : "reviewHelp")) : warn(l("reviewUnavailable")));
}
function roles() {
  return (
    datum(l("agentConnection"), modeLabel(draft)) +
    field(
      l("by"),
      select(
        "answerBy",
        [
          ["user", l("myself")],
          ["agent", l("delegate")],
        ],
        draft.answerBy,
      ),
    ) +
    modelField("primary") +
    (draft.answerBy === "agent" ? modelField("delegate") : "") +
    reviewerForm() +
    (state.services.disabled.includes("models") && !managed(draft)
      ? warn(l("disabled"))
      : button("loadModels", l("models"), "restore", "subButton")) +
    hint(l(managed(draft) ? "agentHelp" : "catalogHelp")) +
    (draft.models.primary?.id && ["acp", "manual"].includes(draft.route) ? warn(l("invalidChoice")) : "")
  );
}
function readRole(key) {
  const el = $("#" + key + "Model");
  if (!el) return;
  const id = el.value;
  const effort = $("#" + key + "Effort")?.value;
  const old = key === "reviewAgent" ? draft.reviewer.model : draft.models[key];
  const choice =
    id === "="
      ? "inherit"
      : !id
        ? {}
        : { id: id.slice(1), ...(effort && old.id === id.slice(1) ? { effort } : {}) };
  if (key === "reviewAgent") draft.reviewer.model = choice;
  else draft.models[key] = choice;
}
let later = false, choosing = false;

export function drawShortcutOffer() {
  const box = $("#shortcutOffer");
  box.hidden = !state.services.shortcutOffer || later;
  if (box.hidden || box.dataset.language === language()) return;
  box.dataset.language = language();
  box.innerHTML =
    '<span>' + esc(l("deskOffer")) + '</span><div class="row wrap">' +
    button("createShortcuts", l("deskCreate"), "plus", "subButton") +
    button("laterShortcuts", l("deskLater")) +
    button("hideShortcuts", l("deskDismiss")) +
    "</div>";
}

async function shortcutChoice(action) {
  if (choosing) return;
  choosing = true;
  try {
    const payload = action === "create" ? { action, confirmed: true } : { action };
    const { status } = await api("desktop-shortcuts", payload);
    const key = {
      installed: "deskDone", hidden: "deskHidden", conflict: "deskConflict",
      unavailable: "deskUnavailable", partial: "deskPartial", failed: "deskFailed",
    }[status] || "deskFailed";
    const text = l(key) + (["conflict", "unavailable"].includes(status) ? " " + l("deskManual") : "");
    const out = $("#deskStatus");
    if (out) out.textContent = text;
    if (["installed", "hidden", "partial"].includes(status)) {
      if (status === "partial") later = true;
      else state.services.shortcutOffer = false;
      drawShortcutOffer();
      if (!out) toast(text);
    } else if (!out) feedback(text);
  } finally {
    choosing = false;
  }
}
actions.createShortcuts = () => shortcutChoice("create");
actions.hideShortcuts = () => shortcutChoice("dismiss");
actions.laterShortcuts = () => {
  later = true;
  drawShortcutOffer();
};

function runtime() {
  const s = state.services;
  return (
    datum(l("version"), "Stolz AI " + s.version) +
    datum(l("private"), s.home) +
    "<h3>" + esc(l("deskTitle")) + "</h3>" +
    hint(l("deskHint")) +
    button("createShortcuts", l("deskCreate"), "plus", "subButton") +
    '<p role="status" id="deskStatus"></p><hr>' +
    datum(l("activeTasks"), number(Object.keys(s.active).length)) +
    datum(l("stepLimit"), number(s.limit)) +
    datum(l("resets"), number(s.maxRestarts)) +
    (s.pendingTrees?.length
      ? warn(l("pendingTrees")) + s.pendingTrees.map((x) => datum(x.branch, x.path || x.source)).join("")
      : "") +
    field(
      l("pool"),
      '<span class="row">' +
        numeric("workers", s.workers, 1, s.maxWorkers) +
        button("saveWorkers", l("apply"), "", "subButton") +
        "</span>",
    ) +
    hint(l("workerHelp")) +
    (s.connections || []).filter((c) => c.login && c.id !== "gigacode").map((c) =>
      "<h3>" + esc(c.label) + "</h3>" + hint(l("signInCli")) +
      button("signed", l("signedIn"), "check", "subButton", "data-agent=" + esc(c.id)),
    ).join("") +
    "<h3>GigaCode CLI</h3>" +
    hint(l("probeHelp")) +
    '<div class="row wrap">' +
    button("probe", l("probe"), "restore", "subButton") +
    (s.login ? button("signed", l("signedIn"), "check", "mainButton") : "") +
    "</div>" +
    hint(l("sampleHelp")) +
    '<div class="row wrap">' +
    button("sample", l("sample")) +
    button("sample", l("sampleAcp"), "", "", "data-acp") +
    '</div><div id="probeResult" role="status"></div><hr>' +
    hint(l("dataLocal")) +
    button("stop", l("shutdown"), "pause", "danger subButton")
  );
}
function capture() {
  if (tab === "general") {
    if (!once) {
      draft.language = $("#language").value;
      draft.scale = Number($("#scale").value);
    }
    const selected = $("#connectionId").value;
    if (selected !== draft.connectionId) {
      draft.connectionId = selected;
      draft.route = selected === "manual" ? "manual" : "cli";
      draft.agentProfile = null;
      draft.models = { primary: {}, delegate: "inherit" };
      draft.reviewer.model = "inherit";
      models = null;
      if (selected === "manual") {
        draft.reviewer.enabled = false;
        draft.answerBy = "user";
      }
    } else if ($("#route")) {
      draft.route = $("#route").value;
      draft.connectionId = draft.route === "manual" ? "manual" : "gigacode";
    }
    draft.split = $("#split").value;
  } else if (tab === "roles") {
    draft.answerBy = $("#answerBy").value;
    readRole("primary");
    readRole("delegate");
    readRole("reviewAgent");
    draft.reviewer.enabled = $("#reviewEnabled").value === "on";
    if ($("#reviewRounds")) draft.reviewer.rounds = Number($("#reviewRounds").value);
    if (draft.answerBy === "user") draft.models.delegate = "inherit";
  } else if (tab === "window") draft.window = readWindow();
}
function render() {
  const pages = once ? ["general", "roles", "window"] : ["general", "rdConnections", "roles", "teams", "apiModels", "window", "runtime"];
  if (tab === "rdConnections") return connections(tabs(pages));
  if (tab === "apiModels") return apiSettings(tabs(pages));
  if (tab === "teams") return teamSettings(tabs(pages));
  dialog(
    l(once ? "options" : "settings"),
    tabs(pages) + { general, roles, window: () => windowForm(draft.window), runtime }[tab](),
    (once ? button("resetSettings", l("reset")) : "") +
      button("dismiss", l("back")) +
      button("saveSettings", l(once ? "apply" : "save"), "check", "mainButton"),
    "settings",
  );
  if (tab === "general") describeConnection(draft.connectionId || "gigacode");
  for (const name of ["connectionId", "route", "answerBy", "primaryModel", "delegateModel", "reviewEnabled", "reviewAgentModel"]) {
    const sel = $("#" + name);
    if (sel)
      sel.onchange = () => {
        capture();
        render();
        $("#" + name)?.focus();
      };
  }
}
export function settings(forTask = false, page = "general") {
  once = forTask;
  initial = state.settings;
  draft = structuredClone(once ? setting() : initial);
  tab = page;
  models = null;
  render();
}
hooks.relabel = () => {
  const modal = $("#modal");
  if (!modal.open) return;
  if (modal.dataset.kind === "initiatives") return hooks.initiativeRelabel();
  if (["confirm", "api", "team", "readiness", "bootstrap"].includes(modal.dataset.kind)) {
    // Closing a safety prompt is preferable to keeping a stale consent action live.
    delete actions.confirm;
    close();
    toast(l("savedElsewhere"));
  } else if (modal.dataset.kind === "settings") {
    // Preserve all unsaved controls, including incomplete numeric input.
    const active = document.activeElement?.id,
      scroll = $("#dialogText").scrollTop;
    const values = $("#dialogText input,#dialogText select").map((el) => [el.id, el.value]);
    render();
    for (const [id, value] of values)
      if (id && document.getElementById(id)) document.getElementById(id).value = value;
    if (active) document.getElementById(active)?.focus({ preventScroll: true });
    $("#dialogText").scrollTop = scroll;
    feedback(l("savedElsewhere"));
  }
};
hooks.teamOptions = () => settings(false, "teams");
actions.apiOptions = () => settings(false, "apiModels");
actions.connections = () => settings(false, "rdConnections");
actions.rdAdd = () => {
  tab = "apiModels";
  render();
};
hooks.selectCLI = (key, verified) => {
  if (key !== draft.connectionId) {
    draft.route = "cli";
    draft.models = { primary: {}, delegate: "inherit" };
    draft.reviewer.model = "inherit";
  }
  draft.connectionId = key;
  draft.agentProfile = verified.profile || null;
  models = verified.models;
  tab = "general";
  render();
  $("#connectionId").focus();
};
actions.settingsTab = (el) => {
  capture();
  tab = el.dataset.tab;
  render();
};
actions.toRoles = () => {
  capture();
  tab = "roles";
  render();
};
actions.loadModels = async (el) => {
  capture();
  el.disabled = true;
  const title = el.textContent;
  el.textContent = l("loading");
  try {
    const connectionId = managed(draft) ? draft.connectionId : "gigacode";
    const reply = await api("models", { connectionId });
    if (!el.isConnected) return;
    capture();
    if (managed(draft)) {
      if (reply.profile?.connection !== draft.connectionId) throw Error(l("checkFirst"));
      draft.agentProfile = reply.profile;
    }
    models = reply.models;
    render();
    ($("#primaryModel") || $("#connectionId"))?.focus();
  } finally {
    el.disabled = false;
    el.textContent = title;
  }
};
actions.saveSettings = async () => {
  capture();
  if (initial.revision !== state.settings.revision) throw Error(l("savedElsewhere"));
  if (managed(draft) && draft.agentProfile?.connection !== draft.connectionId)
    throw Error(l("checkFirst"));
  if (
    models &&
    [...Object.values(draft.models), draft.reviewer.enabled ? draft.reviewer.model : null].some(
      (v) => v?.id && !models.some((x) => x.id === v.id && (!v.effort || x.efforts?.includes(v.effort))),
    )
  )
    throw Error(l("invalidChoice"));
  if (once) {
    state.override = flat(draft);
    state.conditions.reviewRecipient = false;
    state.conditions.trust = false;
    close();
    hooks.form();
    return;
  }
  const changes = Object.fromEntries(
    Object.entries({ ...flat(draft), language: draft.language, scale: draft.scale }).filter(
      ([k, v]) =>
        JSON.stringify(initial[k]) !== JSON.stringify(v) || (k === "language" && initial.languageFallback),
    ),
  );
  const source = initial;
  let result = state.settings;
  if (Object.keys(changes).length) {
    try {
      result = await api("settings", { values: changes, revision: source.revision });
    } catch (error) {
      if (!error.lost) throw error;
      feedback(l("noticePending"));
      // Resolve an ambiguous response with a read only. Never send the patch twice.
      try {
        result = await api("preferences");
      } catch {
        throw Error(l("unconfirmed"));
      }
      if (
        result.revision <= source.revision ||
        Object.keys(changes).some((k) => JSON.stringify(result[k]) !== JSON.stringify(changes[k]))
      ) {
        await hooks.preferences(result, true);
        throw Error(l("unconfirmed"));
      }
    }
  }
  if (initial === source && $("#modal").dataset.kind === "settings") close();
  await hooks.preferences(result);
  toast(
    l(
      language() !== state.settings.language
        ? "missingLanguage"
        : result.revision < state.settings.revision
          ? "savedElsewhere"
          : "saved",
    ),
  );
};
actions.resetSettings = () => {
  state.override = null;
  state.conditions.reviewRecipient = false;
  state.conditions.trust = false;
  close();
  hooks.form();
};
actions.stop = async () => {
  // A missing safety explanation must disable confirmation even while discovery is running.
  if (!available("shutdown", "shutdownHelp")) return confirm("shutdown", "", null);
  await api("can-stop");
  confirm(
    "shutdown",
    l("shutdownHelp"),
    async () => {
      await api("quit", { confirmed: true });
      close();
      state.stopped = true;
      hooks.stop();
    },
    datum(l("private"), state.services.home),
  );
};
actions.saveWorkers = async () => {
  const result = await api("workers", { count: Number($("#workers").value) });
  state.services.workers = result.workers;
  toast(l("saved"));
  await hooks.refresh();
};
actions.signed = async (el) => {
  await api("signed-in", { connectionId: el.dataset.agent || "gigacode" });
  close();
  await hooks.refresh(true);
};
async function diagnostic(route) {
  if (route && !available("sampleHelp")) throw Error(l("noExplanation"));
  const target = $("#probeResult");
  target.innerHTML = hint(l("loading"));
  try {
    const res = route ? await api("dialog", { route, sendSynthetic: true }) : await api("probe");
    target.innerHTML = route
      ? hint(l(res.resumed ? "restored" : "unverified"))
      : datum(res.name, res.version + " · ACP " + res.acp) +
        datum(l("sessionLoad"), yes(res.load)) +
        datum(l("sessionResume"), yes(res.resume)) +
        datum(l("sessionList"), yes(res.list));
  } catch (e) {
    target.innerHTML = warn(e.message);
  }
}
actions.sample = (el) => diagnostic(el.hasAttribute("data-acp") ? "acp" : "cli");
actions.probe = () => diagnostic("");

export function reading(task) {
  const x = task.window || {};
  if (x.status === "stale" || (x.at && Date.now() / 1000 - x.at > 180)) return { title: l("stale") };
  if (!["estimated", "exact"].includes(x.status)) return { title: l("windowMissing") };
  const estimated = x.status === "estimated";
  return {
    title: l(estimated ? "estimate" : "exact"),
    percent: (estimated ? "≈" : "") + number(x.percent) + " %",
    estimated,
  };
}
export function capabilities(t) {
  return (
    Object.values(t.capabilities || {})
      .map(
        (v) =>
          "<h3>" +
          esc(l(v.role)) +
          "</h3>" +
          datum(agentLabel(t), v.version || l("unknown")) +
          datum(l("route"), v.channel) +
          datum(managed(t) ? l("agentUsage") : "get_context_usage", yes(v.usage)) +
          datum(l("model"), yes(v.models)) +
          datum(l("effort"), yes(v.effort)) +
          datum(l("verifiedChannel"), l(v.compress ? "confirmed" : "unverified")),
      )
      .join("") || hint(l("noDisplay"))
  );
}
export function contextDialog() {
  if (!state.current) {
    settings(true, "window");
    return;
  }
  const t = state.current,
    info = reading(t),
    x = t.window || {},
    policy = t.windowPolicy || { mode: "cli", suggest: 70, auto: 80 };
  const editable = !(state.services.active[t.id] || t.released || t.exerciseKind || t.state === "cancelled");
  dialog(
    l("window"),
    (info.percent
      ? datum(info.title, info.percent) +
        datum(l("window"), number(x.used) + " / " + number(x.size)) +
        datum(l("windowData"), date(x.at, true)) +
        (info.estimated ? hint(l("windowStatus")) : "")
      : hint(info.title)) +
      datum(l("remaining"), number(Math.max(0, state.services.limit - t.steps))) +
      (t.inputBytes ? datum(l("inputBudget"), number(t.inputBytes)) : "") +
      (t.sessionHint ? datum(l("session"), t.sessionHint + "…") : "") +
      '<fieldset class="plain" ' +
      (editable ? "" : "disabled") +
      ">" +
      windowForm(policy) +
      "</fieldset>" +
      "<details><summary>" +
      esc(l("optionalFeatures")) +
      "</summary>" +
      capabilities(t) +
      "</details>",
    (editable && x.notice && info.percent ? button("dismissWindow", l("dismiss")) : "") +
      button("dismiss", l("close")) +
      (editable ? button("saveWindow", l("apply"), "check", "mainButton") : ""),
    "context",
  );
  const save = async (data) => {
    await api("window", { ...requestFor(t), ...data });
    close();
    await hooks.refresh(true);
  };
  actions.saveWindow = () => save({ window: readWindow() });
  actions.dismissWindow = () => save({ notice: x.notice });
}
actions.context = contextDialog;
