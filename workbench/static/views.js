// An explicit destination belongs to this tab, never to the profile's launch hint.
import { $, actions, api, button, esc, hint, hooks, ib, state, tag, uid } from "./widgets.js";
import { l } from "./locale.js";

const VIEW = "stolz:view", BADGE = "stolz:window";
let header = null, number = 0;
const folded = new Map();

function read(key) {
  try {
    return JSON.parse(sessionStorage.getItem(key));
  } catch {
    return null;
  }
}
function write(key, data) {
  try {
    if (data) sessionStorage.setItem(key, JSON.stringify(data));
    else sessionStorage.removeItem(key);
  } catch {
    // The usual single-page workflow can still work without saving the selection.
  }
}

export function paintNumber() {
  const marker = $("#windowNumber");
  marker.hidden = !number;
  if (!number) return;
  marker.textContent = number;
  marker.setAttribute("aria-label", l("windowNumber") + " " + number);
  marker.title = l("windowNumber") + " " + number;
  marker.dataset.color = String((number - 1) % 6);
  const icon = document.querySelector('link[rel="icon"]');
  const href = "/window-" + marker.dataset.color + ".svg";
  if (icon && icon.getAttribute("href") !== href) icon.setAttribute("href", href);
  document.title = number + " · Stolz AI";
}

export async function registerWindow(cursor) {
  if (state.services.windowProtocol !== 1) return null;
  const prev = read(BADGE);
  const binding = prev?.instance === cursor.epoch &&
    prev.profile === state.services.profile && prev.v === 1 && Number.isSafeInteger(prev.number)
    && prev.number > 0 && performance.getEntriesByType("navigation")[0]?.type === "reload"
    ? prev : await api("view-register");
  if (binding.instance !== cursor.epoch || binding.profile !== state.services.profile || binding.v !== 1)
    throw Error(l("closed"));
  number = binding.number;
  header = { v: 1, profile: binding.profile, instance: binding.instance };
  write(BADGE, binding);
  paintNumber();
  updateWindowActions();
  return read(VIEW);
}

export function destination(kind, project, id, node) {
  if (!header) return null;
  return { ...header, kind, ...(project && { project }), ...(id && { id }), ...(node && { node }) };
}

export function rememberView(target, compose = false) {
  // Persist opaque identifiers only. No path, task text or credentials belong here.
  if (!target) return write(VIEW, null);
  const { kind, project, id, node } = target;
  const address = destination(kind, project, id, node);
  if (address && compose && kind === "project") address.compose = true;
  write(VIEW, address);
}

export function isFolded(group) {
  return folded.get(group.key) ?? group.collapsed ?? false;
}
export function fold(group) {
  folded.set(group.key, !isFolded(group));
}

let waiting = null;
export function showEvent(task, expected) {
  waiting = null;
  if (!task?.attention || task.seen || (expected && task.attention !== expected)) return;
  waiting = { id: task.id, event: task.attention, node: task.focus || "" };
  presented();
}
function presented() {
  if (!waiting || document.hidden || !document.hasFocus()) return;
  const notice = waiting;
  requestAnimationFrame(() => {
    if (waiting !== notice || document.hidden || !document.hasFocus() ||
        document.querySelector("dialog[open]") || $("#shell").hidden || state.current?.id !== notice.id ||
        state.selected?.attention !== notice.event ||
        (state.current.focus || "") !== notice.node || (notice.node && state.toRoot)) return;
    waiting = null;
    api("seen", { id: notice.id, event: notice.event }).catch(() => {});
  });
}
window.addEventListener("focus", presented);
document.addEventListener("visibilitychange", presented);
document.addEventListener("close", presented, true);

let launcher, frameReady, prepared = null, opening = null;
const sleep = (ms) => new Promise((ok) => setTimeout(ok, ms));

function launcherFrame() {
  if (frameReady) return frameReady;
  frameReady = new Promise((resolve) => {
    launcher = document.createElement("iframe");
    launcher.hidden = true;
    launcher.title = "Stolz AI";
    launcher.src = "/_stolz/launcher";
    launcher.addEventListener("load", () => resolve(launcher.contentDocument?.forms[0]), { once: true });
    document.body.append(launcher);
  });
  return frameReady;
}

export function windowAction(label, project, id, node, text = false) {
  if (!header) return "";
  const attr = 'data-project="' + esc(project) + '" data-id="' + esc(id) + '" data-node="' + esc(node) + '"';
  return text ? button("openWindow", l("openWindow"), "popout", "linkLine", attr)
    : ib("openWindow", l("openWindow") + " · " + label, "popout", attr);
}

export function updateWindowActions() {
  const add = $("#newWindow"), here = $("#openWindow");
  add.hidden = !header;
  here.hidden = !header || !state.project;
  if (!header) return;
  tag(add, "newWindow");
  tag(here, "openWindow");
  const task = state.current;
  here.dataset.project = state.project?.key || "";
  here.dataset.id = task?.id || "";
  here.dataset.node = !state.toRoot && task?.focus || "";
}

function targetOf(el) {
  if (!header || !el || el.hidden || el.disabled || !el.isConnected) return null;
  if (el.id === "newWindow") return destination("picker");
  const { project, id, node } = el.dataset;
  if (!project) return null;
  return destination(node ? "stage" : id ? "task" : "project", project, id, node);
}
async function status(record, cancel = false) {
  return (await api(cancel ? "view-cancel" : "view-status", { attempt: record.attempt })).status;
}
function revoke(record) {
  if (record) status(record, true).catch(() => {});
}
function prepare(target) {
  const key = JSON.stringify(target);
  if (prepared && prepared.key === key && performance.now() < prepared.until) return prepared;
  revoke(prepared);
  const attempt = uid(), now = performance.now();
  const record = { target, key, attempt, until: now + 10000 };
  record.ready = Promise.all([launcherFrame(), api("view-issue", { target, attempt })])
    .then(([form, ticket]) => {
      if (ticket.attempt !== attempt || !form || !form.relList.contains("noopener") ||
          form.target !== "_blank" || form.action !== location.origin + "/_stolz/open" ||
          form.method !== "post" || !/^[a-zA-Z0-9_-]{43}$/.test(ticket.ticket)) throw Error(l("windowExpired"));
      // Measured from the response, so this deadline is never earlier than
      // the service deadline, even when the first request took several seconds.
      if (!Number.isFinite(ticket.ttl) || ticket.ttl <= 0) throw Error(l("windowExpired"));
      record.expires = performance.now() + ticket.ttl * 1000;
      return { form, ticket: ticket.ticket };
    }).catch((failure) => ({ failure }));
  prepared = record;
  return record;
}

function warm(event) {
  const el = event.target.closest?.('[data-act="openWindow"]');
  if (!el || opening || !event.isTrusted) return;
  const target = targetOf(el);
  if (target) prepare(target);
}
document.addEventListener("pointerover", warm);
document.addEventListener("focusin", warm);
window.addEventListener("pagehide", () => {
  revoke(prepared);
  revoke(opening);
  prepared = opening = null;
});

function fallback(record, retry, error) {
  const pane = document.createElement("dialog");
  pane.id = "windowFallback";
  pane.setAttribute("aria-label", l("openWindow"));
  pane.innerHTML = '<div class="dwrap"><div class="dbody" role="status">' +
    hint(error || l("windowNotOpen")) + '</div><div class="dfoot">' +
    button("keepWindow", l("close")) + button("openHere", l("openHere")) +
    button("retryWindow", l("tryWindow"), "popout", "mainButton") +
    "</div></div>";
  const again = pane.querySelector('[data-act="retryWindow"]');
  const delay = retry ? 0 : (record.expires || 0) - performance.now();
  if (delay > 0) {
    again.disabled = true;
    const timer = setTimeout(() => { again.disabled = false; }, Math.ceil(delay));
    pane.addEventListener("close", () => clearTimeout(timer), { once: true });
  }
  const dismiss = () => pane.close();
  actions.keepWindow = dismiss;
  actions.openHere = async () => {
    try {
      await hooks.openHere(record.target);
      dismiss();
    } catch (e) {
      pane.querySelector(".dbody").textContent = e.message;
    }
  };
  actions.retryWindow = () => {
    dismiss();
    return launch(record.target);
  };
  pane.addEventListener("close", () => pane.remove(), { once: true });
  document.body.append(pane);
  pane.showModal();
}

async function launch(target) {
  if (!target || opening) return;
  const record = opening = prepare(target);
  prepared = null;
  let error;
  try {
    const { form, ticket, failure } = await Promise.race([
      record.ready, sleep(6800).then(() => ({ failure: Error(l("windowExpired")) })),
    ]);
    if (failure) throw failure;
    if (opening !== record || performance.now() >= record.until) throw Error(l("windowExpired"));
    form.elements.attempt.value = record.attempt;
    form.elements.ticket.value = ticket;
    try {
      form.requestSubmit();
    } finally {
      form.elements.ticket.value = "";
      form.elements.attempt.value = "";
    }
    for (const delay of [160, 280, 480, 800, 1350]) {
      await sleep(delay);
      if (opening !== record) return;
      const result = await status(record);
      if (result === "opened") return;
      if (!["ready", "pending"].includes(result)) break;
    }
  } catch (e) {
    if (e.code === "windowTarget") error = l("windowTargetGone");
  } finally {
    if (opening === record) opening = null;
  }
  const last = await status(record, true).catch(() => "unconfirmed");
  if (last !== "opened") fallback(record, last === "cancelled" || last === "expired", error);
}
actions.openWindow = (el) => launch(targetOf(el));
