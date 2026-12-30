import { l, number, date } from "./locale.js";
import {
  $,
  $$,
  actions,
  api,
  button,
  close,
  confirm,
  copy,
  dialog,
  esc,
  feedback,
  hint,
  hooks,
  icon,
  requestFor,
  state,
  tag,
  toast,
  uid,
} from "./widgets.js";

const drafts = new Map();
const input = $("#entry");
let current,
  serial = 0,
  question = null,
  part = 0;

// A reload may lose the response, but the service remembers the request id.
// Persist only an opaque key. Prompts, answers, models and paths stay out of web storage.
function receiptName(model) {
  return "stolz:receipt:" + state.services.profile + ":" + model.address;
}
function remember(model, request) {
  const { method, data } = request;
  const identity = method === "new" ? { request: data.request }
    : method === "control" ? { id: data.id, answerToken: data.answerToken, expected: data.expected, node: data.node }
    : { id: data.id, token: data.token };
  try {
    sessionStorage.setItem(
      receiptName(model),
      JSON.stringify({
        method,
        data: identity,
        draftRevision: model.saved === model.body ? model.revision : null,
      }),
    );
  } catch {}
}
function restoreReceipt(model) {
  try {
    const saved = JSON.parse(sessionStorage.getItem(receiptName(model)));
    if (!saved || !["new", "message", "control"].includes(saved.method)) return;
    if (saved.method !== "new" && saved.data.id !== state.current?.id) return;
    if (saved.method === "control" && saved.data.expected !== model.form?.id) return;
    const token = saved.data.request || saved.data.token || saved.data.answerToken;
    if (!/^[a-f0-9]{32}$/.test(token)) return;
    model.receipt = { ...saved, recovered: true };
  } catch {}
}
// Both windows reserve this revision before dispatch. A fresh client can
// then reconcile a late response without inventing a second send key.
const pendingKey = (row) => /^pending-send-(?:edited-)?([a-f0-9]{32})$/.exec(row?.request || "")?.[1];
function recoverShared(model, row) {
  const token = pendingKey(row);
  if (!token) return;
  const [kind, id, node, field] = model.address.split(":");
  const method = kind === "new" ? "new" : field === "chat" ? "message" : "control";
  const data = method === "new" ? { request: token } : method === "message" ? { id, token } : { id, expected: field, node, answerToken: token };
  model.retry = null;
  const edited = row.request.startsWith("pending-send-edited-");
  model.receipt = { method, data, draftRevision: row.revision, recovered: true, edited };
}
async function reserve(model, identity) {
  if (model.local) return;
  if (model.error || model.saved !== model.body || model.revision === undefined) throw Error(l("draftFailed"));
  const request = identity ? "pending-send-" + identity : uid();
  const address = model.address, body = model.body;
  try {
    const row = await api("draft", { address, body, request, revision: model.revision });
    model.revision = row.revision;
  } catch (e) {
    model.error = true;
    const row = await api("draft", { address });
    if (row.request === request && row.body === body) {
      Object.assign(model, { error: false, revision: row.revision });
      return;
    }
    if (row.revision !== model.revision) model.conflict = row;
    throw e;
  }
}
function forget(model) {
  try {
    sessionStorage.removeItem(receiptName(model));
  } catch {}
}

function disabled() {
  const t = state.current;
  return Boolean(
    !current ||
    current.submitting ||
    current.receipt ||
    current.conflict ||
    question?.auto ||
    (question && t?.plan?.needsReview) ||
    t?.syncIntent ||
    t?.released ||
    t?.exerciseKind ||
    t?.state === "cancelled",
  );
}

function blank() {
  return { choices: [], text: "" };
}
function restore(model, body) {
  // A local approval belongs to the text in this window. A server draft may
  // have been composed by someone still looking at a previous recipient.
  model.recipientStamp = "";
  model.body = body;
  if (!model.form) return;
  let parsed;
  try {
    parsed = JSON.parse(body);
  } catch {
    parsed = [];
  }
  model.answers = model.form.items.map((item, i) => {
    const row = parsed?.[i];
    if (!row || !Array.isArray(row.choices) || typeof row.text !== "string") return blank();
    return { text: row.text, choices: row.choices.filter((n) => Number.isInteger(n) && item.options[n]) };
  });
}
function ready(row) {
  return !!(row.choices.length || row.text.trim());
}
function address() {
  const t = state.current;
  if (!t) return "new:" + (state.project?.key || "blank");
  return [
    "task",
    t.id,
    state.toRoot ? "" : t.focus || "",
    state.toRoot ? "chat" : t.question?.id || "chat",
  ].join(":");
}
export function updateDraftStatus() {
  const region = $("#draftError");
  const model = current;
  let warning = "";
  if (model?.receipt) {
    warning = esc(l("unconfirmed")) + button("receipt", l("reviewRequest"));
  } else if (model?.conflict) {
    warning =
      esc(l("draftConflict")) +
      button("compareDrafts", l("windowCompare")) +
      button("copyDraft", l("draftCopy")) +
      (pendingKey(model.conflict) ? "" : button("mine", l("useMine"))) +
      button("theirs", l("loadOther"));
  } else if (model?.error) {
    warning =
      esc(l("draftFailed")) + button("retryDraft", l("reconnect")) + button("copyDraft", l("draftCopy"));
  } else if (model?.local && model.body) warning = esc(l("draftLocal"));
  region.innerHTML = warning;
  region.hidden = !warning;
}
function status(model) {
  if (model === current) {
    updateDraftStatus();
    fit();
  }
}
async function persist(model) {
  clearTimeout(model.timer);
  if (
    model.local ||
    model.receipt ||
    model.conflict ||
    model.revision === undefined ||
    (model.saved === model.body && !model.operation)
  )
    return;
  if (model.operation) return model.operation;
  model.operation = (async () => {
    while (model.saved !== model.body) {
      // A project-free source link may be a short-lived archive URL. Keep
      // the entire message in this window until it is handed to setup.
      if (model.address === "new:blank" && /(:\/\/|git@)/i.test(model.body)) break;
      // A missing status is inconclusive. Keep the reservation across autosave
      // until an explicit retry or an acknowledgement resolves this request.
      const body = model.body,
        token = model.retry?.data?.token || model.retry?.data?.request,
        request = token ? "pending-send-edited-" + token : uid();
      try {
        const reply = await api("draft", { address: model.address, revision: model.revision, request, body });
        Object.assign(model, { revision: reply.revision, saved: body, error: false });
      } catch (error) {
        model.error = true;
        if (error.code === "stale" || error.lost) {
          try {
            const server = await api("draft", { address: model.address });
            if (server.request === request && server.body === body) {
              Object.assign(model, { revision: server.revision, saved: body, error: false });
              continue;
            }
            if (server.revision !== model.revision) model.conflict = server;
          } catch {}
        }
        break;
      }
    }
  })();
  await model.operation;
  model.operation = null;
  status(model);
}
function changed(event) {
  if (!current || input.disabled) return;
  if (question) {
    current.answers[part].text = input.value;
    current.body = current.answers.some((x) => x.text || x.choices.length)
      ? JSON.stringify(current.answers)
      : "";
    $$("[data-act=answerPart]").forEach((el, i) => el.classList.toggle("filled", ready(current.answers[i])));
  } else {
    if (!current.body) current.recipientStamp = state.current?.routing?.recipientStamp || "";
    current.body = input.value;
  }
  clearTimeout(current.timer);
  current.timer = setTimeout(() => persist(current), 350);
  if (question && !event) persist(current);
  status(current);
}
function addressed(id, node) {
  const prefix = "task:" + id + ":" + (node ? node + ":" : "");
  return [...drafts.values()].filter((model) => model.address.startsWith(prefix));
}

export async function prepareRemoval(id, node) {
  for (const model of addressed(id, node)) {
    await persist(model);
    const answered = model.receipt?.method === "control" && state.current?.id === id &&
      state.current.question?.id !== model.receipt.data.expected;
    if (model.submitting || (model.receipt && !answered) || model.conflict ||
        (!model.local && model.body !== model.saved)) throw Error(l("removeDraft"));
  }
}

export function forgetRemoved(id, node, confirmed = false) {
  const unsaved = [];
  for (const model of addressed(id, node)) {
    clearTimeout(model.timer);
    if (!confirmed && model.body &&
        (model.local || model.body !== model.saved || model.conflict || model.receipt)) {
      unsaved.push(model.form ? model.answers.map((row, i) => {
        const labels = row.choices.map((n) => model.form.items[i].options[n]?.label || number(n + 1));
        return [...labels, row.text].filter(Boolean).join(" ");
      }).join("\n") : model.body);
    }
    model.local = true;
    drafts.delete(model.address);
    forget(model);
    if (current === model) clearView();
  }
  return unsaved;
}

export async function protectInput() {
  const model = current;
  if (!model) return;
  await persist(model);
  if (current !== model || model.receipt || model.conflict || model.submitting ||
      (model.body && (model.local || model.error || model.saved !== model.body)))
    throw Error(l("windowProtect"));
}
export function flush() {
  if (current) return persist(current);
}
export function clearView() {
  flush();
  current = null;
  serial++;
  input.disabled = true;
  input.value = "";
  $("#send").disabled = true;
  state.entryAddress = "";
  question = null;
  part = 0;
}
async function sync(model) {
  if (model.local || model.receipt || model.operation || model.conflict || model.body !== model.saved) return;
  try {
    const reply = await api("draft", { address: model.address });
    if (model.saved !== model.body) return;
    const changed = model.revision !== reply.revision || model.body !== reply.body;
    model.saved = reply.body;
    model.revision = reply.revision;
    model.error = false;
    if (changed) restore(model, reply.body);
    recoverShared(model, reply);
  } catch {
    model.error = true;
  }
}
export async function connectDraft(force = false) {
  const key = address();
  if (
    !force &&
    state.entryAddress === key &&
    current &&
    !!question?.auto === !!(!state.toRoot && state.current?.question?.auto)
  ) {
    input.disabled = disabled();
    drawQuestion();
    updateDraftStatus();
    fit();
    return;
  }
  if (question && current?.body && !current.submitting && current.address.startsWith("task:" + state.current?.id + ":") &&
      question.id !== state.current?.question?.id) {
    // A response in another window must not move this answer into the chat.
    const orphan = current;
    clearTimeout(orphan.timer);
    orphan.local = true;
    drafts.delete(orphan.address);
    hooks.detachedDraft([draftText(orphan.address, orphan.body, orphan.form)], "windowAnswerChanged");
  }
  clearView();
  state.entryAddress = key;
  const mine = serial;
  const form = state.toRoot ? null : state.current?.question;
  let model = drafts.get(key);
  if (!model) {
    model = { form, address: key, body: "", saved: "", local: state.services.disabled?.includes("drafts") };
    restore(model, "");
    drafts.set(key, model);
  }
  if (!form?.auto) await sync(model);
  if (mine !== serial) return;
  current = model;
  question = form;
  if (!model.retry && !model.receipt) restoreReceipt(model);
  show();
}
function show() {
  if (!current) return;
  input.value = question ? current.answers[part].text : current.body;
  input.placeholder = l(question ? "answerHint" : state.current ? "continue" : "compose");
  input.setAttribute("aria-label", input.placeholder);
  input.disabled = disabled();
  drawQuestion();
  updateDraftStatus();
  fit();
}
function drawQuestion() {
  const top = $("#formTop");
  if (!state.current) return;
  top.hidden = !question;
  if (!question) {
    top.replaceChildren();
    return;
  }
  const item = question.items[part],
    reply = current.answers[part],
    many = question.items.length > 1;
  const focused = document.activeElement;
  const focus = top.contains(focused) ? focused.id : "";
  top.innerHTML =
    '<section class="promptBox" role="group" aria-labelledby="asked">' +
    (many
      ? '<div class="answers row">' +
        question.items
          .map((_, i) =>
            button(
              "answerPart",
              String(i + 1),
              "",
              ready(current.answers[i]) ? "filled" : "",
              'data-i="' +
                i +
                '" aria-pressed="' +
                (i === part) +
                '" aria-label="' +
                esc(l("question") + " " + (i + 1)) +
                '"',
            ),
          )
          .join("") +
        "</div>"
      : "") +
    '<b id="asked">' +
    esc(item.question) +
    "</b>" +
    (question.auto
      ? "<p>" + esc(l("waitingDelegate")) + " " + button("stopAuto", l("stopAuto")) + "</p>"
      : (item.multiSelect ? "<p>" + esc(l("multi")) + "</p>" : "") +
        item.options
          .map(
            (v, i) =>
              '<label><input id="pick-' +
              i +
              '" type="' +
              (item.multiSelect ? "checkbox" : "radio") +
              '" name="pick" value="' +
              i +
              '" ' +
              (reply.choices.includes(i) ? "checked" : "") +
              "><span>" +
              esc(v.label) +
              (v.description ? '<span class="tiny"> ' + esc(v.description) + "</span>" : "") +
              "</span></label>",
          )
          .join("") +
        (item.options.length && !item.multiSelect
          ? button("clearPick", l("cancelChoice"), "", "clearPick")
          : "")) +
    "</section>";
  if (focus) document.getElementById(focus)?.focus({ preventScroll: true });
}
actions.answerPart = (el) => {
  part = Number(el.dataset.i);
  show();
  input.focus();
};
actions.clearPick = () => {
  current.answers[part].choices = [];
  drawQuestion();
  changed();
  input.focus();
};
function draftText(address, value, form = null) {
  try {
    if (address.endsWith(":chat")) return value;
    const data = JSON.parse(value);
    if (address.endsWith(":stage")) return data.item?.goal || value;
    return data
      .map((answer, i) => {
        const choices = answer.choices
          .map((n) => form?.items?.[i]?.options?.[n]?.label || number(n + 1))
          .join(", ");
        return number(i + 1) + ". " + [choices, answer.text].filter(Boolean).join(" · ");
      })
      .join("\n");
  } catch {
    return value;
  }
}
actions.earlierDrafts = async () => {
  const task = state.current;
  await flush();
  const reply = await api("drafts", { id: task.id });
  if (state.current?.id !== task.id) return;
  const items = reply.items;
  dialog(
    l("earlierDrafts"),
    hint(l("draftArchiveHelp")) +
      (items
        .map((item, i) => {
          const dest = item.address.split(":");
          const stage = task.plan.items.find((r) => r.id === dest[2]);
          const subject = dest[3] === "chat" ? "draft" : dest[3] === "stage" ? "newStage" : "questionDraft";
          return button(
            "draftView",
            l(subject) + " · " + (stage?.title || l("root")) + " · " + date(item.changed, true),
            "go",
            "linkLine",
            "data-i=" + i,
          );
        })
        .join("") || hint(l("noData"))),
    button("dismiss", l("close")),
  );
  actions.draftView = async (el) => {
    const item = items[Number(el.dataset.i)],
      address = item.address;
    const saved = await api("draft", { address });
    if (saved.revision !== item.revision || state.current?.id !== task.id) throw Error(l("error_stale"));
    const text = draftText(address, saved.body);
    dialog(
      l("draft"),
      '<pre class="raw">' + esc(text) + "</pre>",
      button("earlierDrafts", l("back")) +
        button("clearDraft", l("clearDraft"), "", "danger") +
        button("copyPrior", l("draftCopy"), "copy", "mainButton"),
    );
    actions.copyPrior = () => copy(text);
    actions.clearDraft = () =>
      confirm("clearDraft", l("clearDraftHelp"), async () => {
        const local = drafts.get(address);
        if (
          local &&
          (local.submitting ||
            local.receipt ||
            local.operation ||
            local.saved !== local.body ||
            local.revision !== saved.revision)
        )
          throw Error(l("draftConflict"));
        const updated = await api("draft", { address, body: "", request: uid(), revision: saved.revision });
        if (local && local.body === saved.body) {
          local.revision = updated.revision;
          local.saved = "";
          restore(local, "");
          if (current === local) show();
        }
        await actions.earlierDrafts();
      });
  };
};

actions.compareDrafts = () => {
  const model = current;
  if (!model?.conflict) return;
  dialog(l("windowCompare"), [ ["windowMyDraft", model.body], ["windowOtherDraft", model.conflict.body] ]
    .map(([key, text]) => "<h3>" + esc(l(key)) + '</h3><pre class="raw">' +
      esc(draftText(model.address, text, model.form) || l("empty")) + "</pre>").join(""),
    button("dismiss", l("back")));
};
actions.copyDraft = () => copy(current.body);
actions.theirs = () => {
  const row = current.conflict;
  Object.assign(current, {
    revision: current.conflict.revision,
    saved: current.conflict.body,
    error: false,
    conflict: null,
  });
  restore(current, current.saved);
  recoverShared(current, row);
  show();
};
actions.mine = () => {
  if (pendingKey(current.conflict)) throw Error(l("unconfirmed"));
  Object.assign(current, {
    revision: current.conflict.revision,
    saved: current.conflict.body,
    error: false,
    conflict: null,
  });
  return persist(current);
};
actions.retryDraft = async () => {
  const model = current;
  if (model.revision === undefined || model.error) {
    const reply = await api("draft", { address: model.address });
    model.revision = reply.revision;
    if ((reply.body || pendingKey(reply)) && reply.body !== model.body) model.conflict = reply;
    else recoverShared(model, reply);
    model.saved = reply.body;
    model.error = false;
    if (model === current) show();
  }
  await persist(model);
};
$("#formTop").addEventListener("change", (e) => {
  if (!question || !e.target.matches('[name="pick"]')) return;
  current.answers[part].choices = $$('[name="pick"]:checked').map((el) => Number(el.value));
  changed();
});

export function fit() {
  const n = Array.from(input.value).length,
    limit = question ? 4000 : 12000;
  input.style.height = "auto";
  if (!document.body.classList.contains("full"))
    input.style.height = Math.ceil(input.scrollHeight + 2) + "px";
  $("#meter").textContent = n > Math.min(1800, limit * 0.75) ? number(n) + " / " + number(limit) : "";
  $("#meter").classList.toggle("danger", n > limit);
  const send = $("#send"),
    next = question && !question.auto && current?.answers.some((v, i) => i !== part && !ready(v));
  const key = question ? (next ? "answerNext" : "answer") : state.current ? "send" : "create";
  const kind = [l(key), !!state.current, !!question, !!next].join("/");
  if (send.dataset.kind !== kind) {
    send.dataset.kind = kind;
    send.innerHTML = (!state.current || question ? esc(l(key)) : "") + icon(next ? "go" : "send");
  }
  tag(send, key);
  send.classList.toggle("iconOnly", !!state.current && !question);
  send.disabled =
    state.current?.state === "planning" ||
    !current ||
    input.disabled ||
    n > limit ||
    !!current.conflict ||
    !(input.value.trim() || (question && current.answers[part].choices.length));
}
export function expand(value) {
  document.body.classList.toggle("full", value);
  const w = $("#widen");
  w.innerHTML = icon(value ? "shrink" : "expand");
  tag(w, value ? "shrink" : "expand");
  $("#rail").inert = $("#top").inert = $("#reader").inert = value;
  input.focus({ preventScroll: true });
  fit();
}

async function delivered(model, request, reply) {
  model.receipt = null;
  model.submitting = false;
  model.retry = null;
  forget(model);
  if (
    request.recovered &&
    model.body &&
    (request.edited || model.revision !== request.draftRevision || (request.method === "message" && reply.text !== model.body))
  ) {
    if (request.edited && model.revision === request.draftRevision) await reserve(model, null);
    if (current === model) show();
    toast(l("received"));
    await hooks.refresh(true);
    return;
  }
  restore(model, "");
  if (model === current) {
    input.value = "";
    if (document.body.classList.contains("full")) expand(false);
  }
  await persist(model);
  if (model !== current) {
    hooks.refresh();
    return;
  }
  if (request.method === "new") await hooks.open(reply.id);
  else {
    toast(l("received"));
    await hooks.refresh(true);
    if (model === current) {
      show();
      input.focus();
    }
  }
}
async function resolve(model) {
  const request = model.receipt;
  const { method, data } = request;
  let reply;
  if (method === "message") {
    reply = (await api("message-status", { id: data.id, token: data.token })).message;
  } else if (method === "new") {
    const status = await api("submit-status", { request: data.request });
    if (status.id) reply = status;
  } else {
    const status = await api("answer-status", {
      id: data.id, expected: data.expected, node: data.node || "", token: data.answerToken,
    });
    if (status.accepted) return delivered(model, request, status);
    await hooks.refresh(true);
    if (state.current?.id === data.id && state.current.question?.id === data.expected) {
      await reserve(model, null);
      model.receipt = null;
      if (model === current) show();
      throw Error(l("answerSaved"));
    }
    if (state.current?.id === data.id) {
      model.receipt = null;
      forget(model);
      if (model.submitting && model.body && drafts.get(model.address) === model) {
        clearTimeout(model.timer);
        model.local = true;
        drafts.delete(model.address);
        hooks.detachedDraft([draftText(model.address, model.body, model.form)], "windowAnswerChanged");
      }
    }
    throw Error(l("desktopUnknown"));
  }
  if (reply) await delivered(model, request, reply);
  else {
    // Keep the original idempotency key even if a late server response is possible.
    model.retry = request;
    model.receipt = null;
    if (model === current) show();
    throw Error(l("unconfirmed"));
  }
}
actions.receipt = () => resolve(current);
async function submit() {
  if (!current || $("#send").disabled || current.submitting || current.conflict) return;
  if (question) {
    const missing = current.answers.findIndex((v) => !ready(v) || Array.from(v.text).length > 4000);
    if (missing >= 0) {
      part = missing;
      show();
      input.focus();
      return;
    }
  }
  const model = current,
    t = state.current,
    body = current.body;
  const recipientStamp = t?.routing?.recipientStamp || "";
  if (t && !question && (model.recipientStamp || "") !== recipientStamp) {
    const recipient = [t.connection?.label || t.connection?.id, t.models?.primary?.id || l("native"),
      t.models?.primary?.effort].filter(Boolean).join(" · ");
    confirm("routeCheckDraft", l("routeDraftHelp"), () => {
      if (current !== model || model.body !== body || state.current?.id !== t.id ||
          (state.current?.routing?.recipientStamp || "") !== recipientStamp) throw Error(l("error_stale"));
      model.recipientStamp = recipientStamp;
      close();
      return submit();
    }, "<strong>" + esc(recipient) + "</strong>", l("send"));
    return;
  }
  let request;
  model.submitting = true;
  input.disabled = true;
  fit();
  feedback(null);
  try {
    if (!t) {
      const data = await hooks.newRequest(body);
      if (!data) return;
      request = { method: "new", data: { ...data, request: uid() } };
    } else if (question) {
      if (t.question?.id !== question.id) throw Error(l("questionChanged"));
      request = {
        method: "control",
        data: { ...requestFor(t), op: "answer", expected: question.id, answerToken: uid(), text: model.answers },
      };
    } else
      request = {
        method: "message",
        data: { ...requestFor(t), recipientStamp, node: state.toRoot ? "" : t.focus || "", text: body, token: uid() },
      };
    if (current !== model || state.entryAddress !== address()) throw Error(l("error_stale"));
    if (model.retry && request.method === model.retry.method) {
      // Never restore old permissions or options. A reused key with different inputs
      // is checked by the service, which rejects a previously accepted conflict.
      if (request.method === "new") request.data.request = model.retry.data.request;
      if (request.method === "message") request.data.token = model.retry.data.token;
    }
    await persist(model);
    if (model.conflict || current !== model || model.address !== address()) throw Error(l("draftConflict"));
    await reserve(model, request.data.request || request.data.token || request.data.answerToken);
    if (current !== model || model.address !== address() || body !== model.body) {
      await reserve(model, null);
      throw Error(l("error_stale"));
    }
    remember(model, request);
    let reply;
    try {
      reply = await api(request.method, request.data);
    } catch (e) {
      if (!e.lost && !model.retry) {
        forget(model);
        model.retry = null;
        await reserve(model, null);
        throw e;
      }
      model.receipt = request;
      return await resolve(model);
    }
    await delivered(model, request, reply);
  } catch (e) {
    feedback(e);
  } finally {
    model.submitting = false;
    if (current === model) show();
  }
}
$("#send").onclick = submit;
$("#widen").onclick = () => expand(!document.body.classList.contains("full"));
input.addEventListener("input", changed);
input.addEventListener("blur", flush);
input.addEventListener("keydown", (event) => {
  if (event.isComposing) return;
  if (event.key === "Enter" && (event.ctrlKey || event.metaKey)) {
    event.preventDefault();
    submit();
  }
});
document.addEventListener("keydown", (event) => {
  if (event.key === "Escape" && !$("dialog[open]") && document.body.classList.contains("full")) expand(false);
});
document.addEventListener("visibilitychange", () => {
  if (document.hidden) flush();
});
window.addEventListener("beforeunload", (event) => {
  if ($("#orphanedText") || [...drafts.values()].some((d) => d.body !== d.saved || d.receipt || d.submitting)) {
    event.preventDefault();
    event.returnValue = true;
  }
});
