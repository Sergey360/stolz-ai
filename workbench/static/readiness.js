// Inventory never asks a provider to sign in or generate content. A probe
// has a separate, one-use preview, scoped to this dialog and its recipient.
import { date, l } from "./locale.js";
import {
  $, $$, actions, api, box, button, copy, datum, dialog, esc, feedback,
  field, hint, hooks, ib, icon, input, select, state, warn,
} from "./widgets.js";

const status = (code) => l("rd_" + code);
const installed = (r) => ["configured", "pinned", "found", "choose", "changed"].includes(r.status);
const roles = { planner: "rdPlanner", documentation: "rdDocs" };
const roleName = (role) => l(roles[role] || role);
const action = (r, name, key, symbol = "", cls = "", more = "") =>
  button(name, l(key), symbol, cls, `data-key="${esc(r.key)}" ${more}`);
let snapshot, tabList, timer, request = 0, refresh = false;
const visible = () => $("#modal").open && $("#modal").dataset.kind === "readiness";
const target = (row) => ({ key: row.key, generation: row.generation });
const rowFor = (el) => snapshot.entries.find((r) => r.key === el.dataset.key);

function summary(row) {
  if (row.running) return status("running");
  if (row.login) return status("signin");
  if (!row.canCheck && ["found", "pinned", "configured"].includes(row.status)) return status("blocked");
  if (!row.canCheck) return status(row.status);
  const proof = [row.probe, row.catalog].filter(Boolean).sort((a, b) => b.at - a.at)[0];
  return proof ? status(proof.stale || proof.code) + " · " + date(proof.at, true) : status(row.status);
}

function offer() {
  const box = $("#providerOffer");
  if (!box) return;
  const show = snapshot && !snapshot.dismissed && snapshot.automatic && snapshot.enabled &&
    !state.current && !state.project && !state.tasks.size;
  box.hidden = !show;
  if (!show) return;
  const found = snapshot.entries.filter(installed).map((r) => r.label);
  box.innerHTML = `<div class="rdWelcomeTitle">${icon("sliders")}<strong>${esc(l("rdWelcome"))}</strong>
    ${ib("hideProviderOffer", l("rdLater"), "close")}</div>
    <div class="rdFound">${found.length ? found.map((v) => `<span>${esc(v)}</span>`).join("") : esc(l("rdEmpty"))}</div>
    ${hint(l("rdFirst"))}${button("connections", l("rdReview"), "arrow", "linkLine")}`;
}

export function startDiscovery() {
  const revision = ++request;
  api("readiness-list", { details: false }).then((view) => {
    if (revision !== request) return;
    snapshot = view;
    offer();
  }).catch(() => {}); // The workspace remains usable even with no inventory.
}
hooks.providerOffer = offer;
actions.hideProviderOffer = async () => {
  const { revision } = await api("readiness-options",
    { action: "dismissed", value: true, revision: snapshot.revision });
  snapshot = { ...snapshot, revision, dismissed: true };
  offer();
};

export function describeConnection(key) {
  const el = $("#rdConnection");
  if (!el || key === "manual") return;
  api("readiness-list", { details: false }).then(({ entries }) => {
    const row = entries.find((r) => r.key === key);
    if (!row || !el.isConnected) return;
    el.textContent = summary(row);
    el.dataset.key = key;
  }).catch(() => {});
}

function evidence(row, name) {
  const item = row[name];
  if (!item) return "";
  const probe = name === "probe";
  const detail = probe ? [roleName(item.role), item.model, item.effort].filter(Boolean).join(" · ") : item.count;
  const heading = l(probe ? "rdProbe" : "rdCatalogTitle") + " · " + detail;
  const msg = item.code === "unknown" ? item.code : item.stale || item.code;
  const ok = msg === "answered" || msg === "catalog";
  const caution = !ok && !item.stale;
  return `<div class="rdEvidence${ok ? " ok" : caution ? " rdWarn" : ""}">
    <div class="rdLine"><strong>${esc(heading)}</strong><time>${esc(date(item.at, true))}</time></div>
    ${esc(status(msg))}</div>`;
}

function installation(row) {
  if (row.kind !== "cli" || row.fixed || row.status === "blocked") return "";
  const k = row.key;
  const choices = row.choices.map((item) => {
    const manual = item.source === "manual";
    const source = manual ? l("rdFile") : item.source;
    const label = [source, item.file, item.id.slice(0, 7)].join(" · ");
    const select = item.id === row.selected && row.pinned
      ? `<small class="ok">${esc(l("rdSelected"))}</small>`
      : action(row, "rdChoose", "rdPin", "pin", "subButton", `data-id="${item.id}"`);
    return `<div class="rdLine"><code>${esc(label)}</code>${select}</div>`;
  });
  const title = l(row.choices.length ? "rdLocate" : "rdManual");
  return `<details class="rdProgram" ${row.status === "choose" ? "open" : ""}><summary>${esc(title)}</summary>
    ${choices.join("")}${hint(l("rdInstall"))}
    ${field(l("rdFile"), input("rdPath-" + k, "", "", 'spellcheck="false" maxlength="4096"'))}
    <div class="rdActions">${action(row, "rdPin", "rdPin", "pin", "subButton")}
    ${row.pinned ? action(row, "rdReset", "rdReset") : ""}</div></details>`;
}

function modelControls(row) {
  const names = Object.keys(row.models || {});
  if (!row.canCheck || !names.length || !row.roles.length)
    return row.requiresStandalone && row.canCheck ? hint(l("rdSeparate")) : "";
  const model = row.configuredModel || names[0], k = row.key;
  return `<details class="rdModel"><summary>${esc(l("rdProbe"))}</summary>
    ${hint(l("rdMatch"))}
    <div class="rdFields">
    ${field(l("rdStage"), select("rdRole-" + k, row.roles.map((r) => [r, roleName(r)]), row.roles[0]))}
    ${field(l("model"), select("rdModel-" + k, names.map((m) => [m, m]), model))}
    <div class="rdEffort"></div></div>
    ${action(row, "rdPreview", "rdTest", "go", "subButton")}</details>`;
}
function efforts(row, key, last = "") {
  const model = $("#rdModel-" + key);
  if (!model) return;
  const options = row.models[model.value] || [];
  const levels = [["", l("rdDefault")], ...options.map((v) => [v, v])];
  model.closest(".rdFields").querySelector(".rdEffort").innerHTML =
    field(l("effort"), select("rdEffort-" + key, levels, last, options.length ? "" : "disabled"));
}

function card(row) {
  const busy = row.running;
  const primary = row.kind === "cli" && row.key !== "claude" && row.canCheck && row.catalog?.code === "catalog" &&
    !row.catalog.stale && !busy && Object.keys(row.models || {}).length > 0;
  const subtitle = [row.kind === "cli" ? "" : "API · " + row.protocol,
    row.selected && row.choices.find((v) => v.id === row.selected)?.file].filter(Boolean).join(" · ");
  return `<section class="rdCard" id="rdCard-${row.key}" data-generation="${row.generation}">
    <div class="rdLine"><div><strong>${esc(row.label)}</strong><span class="rdType">${esc(subtitle)}</span></div>
    ${busy ? action(row, "rdStop", "rdStop", "pause", "subButton")
      : row.canCheck ? action(row, "rdCheck", "rdCheck", "restore", "subButton") : ""}</div>
    ${row.catalog && !row.catalog.stale && row.canCheck && !row.login ? "" : hint(row.login ? status("signin") :
      !row.canCheck && installed(row) && row.status !== "choose" && row.status !== "changed"
        ? status("blocked") : status(row.status))}
    ${busy ? `<div class="rdLine" role="status">${icon("spinner")}${esc(status("running"))}</div>` : ""}
    ${evidence(row, "catalog")}${evidence(row, "probe")}${row.catalog?.code === "catalog" && !row.probe && !busy ? hint(l("rdNoGenerate")) : ""}
    ${row.key === "claude" ? hint(l(row.isolationRequired ? "spClaudeSetup" : "spClaudeRole")) : ""}
    ${busy ? "" : installation(row) + modelControls(row)}
    ${primary ? action(row, "rdUse", "rdUse", "arrow", "linkLine") : ""}
  </section>`;
}

function draw(view, preserve = false) {
  const values = new Map(), expanded = new Set(), panel = $("#rdList");
  const focus = document.activeElement?.id, top = $("#dialogText").scrollTop;
  if (preserve && panel) {
    for (const card of $$("#rdList .rdCard")) {
      const row = view.entries.find((r) => card.id === "rdCard-" + r.key);
      if (card.querySelector(".rdProgram[open]")) expanded.add(card.id + "rdProgram");
      if (row?.generation !== card.dataset.generation) continue;
      for (const el of card.querySelectorAll("input,select")) values.set(el.id, el.value);
      for (const el of card.querySelectorAll("details[open]")) expanded.add(card.id + el.className);
    }
  }
  snapshot = view;
  offer();
  const found = view.entries.filter(installed);
  const rest = view.entries.filter((r) => !installed(r));
  const content = `<div class="rdLine">
    ${box("rdAuto", l("rdAuto"), view.automatic, view.enabled ? "" : "disabled")}
    ${view.enabled ? button("rdScan", l("rdSearch"), "search", "subButton") : ""}</div>
    ${hint(l("rdNote"))}
    ${found.length ? found.map(card).join("") : hint(l("rdEmpty"))}
    ${rest.length ? `<h3>${esc(l("rdOff"))}</h3>${rest.map(card).join("")}` : ""}
    ${hint(l("rdAge"))}
    <div class="rdActions">${button("rdReport", l("rdCopy"), "copy", "subButton")}
    ${button("rdReload", l("rdRefresh"), "restore", "subButton")}</div>`;
  if (preserve && panel) panel.innerHTML = content;
  else dialog(l("settings"), tabList + `<div id="rdList">${content}</div>`,
    button("dismiss", l("close")) + button("rdAdd", l("rdAPI"), "plus", "mainButton"), "readiness");
  $("#rdAuto").onchange = () => update({ action: "automatic", value: $("#rdAuto").checked }).catch(feedback);
  for (const row of view.entries) {
    const k = row.key, wrap = $("#rdCard-" + k);
    for (const el of wrap.querySelectorAll("details")) {
      if (expanded.has(wrap.id + el.className)) el.open = true;
    }
    for (const el of wrap.querySelectorAll("input,select")) {
      if (values.has(el.id) && (el.tagName !== "SELECT" || [...el.options].some((o) => o.value === values.get(el.id))))
        el.value = values.get(el.id);
    }
    const model = $("#rdModel-" + k);
    if (!model) continue;
    model.onchange = () => efforts(row, k);
    efforts(row, k, values.get("rdEffort-" + k) ?? row.configuredEffort ?? "");
  }
  if (preserve) {
    $("#dialogText").scrollTop = top;
    if (focus) document.getElementById(focus)?.focus({ preventScroll: true });
  }
  watch(view);
}

function watch(view) {
  clearTimeout(timer);
  const busy = view.entries.some((r) => r.running);
  timer = setTimeout(() => {
    if (visible() && $("#rdList")) reload(true, true).catch(feedback);
  }, busy ? 650 : 10000);
}

hooks.connectionsChanged = () => {
  if (visible() && $("#rdList")) {
    clearTimeout(timer);
    timer = setTimeout(() => {
      if (visible() && $("#rdList")) reload(true, true).catch(feedback);
    }, 120);
  } else if ($("#modal").open && $("#rdConnection")?.dataset.key) {
    describeConnection($("#rdConnection").dataset.key);
  } else if (!$("#modal").open && $("#providerOffer") && !state.tasks.size && !state.project)
    startDiscovery();
}

async function reload(preserve = true, quiet = false) {
  const pending = ++request;
  const view = await api("readiness-list", { refresh });
  if (pending !== request || !visible()) return;
  if (quiet && JSON.stringify(view) === JSON.stringify(snapshot)) watch(view);
  else draw(view, preserve);
}

export function connections(tabs) {
  tabList = tabs;
  refresh = false;
  dialog(l("settings"), tabs + hint(l("rdStart")), button("dismiss", l("close")), "readiness");
  reload(false).catch(feedback);
}

async function update(data) {
  const pending = ++request;
  const previous = snapshot;
  await api("readiness-options", { ...data, revision: previous.revision });
  if (!visible() || pending !== request) return;
  if (data.action === "automatic") refresh = false;
  await reload();
}

actions.rdChoose = (el) => update({ action: "pin", key: el.dataset.key, choice: el.dataset.id });
actions.rdPin = (el) => update({
  action: "pin", key: el.dataset.key, path: $("#rdPath-" + el.dataset.key).value.trim(),
});
actions.rdReset = (el) => update({ action: "reset", key: el.dataset.key });
actions.rdReload = () => reload();
actions.rdScan = () => {
  refresh = true;
  return reload();
};
actions.rdReport = async () => copy(JSON.stringify(await api("readiness-report"), null, 2));
actions.rdCheck = async (el) => {
  const row = rowFor(el);
  el.disabled = true;
  try {
    await api("readiness-check", target(row));
    if (visible()) await reload();
  } finally {
    el.disabled = false;
  }
};
actions.rdStop = async (el) => {
  await api("readiness-stop", { id: rowFor(el).running.id });
  if (visible()) await reload();
};
actions.rdUse = async (el) => {
  const row = rowFor(el);
  const verified = await api("readiness-use", target(row));
  if (visible() && el.isConnected) hooks.selectCLI(row.key, verified);
};
actions.rdPreview = async (el) => {
  const row = rowFor(el), k = row.key;
  const preview = await api("readiness-preview", {
    ...target(row), role: $("#rdRole-" + k).value,
    model: $("#rdModel-" + k).value, effort: $("#rdEffort-" + k).value,
  });
  if (!visible() || !el.isConnected) return;
  clearTimeout(timer);
  dialog(l("rdProbe"),
    (preview.uncertain ? warn(status("unknown")) : "") +
    datum(l("rdRecipient"), row.label === preview.recipient ? row.label : row.label + " · " + preview.recipient) +
    datum(l("rdStage"), roleName(preview.role)) + datum(l("model"), preview.model.id) +
    datum(l("effort"), preview.model.effort || l("rdDefault")) +
    '<pre class="rdText">' + esc(preview.request) + "</pre>" + warn(l("rdPay")),
    button("rdReturn", l("back")) + button("rdSend", l("rdSend"), "send", "mainButton"), "confirm");
  actions.rdSend = async (send) => {
    if (!send.isConnected || send.disabled) return;
    send.disabled = true;
    try {
      await api("readiness-run", { ticket: preview.ticket, confirmed: true });
    } finally {
      if (send.isConnected) actions.rdReturn();
    }
  };
};
actions.rdReturn = () => {
  delete actions.rdSend;
  dialog(l("settings"), tabList + hint(l("rdStart")), button("dismiss", l("close")), "readiness");
  reload(false).catch(feedback);
};
