import { l, language, catalog, available, unavailable } from "./locale.js";
export const $ = (s) => document.querySelector(s),
  $$ = (s) => [...document.querySelectorAll(s)];
export const esc = (s) =>
  String(s ?? "").replace(
    /[&<>"']/g,
    (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c],
  );
export const leaf = (p) => p?.split(/[/\\]/).filter(Boolean).pop() || "";
export const lines = (id) =>
  $(id)
    .value.split(/\r?\n/)
    .map((x) => x.trim())
    .filter(Boolean);
export const option = (v, t = v) => `<option value="${esc(v)}">${esc(t)}</option>`;
if (location.hash) {
  sessionStorage.removeItem("stolz:view");
  sessionStorage.removeItem("stolz:studio");
  sessionStorage.removeItem("stolz:window");
}
const token = location.hash.slice(1) || sessionStorage.getItem("aw-token");
if (token) {
  sessionStorage.setItem("aw-token", token);
  history.replaceState(null, "", "/");
}

export const uid = () => crypto.randomUUID().replaceAll("-", "");
export const state = {
  tasks: new Map(),
  current: null,
  navigation: { projects: {}, revision: 0 },
  view: "",
  project: null,
  info: null,
  mode: "analysis",
  override: null,
  settings: null,
  conditions: {},
  history: [],
  entryAddress: "",
  queue: false,
  stopped: false,
  services: {},
  selectedChange: "",
  scope: null,
};
export const actions = Object.create(null);
export const hooks = {};
export const icon = (id, cls = "") =>
  '<svg class="ico ' + cls + '" aria-hidden="true" viewBox="0 0 24 24"><use href="#i-' + id + '"/></svg>';
export const brand =
  '<span class="botmark"><img class="dayOnly" src="/mark.svg" alt=""><img class="moonOnly" src="/mark-dark.svg" alt=""></span>';
export function button(action, label, symbol = "", cls = "", extra = "") {
  return (
    '<button type="button" class="' +
    cls +
    '" data-act="' +
    action +
    '" ' +
    extra +
    ">" +
    (symbol ? icon(symbol) : "") +
    esc(label) +
    "</button>"
  );
}
export function ib(action, label, symbol, extra = "") {
  return button(
    action,
    "",
    symbol,
    "icon mini",
    'aria-label="' + esc(label) + '" title="' + esc(label) + '" ' + extra,
  );
}
export function datum(name, text) {
  return (
    '<div class="plainRow"><span>' + esc(name) + "</span><strong>" + esc(text ?? "—") + "</strong></div>"
  );
}
export const field = (label, html) => '<label class="field">' + esc(label) + html + "</label>";
export const input = (id, value = "", placeholder = "", attrs = "") =>
  '<input autocomplete="off" id="' +
  id +
  '" value="' +
  esc(value) +
  '" placeholder="' +
  esc(placeholder) +
  '" ' +
  attrs +
  ">";
export const area = (id, value = "", placeholder = "", rows = 3) =>
  '<textarea id="' +
  id +
  '" rows="' +
  rows +
  '" placeholder="' +
  esc(placeholder) +
  '">' +
  esc(value) +
  "</textarea>";
export const select = (id, values, current, attrs = "") =>
  '<select id="' +
  id +
  '" ' +
  attrs +
  ">" +
  values
    .map((value) => {
      let [v, label] = Array.isArray(value) ? value : [value, l(value)];
      return (
        '<option value="' +
        esc(v) +
        '"' +
        (String(v) === String(current) ? " selected" : "") +
        ">" +
        esc(label) +
        "</option>"
      );
    })
    .join("") +
  "</select>";
export const box = (id, label, on = false, attrs = "") =>
  '<label class="row choice"><input type="checkbox" id="' +
  id +
  '" ' +
  (on ? "checked " : "") +
  attrs +
  ">" +
  esc(label) +
  "</label>";
export const hint = (text) => '<p class="small">' + esc(text) + "</p>";
export const warn = (text) => '<p class="inlineStatus warn">' + esc(text) + "</p>";
export const tag = (el, key) => {
  el.title = l(key);
  el.setAttribute("aria-label", l(key));
};
export async function api(name, payload = {}) {
  let r;
  try {
    r = await fetch("/api/" + name, {
      method: "POST",
      headers: { "Content-Type": "application/json", Authorization: "Bearer " + token },
      body: JSON.stringify(payload),
      keepalive: name === "view-cancel" || (name === "draft" && payload.body?.length < 16000),
      signal: AbortSignal.timeout(name.startsWith("view-") ? 6500 : 210000),
    });
  } catch {
    throw Object.assign(Error(l("disconnected")), { lost: true });
  }
  if (r.status === 403) throw Error(l("closed"));
  let body;
  try {
    body = await r.json();
  } catch {
    throw Object.assign(Error(l("unconfirmed")), { lost: true });
  }
  if (!r.ok) {
    const key = "error_" + body.code;
    const message =
      language() === "ru" && body.error
        ? body.error
        : l(Object.hasOwn(catalog, key) ? key : "error_operation");
    const marker = language()==="en" && body.code?.startsWith("share")
      ? body.error?.match(/ ((?:card|[ps]\d{1,2})(?:\.[a-zA-Z]+)?)\.$/)?.[1] : "";
    throw Object.assign(Error(marker ? message+" · "+marker : message), { code: body.code });
  }
  return body;
}

let timer;
export function toast(message) {
  const el = $("#toast");
  clearTimeout(timer);
  el.textContent = message;
  el.hidden = false;
  timer = setTimeout(() => (el.hidden = true), 4500);
}
export function feedback(error) {
  const el = $("#modal").open ? $("#dialogError") : $("#createError") || $("#banner");
  el.hidden = !error;
  el.textContent = error?.message || error || "";
}
export function dialog(title, html, footer = "", kind = "") {
  $("#modalName").textContent = title;
  $("#dialogText").innerHTML = html;
  $("#dialogFoot").innerHTML = footer;
  $("#dialogFoot").hidden = !footer;
  $("#dialogError").hidden = true;
  const modal = $("#modal");
  modal.dataset.kind = kind;
  $("#dialogText").scrollTop = 0;
  if (!modal.open) modal.showModal();
}
export function close() {
  $("#modal").close();
}
export function confirm(key, message, handler, extra = "", label = l(key)) {
  if (!available(key) || !message || message === unavailable() || label === unavailable()) {
    delete actions.confirm;
    dialog(l("noExplanation"), warn(l("missingLanguage")), button("dismiss", l("back")));
    return;
  }
  dialog(
    l(key),
    hint(message) + extra,
    button("dismiss", l("back")) + button("confirm", label, "check", "mainButton"),
    "confirm",
  );
  actions.confirm = handler;
}
export async function copy(text) {
  try {
    await navigator.clipboard.writeText(text);
    toast(l("copied"));
  } catch {
    dialog(l("copy"), area("plainCopy", text, "", 10));
    $("#plainCopy").select();
  }
}
export function requestFor(task = state.current) {
  return { id: task.id, revision: task.revision, generation: task.generation, node: task.focus || "" };
}
export function statusIcon(task) {
  const label =
    {
      paused: "pause",
      done: "done",
      running: "spinner",
      review: "question",
      blocked: "alert",
      queued: "spinner",
      manual: "code",
      cancelled: "close",
      planning: "compose",
    }[task.state] || "info";
  return icon(
    task.question ? "question" : label,
    task.state === "running"
      ? "running"
      : ["review", "blocked", "planning"].includes(task.state)
        ? "ask"
        : "",
  );
}
export function describe(task) {
  if (task.question?.auto) return l("waitingDelegate");
  if (task.question) return task.question.items[0].question;
  if (!task.reason) return "";
  return language() === "ru" ? task.reason : l("error_" + (task.reasonCode || "operation"));
}
export function setting() {
  return state.override || state.settings;
}
export const busy = async (el, fn) => {
  if (el.dataset.locked) return;
  el.dataset.locked = "true";
  el.setAttribute("aria-busy", "true");
  try {
    return await fn();
  } finally {
    delete el.dataset.locked;
    el.removeAttribute("aria-busy");
  }
};
actions.dismiss = close;
actions.copyCode = (el) => copy(el.parentElement.querySelector("code").textContent);
$("#dismiss").onclick = close;
document.addEventListener("click", (event) => {
  const el = event.target.closest("[data-act]");
  if (!el || el.disabled || !actions[el.dataset.act]) return;
  event.preventDefault();
  busy(el, () => actions[el.dataset.act](el, event)).catch(feedback);
});
