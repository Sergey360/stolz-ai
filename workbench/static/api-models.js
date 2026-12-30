import { available, l, number, date } from "./locale.js";
import * as op from "./studio-actions.js";
import {
  $, $$, actions, api, area, box, button, confirm, copy, datum, dialog, esc, feedback,
  field, hint, hooks, input, requestFor, select, state, toast, uid, warn,
} from "./widgets.js";

const grid = (...fields) => '<div class="grid">' + fields.join("") + "</div>";
const title = (key) => "<h3>" + esc(l(key)) + "</h3>";
const main = (action, key) => button(action, l(key), "", "mainButton");
const dismiss = () => button("dismiss", l("close"));
const protocol = (key) => ({ chat:"Chat Completions", responses:"Responses", messages:"Anthropic Messages",
  effects:"ElevenLabs · Sound Effects" })[key];
const method = (row) => l("api_" + row.auth);
const ref = (row) => ({ profile: row.id, revision: row.revision });
const warning = (code) => warn(l("apiIssue_" + code));
const present = (el) => el.isConnected && $("#modal").open;
const text = (id) => $("#" + id).value.trim();
const newPage = (label, body, footer) => dialog(l(label), body, footer, "api");

// A delayed reply must never replace a different page or bring a dismissed prompt back.
async function receive(el, name, data, show) {
  try {
    const reply = await api("api-" + name, data);
    if (present(el)) await show(reply);
  } catch (error) {
    if (present(el)) feedback(error);
  }
}

function clearKey() {
  const key = $("#apiKey");
  if (key) key.value = "";
}
$("#modal").addEventListener("close", clearKey);
window.addEventListener("pagehide", clearKey);

export function apiSettings(tabs) {
  newPage("settings", tabs + '<div id="apiList" role="status">' + hint(l("loading")) + "</div>", dismiss());
  const list = $("#apiList");
  receive(list, "profiles", {}, ({ profiles, enabled, reviews = [] }) => {
    const charge = (r) => [l("spCharge_"+r.kind),r.group,date(r.created,true),r.receipt.slice(0,8)].join(" · ");
    list.innerHTML = (enabled ? hint(l("apiIntro")) : warn(l("apiDenied"))) +
      (reviews.length ? title("spChargeHeading") + reviews.map((r,i) =>
        '<section class="apiItem">'+hint(charge(r))+
        button("spCharge",l("spChargeCheck"),"","subButton","data-receipt="+i)+"</section>").join("") : "") +
      profiles.map((row, i) => {
        const attr = "data-row=" + i;
        return '<section class="apiItem"><strong>' + esc(row.name) + "</strong>" +
          hint(row.base + " · " + protocol(row.protocol)) +
          hint([row.model || l("apiNoModel"), row.ready ? method(row) : l("apiKeyMissing"),
            l("projects") + " · " + number(Object.keys(row.projects).length)].join(" · ")) +
          '<div class="row wrap">' +
          (enabled ? button("apiEdit", l("apiEdit"), "", "subButton", attr) : "") +
          (enabled && row.ready && row.protocol !== "effects" ? button("apiCatalog", l("apiLoad"), "", "", attr) : "") +
          button("apiDrop", l("apiDrop"), "", "danger", attr) + "</div>" + op.balance(row.balance) +
          op.samples(row, i, enabled) + "</section>";
      }).join("") +
      (enabled ? button("apiAdd", l("apiAdd"), "plus", "mainButton") : "");
    const rowFor = (el) => profiles[Number(el.dataset.row)];
    const back = () => apiSettings(tabs);
    actions.spCharge = (el) => {
      const row = reviews[Number(el.dataset.receipt)];
      confirm("spChargeCheck", l("spChargeHint"), (ok) => receive(ok, "review-charge",
        {receipt:row.receipt,reviewed:true}, back), hint(charge(row)), l("spChargeDone"));
    };
    actions.spTrial = async (el) => {
      const row = rowFor(el), operation = el.dataset.operation;
      const trial = await api("studio-trial-preview", { ...ref(row), operation });
      if (!present(el)) return;
      const request = uid();
      confirm("spTrial", l("spTrialText"), async (ok) => {
        ok.disabled = true;
        const run = await api("studio-trial", { ticket:trial.ticket, request, confirmed:true });
        if (present(ok)) await actions.studioRun({dataset:{id:run.id}});
      }, datum(l("spAction"),op.actionName(operation)) + datum(l("model"),row.model) +
        datum(l("apiRecipient"),row.base) + datum(l("spTrialAgainst"),trial.example) +
        hint(Object.values(trial.inputs).map(v=>v.name+" · "+number(v.size)+" B").join(", ")) +
        op.details(trial.options) + op.actionTerms(operation,row) + hint(l("spVerifySample")) +
        op.balance(trial.balance), l("spTrialAccept"));
    };
    actions.apiAdd = () => editor({}, back);
    actions.apiEdit = (el) => editor(rowFor(el), back);
    actions.apiDrop = (el) => {
      const row = rowFor(el);
      confirm("apiDrop", l("apiDropHint"), (ok) => receive(ok, "drop", ref(row), back),
        datum(l("apiConnection"), row.name) + datum(l("apiRecipient"), row.base));
    };
    actions.apiCatalog = async (el) => {
      const row = rowFor(el);
      el.textContent = l("loading");
      try {
        await receive(el, "catalog", ref(row), (result) => editor(row, back, result));
      } finally {
        if (el.isConnected) el.textContent = l("apiLoad");
      }
    };
  });
}

function rootChoices(row) {
  const roots = new Set([state.project?.root, ...Object.values(row.projects || {})]);
  for (const p of Object.values(state.navigation.projects)) roots.add(p.root);
  for (const t of state.tasks.values()) roots.add(t.source || t.root);
  const items = [...roots].filter(Boolean).map((root, n) =>
    box("apiProject" + n, root, Object.values(row.projects || {}).includes(root),
      'data-root="' + esc(root) + '"'));
  return title("apiPermitted") + (items.length
    ? '<div class="apiRoots">' + items.join("") + "</div>" : hint(l("apiNoProject"))) +
    box("apiDetached", l("stNoScope"), !!row.standalone);
}

function levelSelect(id, levels, value) {
  return select(id, [["", l("apiNoEffort")], ...levels.map((x) => [x, x])], value || "",
    levels.length ? "" : "disabled");
}

function editor(row, back, catalog = null) {
  const models = catalog?.models || {};
  const ids = Object.keys(models);
  const modelList = ids.length ? field(l("apiCatalog"), select("apiPick",
    [["", l("apiSelectModel")], ...ids.map((x) => [x, x])], row.model)) :
    catalog ? warning(catalog.error || "catalog") + hint(l("apiManual")) : "";
  newPage(row.id ? "apiEdit" : "apiAdd",
    grid(field(l("apiName"), input("apiName", row.name, "", "maxlength=80")),
      field(l("apiProtocol"), select("apiProtocol", ["chat", "responses", "messages", "effects"].map((k) =>
        [k, protocol(k)]), row.protocol))) +
    field(l("apiBase"), input("apiBase", row.base, "https://models.example/v1", 'spellcheck="false"')) +
    hint(l("apiAddressHint")) +
    field(l("apiAuth"), select("apiAuth", ["memory", "env", "none"].map((k) =>
      [k, l("api_" + k)]), row.auth)) +
    '<div id="apiLogin"></div>' + modelList +
    grid(field(l("model"), input("apiModel", row.model, "", 'spellcheck="false" maxlength=192')),
      field(l("effort"), '<span id="apiLevel"></span>')) +
    hint(l("apiModelHint")) +
    "<details><summary>" + esc(l("apiLevels")) + "</summary>" +
      field(l("apiLevels"), input("apiLevels", (row.efforts || []).join(", "))) +
      hint(l("apiLevelHint")) + "</details>" +
    '<details id="apiFeatures"><summary>'+esc(l("stCapabilities"))+"</summary>"+
      hint(l("stFeatureHint"))+
      ["vision","pdf","generate"].map((k) => box("apiCap_"+k,l("stCap_"+k),row.features?.includes(k))).join("")+
      '</details><div id="spActions"></div>' + op.allowance(row) + rootChoices(row) + (row.id ? hint(l("apiUpdateHint")) : ""),
    button("apiList", l("back")) + main("apiSave", "save"));
  actions.apiList = back;
  function login() {
    const auth = text("apiAuth");
    const mode = text("apiProtocol");
    const family = (v) => ["chat","responses"].includes(v) ? "openai" : v;
    const reuse = row.ready && row.auth === auth && text("apiBase") === row.base &&
      family(row.protocol) === family(mode);
    $("#apiLogin").innerHTML = auth === "memory" ?
      field(l("apiKey"), input("apiKey", "", reuse ? l("apiKeyKeep") : "",
        'type="password" maxlength=2048 spellcheck="false"')) +
      (reuse ? box("apiForget", l("apiKeyClear")) : "") :
      auth === "env" ? field(l("apiVariable"), input("apiVariable",
        text("apiBase") === row.base ? row.variable : "", "STOLZ_API_KEY_DEMO")) : "";
    if ($("#apiForget")) $("#apiForget").onchange = (event) => {
      clearKey();
      $("#apiKey").disabled = event.target.checked;
    };
  }
  function resetCapabilities() {
    const origin = text("apiProtocol");
    $("#apiFeatures").hidden = !["chat","responses"].includes(origin);
    $("#spActions").innerHTML = op.capabilityChecks({}, origin);
    for (const input of $$("#apiFeatures input")) input.checked = false;
  }
  $("#spActions").innerHTML = op.capabilityChecks(row, text("apiProtocol"));
  $("#apiFeatures").hidden = !["chat","responses"].includes(text("apiProtocol"));
  $("#apiProtocol").onchange = () => {
    resetCapabilities();
    login();
    $("#apiLevels").value = "";
    populate("");
  };
  $("#apiBase").oninput = () => {
    resetCapabilities();
    login();
    if ($("#apiPick")) $("#apiPick").disabled = text("apiBase") !== row.base;
    $("#apiLevels").value = "";
    populate("");
  };
  $("#apiAuth").onchange = login;
  login();

  const levels = () => [...new Set(text("apiLevels").split(",").map((x) => x.trim()).filter(Boolean))];
  const populate = (value) => {
    $("#apiLevel").innerHTML = levelSelect("apiEffort", levels(), value);
  };
  const setModel = (edited = true) => {
    if (edited) resetCapabilities();
    const id = text("apiModel");
    const sameServer = text("apiBase") === row.base;
    const choices = sameServer && Object.hasOwn(models, id) ? models[id] : [];
    const saved = sameServer && id === row.model ? row.efforts : [];
    $("#apiLevels").value = (choices.length ? choices : saved)?.join(", ") || "";
    populate(id === row.model ? row.effort : "");
  };
  $("#apiLevels").oninput = () => populate(text("apiEffort"));
  $("#apiModel").oninput = () => {
    if ($("#apiPick")) $("#apiPick").value = "";
    setModel();
  };
  if ($("#apiPick")) $("#apiPick").onchange = () => {
    $("#apiModel").value = text("apiPick");
    setModel();
  };
  if (row.model && Object.hasOwn(models, row.model) && !row.efforts?.length) setModel(false);
  else populate(row.effort);
  actions.apiSave = (el) => {
    const payload = {
      ...ref(row), name: text("apiName"), base: text("apiBase"), protocol: text("apiProtocol"),
      auth: text("apiAuth"), credential: $("#apiKey")?.value || "", forget: !!$("#apiForget")?.checked,
      variable: $("#apiVariable")?.value.trim() || "", model: text("apiModel"),
      effort: text("apiEffort"), efforts: levels(),
      ...op.extraSettings(), standalone: $("#apiDetached").checked,
      features: ["vision","pdf","generate"].filter((k) => $("#apiCap_"+k).checked),
      roots: $$(".apiRoots input:checked").map((input) => input.dataset.root),
    };
    clearKey();
    return receive(el, "save", payload, () => {
      toast(l("saved"));
      back();
    });
  };
}

export function apiBar(t) {
  const count = t.apiSteps?.total || 0;
  const allowed = ["review", "done", "paused", "blocked", "manual"].includes(t.state) &&
    !t.exerciseKind && !t.released && !t.uncertain && !t.queue?.length && !t.apiSteps?.active;
  if (!count && !allowed) return "";
  return '<div class="reportTools apiBar">' +
    (allowed ? button("apiCompose", l("apiCompose"), "plus") : "") +
    (count ? button("apiHistory", l("apiHistory") + " · " + number(count), "archive") : "") +
    "</div>";
}

actions.apiCompose = () => compose();

function compose(previous = null) {
  const t = state.current;
  const selection = window.getSelection(), flow = $("#flow");
  const fragment = previous ? previous.fragment :
    selection && flow.contains(selection.anchorNode) && flow.contains(selection.focusNode)
      ? selection.toString() : "";
  const target = requestFor(t);
  newPage("apiCompose", '<div id="apiLoading">' + hint(l("loading")) + "</div>", dismiss());
  return receive($("#apiLoading"), "profiles", {}, ({ profiles, enabled }) => {
    const choices = profiles.filter((p) => p.ready && p.protocol !== "effects" && Object.hasOwn(p.projects, t.projectKey));
    if (previous && !choices.some((p) => p.id === previous.profile && p.revision === previous.profileRevision)) {
      newPage("apiCompose", warn(l("api_stale")), dismiss());
      return;
    }
    if (!enabled || !choices.length) {
      newPage("apiCompose", hint(l(enabled ? "apiSetup" : "apiDenied")),
        dismiss() + (enabled ? main("apiOptions", "apiModels") : ""));
      return;
    }
    newPage("apiCompose",
      field(l("apiConnection"), select("apiChoose", choices.map((p) => [p.id, p.name]), previous?.profile)) +
      '<div id="apiTarget"></div>' +
      grid(field(l("model"), input("apiStepModel", "", "", 'maxlength=192 spellcheck="false"')),
        field(l("effort"), '<span id="apiStepLevel"></span>')) +
      field(l("apiInstruction"), area("apiInstruction", previous?.instruction)) +
      field(l("apiInput"), area("apiInput", fragment, "", 7)) + hint(l("apiOnly")),
      dismiss() + main("apiPreview", "apiPreview"));
    const chosen = () => choices.find((row) => row.id === text("apiChoose"));
    function levels() {
      const row = chosen(), matches = text("apiStepModel") === row.model;
      $("#apiStepLevel").innerHTML = levelSelect("apiStepEffort", matches ? row.efforts : [],
        matches ? row.effort : "");
    }
    function choose() {
      const row = chosen();
      $("#apiTarget").innerHTML = hint(row.base + " · " + protocol(row.protocol));
      $("#apiStepModel").value = row.model;
      levels();
    }
    $("#apiChoose").onchange = choose;
    $("#apiStepModel").oninput = levels;
    choose();
    if (previous && chosen().id === previous.profile) {
      $("#apiStepModel").value = previous.model;
      levels();
      $("#apiStepEffort").value = previous.effort;
    }
    $("#apiInstruction").focus();
    actions.apiPreview = (btn) => {
      const row = chosen();
      return receive(btn, "preview", {
        ...target, profile: row.id, profileRevision: row.revision, model: text("apiStepModel"),
        effort: text("apiStepEffort"), instruction: $("#apiInstruction").value, fragment: $("#apiInput").value,
      }, stepPage);
    };
  });
}

function historyPage(id) {
  newPage("apiHistory", '<div id="apiTimeline">' + hint(l("loading")) + "</div>", dismiss());
  const list = $("#apiTimeline");
  return receive(list, "history", { id }, ({ items }) => {
    list.innerHTML = items.map((item) => {
      const summary = [
        date(item.created, true), item.name, item.model, l("api_" + item.state),
        item.delivery ? l("apiDelivery_" + item.delivery) : "",
      ].filter(Boolean).join(" · ");
      return button("apiView", summary, "", "apiItem", 'data-step="' + esc(item.step) + '"');
    }).join("");
  });
}

actions.apiHistory = () => historyPage(state.current.id);
actions.apiView = (el) => receive(el, "step", { step: el.dataset.step }, stepPage);

const raw = (value) => '<pre class="apiText" dir="auto">' + esc(value) + "</pre>";
function stepPage(item) {
  if (item.delivery && state.view === item.task) hooks.refresh(true).catch(feedback);
  const { step, response, delivery } = item;
  const preview = item.state === "preview";
  const waiting = ["connecting", "sending"].includes(item.state);
  const target = datum(l("apiConnection"), item.name) + datum(l("apiRecipient"), item.endpoint) +
    datum(l("apiProtocol"), protocol(item.protocol)) + datum(l("apiAuth"), method(item)) +
    datum(l("model"), item.model) + datum(l("effort"), item.effort || l("apiNoEffort")) +
    op.balance(item.balance) + datum(l("revision"), item.revision) + (item.node ? datum(l("stage"), item.node) : "");
  const inputs = title("apiInstruction") + raw(item.instruction) + title("apiInput") + raw(item.fragment);
  const info = datum(l("apiStatus"), l("api_" + item.state)) +
    (item.error ? warning(item.error) : "") + (item.state === "unknown" ? warn(l("apiUnknown")) : "") +
    (waiting ? hint(l("apiHelpWait")) : "");
  const output = response ? title("result") + raw(response.text) +
    (item.usage?.tokens != null ? datum(l("stTokens"),number(item.usage.tokens)) : "") +
    (item.usage?.usd ? datum(l("stReportedCost"),item.usage.usd+" USD") : hint(l("stCostUnknown"))) +
    datum(l("apiReported"), response.reportedModel || l("apiUnreported")) +
    datum(l("apiReportedEffort"), response.reportedEffort || l("apiUnreported")) +
    (delivery ? datum(l("apiDelivery"), l("apiDelivery_" + delivery)) :
      !item.returnable ? hint(l("apiUnavailable")) : "") : "";
  const canSend = preview && available("apiSend", "apiCost", "apiRecipient", "apiInstruction", "apiInput");
  const canReturn = item.returnable && available("apiReturn", "apiReturnHint", "apiConfirm");
  const foot = button("apiBack", l("apiHistory")) +
    (preview || waiting ? button("apiCancel", l(waiting ? "apiStop" : "apiCancel")) : "") +
    (response ? button("apiCopy", l("copy"), "copy") : "") +
    (canReturn ? main("apiReturn", "apiReturn") : "") +
    (waiting || delivery ? button("apiCheck", l("apiRefresh")) : "") +
    (canSend ? button("apiRevise", l("apiRevise")) + main("apiSend", "apiSend") : "");
  newPage(preview ? "apiPreview" : "apiHistory", info + output + target + inputs +
    (preview ? warn(l("apiCost")) : ""), foot);
  actions.apiCopy = () => copy(response.text);
  actions.apiBack = () => historyPage(item.task);
  actions.apiCheck = (el) => receive(el, "step", { step }, stepPage);
  actions.apiCancel = (el) => receive(el, "cancel", { step }, stepPage);
  actions.apiRevise = (el) => receive(el, "cancel", { step }, (updated) => {
    if (updated.state === "cancelled" && updated.task === state.current?.id &&
        updated.revision === state.current.revision && updated.node === (state.current.focus || "")) {
      compose(updated);
    } else stepPage(updated);
  });
  actions.apiSend = async () => {
    if (!canSend) return;
    const payload = { step, confirmed: true };
    stepPage({ ...item, state: "connecting" });
    const check = $("#dialogFoot [data-act=apiCheck]");
    try {
      const result = await api("api-send", payload);
      if (present(check)) stepPage(result);
    } catch (error) {
      if (!present(check)) return;
      await receive(check, "step", { step }, stepPage);
      if (error.lost) feedback(l("apiLost"));
      else feedback(error);
    }
  };
  actions.apiReturn = () => {
    const task = state.current;
    if (!canReturn || task?.id !== item.task) return;
    confirm("apiConfirm", l("apiReturnHint"),
      (ok) => receive(ok, "return", { step, confirmed: true }, stepPage),
      datum(l("agentConnection"), task.connection?.label || "GigaCode CLI") +
      datum(l("prompt"), task.goal) + datum(l("session"), task.sessionHint) +
      datum(l("apiConnection"), item.name) + datum(l("model"), item.model) + raw(response.text));
  };
}
