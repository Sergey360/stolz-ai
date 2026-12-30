import { l, language, locale, number, date, available } from "./locale.js";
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
  leaf,
  lines,
  select,
  setting,
  state,
  statusIcon,
  tag,
  toast,
  uid,
  warn,
} from "./widgets.js";
import { clearView, connectDraft, expand, fit, flush, prepareRemoval, forgetRemoved, protectInput } from "./drafts.js";
import { agentLabel, contextDialog, drawShortcutOffer, settings, routeText, modelText } from "./settings.js";
import { folderSummary, useFolders } from "./directories.js";
import { membersButton, routeRequest } from "./routing.js";
import { attachProjects, beginProject, wantsProject } from "./bootstrap.js";
import { startDiscovery } from "./readiness.js";
import { teamButton, selectedTeam, pickTeam } from "./teams.js";
import { changePicker } from "./plans.js";
import {
  destination, fold, isFolded, paintNumber, registerWindow, rememberView, showEvent, windowAction, updateWindowActions,
} from "./views.js";
import { details, drawTools, mergePage, renderTask, savePosition, showJump } from "./tasks.js";

const nav = $("#projects"),
  query = $("#query"),
  grip = $("#grip"),
  entry = $("#entry");
let zoom = 1,
  media = matchMedia("(max-width:880px)"),
  previousFocus = null,
  attention = false,
  loading = 0,
  cursor = null,
  preferencesTimer,
  settingWidth = false;
const safe =
  (fn) =>
  (...args) =>
    Promise.resolve()
      .then(() => fn(...args))
      .catch(feedback);
const notices = new Map();
let counts = { pending: 0, unread: 0 },
  noticeCursor = null,
  noticeLoading = 0;
const needsInput = (t) => t.priority >= 2;
const inboxOpen = () => $("#modal").open && $("#modal").dataset.kind === "inbox";
let moreNotices = false;
async function loadNotices(append = false) {
  const revision = ++noticeLoading;
  const page = await api("attention", append ? { cursor: noticeCursor, offset: notices.size } : {});
  if (revision !== noticeLoading) return;
  if (page.reset) return loadNotices();
  if (!append) notices.clear();
  for (const item of page.items) notices.set(item.id, item);
  counts = page.counts;
  noticeCursor = page.cursor;
  moreNotices = page.more;
  rail();
  if (inboxOpen()) drawInbox();
}
const shortcut = (n) => "<kbd>" + n + "</kbd>";
const gap = '<span class="sp"></span>';
const fixed = (id, symbol, key, after = "") => ($(id).innerHTML = icon(symbol) + esc(l(key)) + after);
function staticLabels() {
  for (const [id, key] of Object.entries({
    paneToggle: "rail",
    paneHide: "fold",
    query: "searchFull",
    rail: "projectList",
    addProject: "addProject",
    shade: "hideList",
    projects: "projectList",
    grip: "resize",
    themeButton: "theme",
    reader: "history",
    jumpLatest: "last",
    dismiss: "close",
    inspect: "details",
    bread: "choose",
    filter: "attention",
    prefs: "settings",
    inbox: "inbox",
    demo: "example",
    fresh: "new",
    widen: document.body.classList.contains("full") ? "shrink" : "expand",
  }))
    tag($("#" + id), key);
  query.placeholder = l("search");
  $(".sect span").textContent = l("projects");
  $(".skip").textContent = l("go");
  $('label[for="entry"]').textContent = l("newMessage");
  entry.title = l("hintEditor");
  entry.setAttribute("aria-label", l("newMessage"));
  fixed("#fresh", "compose", "new", gap + shortcut("Alt N"));
  fixed("#filter", "question", "attention", gap + '<span class="num" id="num"></span>');
  fixed("#studio", "branch", "stStudio");
  fixed("#initiatives", "layers", "inName");
  fixed("#prefs", "settings", "settings");
  fixed("#demo", "info", "example", gap + icon("go"));
  $("#inspect span").textContent = l("details");
}
function theme(tone) {
  document.documentElement.dataset.tone = tone;
  $("#themeButton").innerHTML = icon(tone === "night" ? "light" : "moon");
}
function storage(key, value) {
  try {
    const name = state.services.profile + ":" + key;
    if (value === undefined) return localStorage.getItem(name);
    localStorage.setItem(name, value);
  } catch {}
}
$("#themeButton").onclick = () => {
  const next = document.documentElement.dataset.tone === "night" ? "day" : "night";
  theme(next);
  storage("theme", next);
};
function projects(source = state.tasks) {
  const groups = new Map();
  for (const p of Object.values(state.navigation.projects)) groups.set(p.key, { ...p, items: [] });
  for (const t of source.values()) {
    const k = t.projectKey;
    if (!groups.has(k)) groups.set(k, { key: k, name: t.projectName, root: t.source || t.root, items: [] });
    groups.get(k).items.push(t);
  }
  for (const g of groups.values()) g.items.sort((a, b) => b.updated - a.updated || a.id.localeCompare(b.id));
  const names = new Set(),
    dupes = new Set();
  for (const g of groups.values()) {
    if (names.has(g.name)) dupes.add(g.name);
    names.add(g.name);
  }
  for (const g of groups.values())
    if (dupes.has(g.name)) {
      const parts = g.root.split(/[\\/]/);
      g.suffix = parts.at(-2) || g.key.slice(-6);
      if (
        [...groups.values()].some(
          (p) => p.key !== g.key && p.name === g.name && p.root.split(/[\\/]/).at(-2) === g.suffix,
        )
      )
        g.suffix += " · " + g.key.slice(-6);
    }
  return [...groups.values()].sort(
    (a, b) =>
      Number(!!b.pinned) - Number(!!a.pinned) || (b.items[0]?.updated || 0) - (a.items[0]?.updated || 0),
  );
}
function titleFor(t) {
  return [t.goal, t.branch, t.stage, l(t.state), t.root].filter(Boolean).join(" · ");
}
function card(t) {
  const selected = t.id === state.view,
    name = esc(titleFor(t));
  return (
    '<div class="taskLine"><button class="taskLink ' +
    (selected ? "active" : "") +
    '" ' +
    (selected ? 'aria-current="page"' : "") +
    ' data-act="open" data-id="' +
    t.id +
    '" title="' +
    name +
    '" aria-label="' +
    name +
    '">' +
    (t.questionId ? icon("question", "ask") : statusIcon(t)) +
    '<span class="taskLabel"><span class="cut rowTitle">' +
    esc(t.goal) +
    "</span>" +
    (t.branch || t.stage
      ? '<span class="taskBranch cut">' + esc([t.branch, t.stage].filter(Boolean).join(" · ")) + "</span>"
      : "") +
    "</span>" +
    (t.attention && !t.seen ? '<span class="dotNew"></span>' : "") +
    "</button>" +
    windowAction(t.goal, t.projectKey, t.id) +
    ib("removeTask", l("removeTask") + " · " + t.goal, "trash", 'data-id="' + esc(t.id) + '"') +
    "</div>"
  );
}
let searchTimer,
  searchSeq = 0,
  searchPage = null;
async function searchAll(append = false) {
  const search = query.value.trim(),
    pending = attention;
  if (!search || !state.more) return;
  const gen = ++searchSeq;
  const prior = append ? searchPage : null;
  const reply = await api("tasks", {
    search,
    pending,
    offset: prior?.items.size || 0,
    cursor: prior?.cursor,
  });
  if (gen !== searchSeq || search !== query.value.trim() || pending !== attention) return;
  if (reply.reset) return searchAll();
  const items = prior?.items || new Map();
  for (const t of reply.items) items.set(t.id, t);
  searchPage = { items, search, pending, more: reply.more, cursor: reply.cursor };
  rail();
}
function searchChanged() {
  clearTimeout(searchTimer);
  searchSeq++;
  searchPage = null;
  rail();
  if (state.more && query.value.trim()) searchTimer = setTimeout(safe(searchAll), 160);
}
function rail() {
  const filter = query.value.trim().toLowerCase();
  const searched =
    state.more && filter && searchPage?.pending === attention && searchPage.search === query.value.trim()
      ? searchPage
      : null;
  const all = projects(searched?.items || (attention ? notices : state.tasks));
  const focus = nav.contains(document.activeElement) ? document.activeElement.dataset : null;
  $("#filter").setAttribute("aria-pressed", String(attention));
  $("#num").textContent = number(counts.pending);
  fixed("#inbox", "archive", "inbox", gap + '<span class="num">' + number(counts.unread) + "</span>");
  const list = all
    .map((g) => {
      if (g.hidden && !filter && !attention) return "";
      const match = [g.name, g.root].join(" ").toLowerCase().includes(filter);
      const rows = g.items.filter(
        (t) =>
          (!attention || needsInput(t)) &&
          (match || [titleFor(t), t.change, t.reason].join(" ").toLowerCase().includes(filter)),
      );
      if (!rows.length && (!match || attention)) return "";
      const folded = isFolded(g) && !filter && !attention,
        attr = 'data-id="' + g.key + '"';
      return (
        '<div class="project"><div class="projHead row"><button class="projName" data-act="fold" ' +
        attr +
        ' title="' +
        esc(g.root) +
        '" aria-expanded="' +
        !folded +
        '">' +
        icon("folder") +
        '<span class="cut">' +
        esc(g.name + (g.suffix ? " · " + g.suffix : "")) +
        "</span>" +
        (g.pinned ? icon("pin", "pin") : "") +
        gap +
        (folded ? icon("go") : "") +
        "</button>" +
        windowAction(g.name, g.key) +
        ib("createIn", l("new") + " · " + g.name, "plus", attr) +
        "</div>" +
        (folded
          ? ""
          : rows.map(card).join("") || button("createIn", l("firstTask"), "plus", "linkLine tiny", attr)) +
        "</div>"
      );
    })
    .join("");
  nav.innerHTML =
    (list ||
      '<div class="empty">' +
        esc(l(attention ? "noPending" : filter ? "empty" : "noProjects")) +
        (attention || filter
          ? button("clear", l("clearFilters"))
          : button("addProject", l("addProject"), "plus", "linkLine")) +
        "</div>") +
    ((searched ? searched.more : attention ? counts.pending > notices.size : state.more)
      ? button("more", l("more"), "down", "linkLine")
      : "") +
    (all.length ? button("projects", l("projectSettings"), "sliders", "linkLine manage") : "");
  if (focus?.act)
    nav
      .querySelector('[data-act="' + focus.act + '"]' + (focus.id ? '[data-id="' + focus.id + '"]' : ""))
      ?.focus({ preventScroll: true });
}
function panel(on) {
  if (media.matches) {
    document.body.classList.toggle("showRail", on);
    $("#work").inert = on;
    $("#rail").inert = !on;
    if (on) {
      previousFocus = document.activeElement;
      $("#paneHide").focus();
    } else {
      if (previousFocus?.isConnected) previousFocus.focus();
      previousFocus = null;
    }
  } else {
    document.body.classList.toggle("compact", !on);
    storage("compact", on ? "0" : "1");
    if (!on) $("#paneToggle").focus();
    else $("#paneHide").focus();
  }
}
function adapt() {
  document.body.classList.remove("showRail");
  $("#work").inert = false;
  $("#rail").inert = media.matches || document.body.classList.contains("full");
  if (media.matches && previousFocus) $("#paneToggle").focus();
  fit();
}
function scaleWorkspace(value) {
  const next = [100, 125, 150].includes(value) ? value / 100 : 1;
  if (next === zoom) return;
  zoom = next;
  document.documentElement.style.setProperty("--scale", String(zoom));
  media.removeEventListener("change", adapt);
  media = matchMedia("(max-width:" + 880 * zoom + "px)");
  media.addEventListener("change", adapt);
  adapt();
}
function width(value, save = false) {
  const max = Math.min(580, Math.max(232, Math.round(innerWidth / zoom * 0.46)));
  const next = Math.max(232, Math.min(max, Math.round(value)));
  document.documentElement.style.setProperty("--side", next + "px");
  grip.setAttribute("aria-valuenow", next);
  grip.setAttribute("aria-valuemax", max);
  if (!save) return;
  clearTimeout(preferencesTimer);
  settingWidth = true;
  const revision = state.settings.revision;
  preferencesTimer = setTimeout(async () => {
    try {
      const data = await api("settings", { values: { width: next }, revision });
      if (data.revision >= state.settings.revision) state.settings = data;
    } catch (e) {
      feedback(e);
      width(state.settings.width);
    } finally {
      settingWidth = false;
    }
  }, 160);
}
grip.onpointerdown = (e) => {
  if (e.button !== 0) return;
  grip.setPointerCapture(e.pointerId);
  document.body.classList.add("resizing");
};
grip.onpointermove = (e) => {
  if (grip.hasPointerCapture(e.pointerId)) width(e.clientX / zoom);
};
grip.onlostpointercapture = () => {
  document.body.classList.remove("resizing");
  width(+grip.getAttribute("aria-valuenow"), true);
  fit();
};
grip.ondblclick = () => width(304, true);
grip.onkeydown = (e) => {
  const delta = (e.shiftKey ? 48 : 12) * (e.key === "ArrowLeft" ? -1 : 1);
  if (!["ArrowLeft", "ArrowRight", "Home", "End", "Enter"].includes(e.key)) return;
  e.preventDefault();
  width({ Home: 232, End: 580, Enter: 304 }[e.key] || +grip.getAttribute("aria-valuenow") + delta, true);
};
window.addEventListener("resize", () => {
  if (state.settings) width(state.settings.width);
  fit();
  showJump();
});
media.addEventListener("change", adapt);
$("#paneToggle").onclick = () => panel(true);
$("#paneHide").onclick = $("#shade").onclick = () => panel(false);
async function navigate(action, data) {
  try {
    const reply = await api("navigate", { action, revision: state.navigation.revision, ...data });
    if (reply.revision >= state.navigation.revision) state.navigation = reply;
    rail();
    return reply;
  } catch (e) {
    if (e.code === "stale") hooks.refresh(true);
    throw e;
  }
}
function selectProject(key) {
  return (
    projects().find((p) => p.key === key) ||
    projects(notices).find((p) => p.key === key) ||
    (searchPage && projects(searchPage.items).find((p) => p.key === key))
  );
}
function projectDialog(choose = false) {
  const all = projects().sort((a, b) => Number(!!a.hidden) - Number(!!b.hidden));
  dialog(
    choose === true ? l("windowSelect") : l("choose"),
    (choose === true ? input("windowFind", "", l("windowFind"), 'type="search" aria-label="' + esc(l("windowFind")) + '"') : "") +
    (all
      .filter((g) => choose !== true || !g.hidden)
      .map((g) => {
        const attr = 'data-id="' + g.key + '"';
        return (
          '<div class="pickItem row"><button data-act="' + (choose === true ? "openGroup" : "createIn") + '" ' +
          attr +
          "><span>" +
          esc(g.name) +
          (g.hidden ? " · " + esc(l("hidden")) : "") +
          '<span class="tiny">' +
          esc(g.root) +
          "</span></span></button>" +
          gap +
          (choose === true ? "" : button("editDirectories", l("dirTitle"), "folder", "dirManage", attr)) +
          (g.hidden ? "" : windowAction(g.name, g.key)) +
          ib("pin", l(g.pinned ? "unpin" : "pin"), "pin", attr + (g.pinned ? ' aria-pressed="true"' : "")) +
          ib("hide", l(g.hidden ? "show" : "hide"), g.hidden ? "restore" : "archive", attr) +
          "</div>"
        );
      })
      .join("") || hint(l("intro"))),
    button("dismiss", l("close")) + button("bpStart", l("bpTitle"), "plus") +
      button("addProject", l("addProject"), "folderplus", "mainButton"),
    choose === true ? "windowPicker" : "projects",
  );
  const filter = $("#windowFind");
  if (filter) {
    filter.focus();
    filter.oninput = () => {
      const key = filter.value.trim().toLowerCase();
      for (const row of $$("#dialogText .pickItem")) row.hidden = !row.textContent.toLowerCase().includes(key);
    };
  }
}
actions.projects = projectDialog;
actions.clear = () => {
  attention = false;
  query.value = "";
  searchChanged();
};
async function toggle(el, key) {
  const g = selectProject(el.dataset.id);
  if (!g) throw Error(l("error_stale"));
  await navigate(key, { key: g.key, id: g.items[0]?.id, value: !g[key] });
  if (key !== "collapsed") projectDialog();
}
actions.pin = (el) => toggle(el, "pinned");
actions.hide = (el) => toggle(el, "hidden");
actions.fold = (el) => {
  const project = selectProject(el.dataset.id);
  if (!project) throw Error(l("error_stale"));
  fold(project);
  rail();
};
actions.createIn = (el) => fresh(selectProject(el.dataset.id));
let removalSeq = 0;
async function removalDialog(id, node = "") {
  const turn = ++removalSeq, page = state.view;
  await prepareRemoval(id, node);
  const target = await api("remove-preview", { id, node });
  if (turn !== removalSeq || page !== state.view || (node && page !== id)) return;
  const title = node ? "removeStageTitle" : "removeTaskTitle";
  const action = node ? "removeAction" : "removeTask";
  const required = [title, action, "removeFiles", "removeBack", node ? "removeStageHelp" : "removeTaskHelp"];
  if (target.historyChoice) required.push("removeErase", "removeStageHistory", "removeEraseHelp");
  if (target.linked) required.push("removeSpec");
  if (target.reason) required.push(target.reason);
  const back = button(node ? "plan" : "dismiss", l("removeBack"), "back");
  if (!available(...required)) {
    dialog(l("noExplanation"), warn(l("missingLanguage")), back);
    return;
  }
  const subject = datum(l(node ? "removeStageName" : "removeTaskName"), target.title) +
    datum(l("project"), target.root) +
    (target.initiative ? datum(l("inImpact"), target.initiative.goal) + hint(l("inTaskLost")) +
      (target.initiative.consumers.length ? datum(l("inAffected"), target.initiative.consumers.join(" · ")) : "") : "");
  if (target.reason) {
    dialog(l("removeAborted"), subject + warn(l(target.reason)) +
      (target.consumers.length ? datum(l("removeDependents"), target.consumers.join(" · ")) : ""), back, "removal");
    return;
  }
  const consequences = hint(l(node ? "removeStageHelp" : "removeTaskHelp")) +
    (node && target.obligations ? datum(l("removeObligations"), number(target.obligations)) : "") +
    (!node && target.stages ? datum(l("removePlan"), number(target.stages)) : "") +
    (node && target.stages === 1 ? hint(l("removeLast")) : "") +
    (target.question ? hint(l("removeAlert")) : "") +
    hint(l("removeFiles") + (target.linked ? " " + l("removeSpec") : ""));
  const choice = target.historyChoice ? box("removeHistory", l("removeErase")) +
    '<p class="tiny" id="removeHistoryHint">' + esc(l("removeStageHistory")) + "</p>" : "";
  dialog(l(title), subject + consequences + choice, back +
    button("confirmRemoval", l(action), "trash", "danger deleteConfirm"), "removal");
  $("#dialogFoot button").focus({preventScroll:true});
  if (target.historyChoice) $("#removeHistory").onchange = (event) => {
    $("#removeHistoryHint").textContent = l(event.target.checked ? "removeEraseHelp" : "removeStageHistory");
    $("#dialogFoot [data-act=confirmRemoval]").lastChild.textContent = l(event.target.checked ? "removeStage" : action);
  };
  actions.confirmRemoval = async (control) => {
    if (turn !== removalSeq || !control.isConnected || !$("#modal").open || state.view !== page) return;
    control.disabled = true;
    const history = target.historyChoice && !$("#removeHistory").checked ? "keep" : "delete";
    let response, failure;
    try {
      await prepareRemoval(id, node);
      if (!control.isConnected || !$("#modal").open || turn !== removalSeq) return;
      response = await api("remove", { id, node, token: target.token, history });
    } catch (error) {
      failure = error;
    }
    if (control.isConnected && $("#modal").open) close();
    if (response) forgetRemoved(id, node, true);
    // Refresh from the controller after either outcome. A lost response must
    // never turn into a second destructive request or a stale history page.
    searchChanged();
    cursor = null;
    await refresh(true);
    if (failure) {
      if (failure.lost) toast(l("removeLost"));
      else feedback(failure);
      return;
    }
    if (node && state.current?.id === id && !$("#modal").open) actions.plan();
    toast(l(response.cleanupWarning ? "removeWarning" : node ? "removeStageDone" : "removeDone"));
  };
}
actions.removeTask = (el) => removalDialog(el.dataset.id);
actions.removeStage = (el) => removalDialog(el.dataset.task, el.dataset.id);

// Keep detached input in its own, read-only dialog. An automatic refresh
// may close the task panel or deliver another removal before dismissal.
const detached = document.createElement("dialog");
detached.setAttribute("aria-labelledby", "orphanedTitle");
document.body.append(detached);
detached.addEventListener("close", () => {
  if (!detached.open) detached.replaceChildren();
});
function detachedDraft(text, message = "removeDetached") {
  if (!text.length) return;
  if (!detached.open) {
    detached.innerHTML = '<div class="dwrap"><div class="dtop row"><h2 id="orphanedTitle">' +
      esc(l("draft")) + '</h2></div><div class="dbody">' + warn(l(message)) +
      '<textarea id="orphanedText" aria-labelledby="orphanedTitle" rows="8" readonly></textarea>' +
      '</div><div class="dfoot">' + button("closeDetached", l("close")) +
      button("copyDetached", l("copy"), "copy", "mainButton") + "</div></div>";
    detached.showModal();
  }
  const area = $("#orphanedText");
  area.value += (area.value ? "\n\n" : "") + text.join("\n\n");
  area.select();
}
hooks.detachedDraft = detachedDraft;
actions.closeDetached = () => detached.close();
actions.copyDetached = async () => {
  const area = $("#orphanedText");
  area.select();
  try {
    await navigator.clipboard.writeText(area.value);
    toast(l("copied"));
  } catch {
    // Keep the text selected for a manual copy.
    if (area.isConnected) area.focus();
  }
};

actions.open = (el) => openTask(el.dataset.id, true, el.dataset.event);
actions.more = async () => {
  if (query.value.trim() && state.more) return searchAll(!!searchPage);
  if (attention) return loadNotices(true);
  let page = await api("tasks", { cursor, offset: state.offset });
  if (page.reset) {
    // Opening the last task can itself mark an event as seen. Refresh that
    // change before requesting the next page, keeping the user's first click.
    await refresh(true);
    if (!state.more || query.value.trim() || attention) return;
    page = await api("tasks", { cursor, offset: state.offset });
    if (page.reset) throw Error(l("error_stale"));
  }
  for (const t of page.items) state.tasks.set(t.id, t);
  state.offset += page.items.length;
  state.more = page.more;
  rail();
};

function addProject() {
  dialog(
    l("addProject"),
    button("bpStart", l("bpTitle"), "folderplus", "linkLine") +
      hint(l("bpLinkHint")) + "<hr>" +
      hint(l("pathHint")) +
      field(l("path"), input("root")) +
      '<div class="row">' +
      button("browse", l("browse"), "folder", "subButton") +
      '<span class="tiny" id="browseHint"></span></div><div id="bpPending"></div>',
    button("dismiss", l("back")) + button("saveProject", l("addProject"), "plus", "mainButton"),
    "project",
  );
  attachProjects();
  $("#root").focus();
  $("#root").onkeydown = (e) => {
    if (e.key === "Enter" && !e.isComposing) $("[data-act=saveProject]").click();
  };
}
actions.addProject = addProject;
actions.browse = async () => {
  const el = $("#root");
  try {
    const reply = await api("select");
    if (reply.path && el.isConnected) el.value = reply.path;
  } catch {
    if (el.isConnected) $("#browseHint").textContent = l("noPicker");
  }
  if (el.isConnected) el.focus();
};
actions.saveProject = async () => {
  const nav = await navigate("add", { root: $("#root").value.trim() });
  await fresh(nav.projects[nav.added]);
};
function drawInbox() {
  const rows = [...notices.values()].sort((a, b) => b.priority - a.priority || b.updated - a.updated);
  const scroll = $("#dialogText").scrollTop;
  const focus = inboxOpen() ? document.activeElement?.dataset : null;
  dialog(
    l("inbox"),
    rows
      .map(
        (t) =>
          '<div class="pickItem row">' +
          '<button data-act="open" data-id="' +
          t.id +
          '" data-event="' +
          esc(t.attention) +
          '">' +
          statusIcon(t) +
          "<span>" +
          esc(t.goal) +
          '<span class="tiny">' +
          esc([t.projectName, l(t.state), date(t.updated, true)].join(" · ")) +
          "</span></span></button>" +
          (t.seen
            ? '<span class="tiny">' + esc(l("alreadyRead")) + "</span>"
            : ib(
                "seen",
                l("markRead"),
                "done",
                'data-id="' + t.id + '" data-event="' + esc(t.attention) + '"',
              )) +
          "</div>",
      )
      .join("") || hint(l("caughtUp")),
    (moreNotices ? button("moreInbox", l("more")) : "") + button("dismiss", l("close")),
    "inbox",
  );
  $("#dialogText").scrollTop = scroll;
  if (focus?.id)
    $("#dialogText")
      .querySelector('[data-id="' + focus.id + '"]')
      ?.focus({ preventScroll: true });
}
actions.moreInbox = () => loadNotices(true);
actions.seen = async (el) => {
  await api("seen", { id: el.dataset.id, event: el.dataset.event });
  await refresh();
};
$("#inbox").onclick = safe(async () => {
  dialog(l("inbox"), hint(l("loading")), "", "inbox");
  await loadNotices();
});
$("#bread").onclick = projectDialog;
$("#addProject").onclick = addProject;
$("#filter").onclick = safe(async () => {
  attention = !attention;
  if (attention) await loadNotices();
  searchChanged();
});
query.maxLength = 512;
query.oninput = searchChanged;
$("#prefs").onclick = () => settings();
$("#demo").onclick = safe(async () => {
  const el = $("#demo");
  if (el.disabled) return;
  el.disabled = true;
  try {
    const task = await api("example");
    await openTask(task.id);
  } finally {
    el.disabled = false;
  }
});
function breadcrumb() {
  $("#bread").innerHTML =
    icon("folder") + '<span class="cut">' + esc(state.project?.name || l("choose")) + "</span>";
  $("#bread").title = state.project?.root || l("choose");
  $("#inspect").hidden = !state.current;
  paintNumber();
  updateWindowActions();
}
function newMode() {
  return setting().route === "auto" ? "agent" : state.mode;
}
function conditions() {
  const info = state.info,
    c = state.conditions,
    code = newMode() === "code",
    auto = newMode() === "agent";
  if (!info) {
    addProject();
    return;
  }
  const keys = [...new Set([...info.requiredSkills, ...info.skills])];
  dialog(
    l("optionalWork"),
    datum(l("project"), info.root) +
      changePicker(info, state.selectedChange) +
      button("selectWork", l("pickWork"), "layers", "linkLine") +
      (keys.length
        ? "<h3>" +
          esc(l("skills")) +
          "</h3>" +
          keys
            .map((k, i) =>
              box(
                "skill-" + i,
                k,
                info.requiredSkills.includes(k) || c.skills?.includes(k),
                info.requiredSkills.includes(k) ? "disabled" : "",
              ),
            )
            .join("")
        : "") +
      field(
        l("testRule"),
        select(
          "check",
          [["", l("notSet")], ...info.checks.map((v) => [v, v])],
          info.requiredCheck || c.check || "",
          info.requiredCheck ? "disabled" : "",
        ),
      ) +
      field(l("requirements"), area("required", c.required || "", l("lineHint"))) +
      (code ? field(l("extraNote"), input("extraNote", c.extraNote || "", l("note"))) : "") +
      (code || auto
        ? box("useFeature", l("useFeature"), !!c.feature) +
          '<div id="featureForm" hidden>' +
          field(l("feature"), input("feature", c.feature?.name || "", "billing-fix")) +
          hint(l("featureHelp")) +
          '<div id="baseInfo"></div>' +
          (auto ? box("branchTrust", l("trustBranch"), false) : "") +
          "</div>"
        : "") +
      (setting().answerBy === "agent"
        ? field(l("libraries"), area("libraries", c.libraries || "", l("libraryHelp"))) +
          hint(l("libraryHelp")) +
          datum(l("preferences"), info.preferences.map((k) => l(k + "Pref")).join(", ") || l("none"))
        : "") +
      hint(l("actionHelp")),
    button("dismiss", l("back")) + button("applyConditions", l("apply"), "check", "mainButton"),
    "conditions",
  );
  let base = null;
  async function feature() {
    $("#featureForm").hidden = !$("#useFeature").checked;
    if ($("#featureForm").hidden) return;
    const dest = $("#baseInfo");
    dest.innerHTML = hint(l("loading"));
    const data = await api("feature", { root: info.root });
    if (!dest.isConnected) return;
    base = data;
    dest.innerHTML = datum(l("base"), data.base + " · " + data.sha);
  }
  if ($("#useFeature")) {
    $("#useFeature").onchange = safe(feature);
    $("#feature").oninput = () => {
      if ($("#branchTrust")) $("#branchTrust").checked = false;
    };
    if (c.feature) feature().catch(feedback);
  }
  function apply() {
    if (state.info !== info || state.current) throw Error(l("error_stale"));
    if ($("#change").value !== state.selectedChange) {
      state.scope = null;
      state.selectedChange = $("#change").value;
    }
    let feature = null;
    if ($("#useFeature")?.checked) {
      if (!base || !$("#feature").value.trim()) throw Error(l("featureHelp"));
      feature = { name: $("#feature").value.trim(), sha: base.sha };
      if (auto && !$("#branchTrust").checked) throw Error(l("confirmTrust"));
    }
    Object.assign(c, {
      feature,
      trustFeature: feature && auto ? { ...feature } : null,
      skills: keys.filter((k, i) => $("#skill-" + i).checked),
      check: $("#check").value,
      required: $("#required").value,
      extraNote: $("#extraNote")?.value || "",
      libraries: $("#libraries")?.value || "",
    });
    close();
    form();
  }
  actions.applyConditions = apply;
  actions.selectWork = async () => {
    apply();
    await actions.chooseScope();
  };
}
actions.conditions = conditions;
function form() {
  if (state.current || !state.settings) return;
  const c = state.conditions,
    m = newMode(),
    s = setting(),
    auto = m === "agent";
  document.body.classList.add("new");
  $("#pageTitle").textContent = l("new");
  $("#pageTitle").title = l("new");
  $("#currentState").classList.remove("attention");
  $("#currentState").title = l("defaults");
  $("#currentState").innerHTML =
    icon(s.route === "manual" ? "code" : "sliders") +
    '<span class="topStatusText">' +
    esc(agentLabel(s)) +
    "</span>";
  $("#reader").scrollTop = 0;
  $("#flow").replaceChildren();
  $("#formTop").hidden = false;
  const info = state.info;
  $("#formTop").innerHTML =
    button("projects", state.project?.name || l("choose"), "folder", "newTag") +
    (info && !info.directories?.length ? ib("editDirectories", l("dirTitle"), "folderplus") : "") +
    '<h2 class="newHeading">' +
    esc(l("new")) +
    "</h2>" +
    '<div class="modeRow">' +
    (auto
      ? '<span class="small">' + esc(l("auto")) + "</span>"
      : [
          ["analysis", "search"],
          ["code", "code"],
          ["document", "file"],
        ]
          .map(([mode, sym]) =>
            button(
              "mode",
              l(mode),
              sym,
              m === mode ? "on" : "",
              "data-mode=" + mode + ' aria-pressed="' + (m === mode) + '"',
            ),
          )
          .join("")) +
    gap +
    teamButton() +
    (!s.team && s.reviewer?.enabled && ["code", "agent"].includes(m)
      ? button("reviewOptions", l("codeReview") + " · " +
          modelText(s.reviewer.model) + " · " + s.reviewer.rounds, "check", "cut reviewTag")
      : "") +
    button("conditions", l("conditions"), "sliders", "condButton") +
    "</div>" +
    '<div class="extraInputs">' +
    folderSummary(info, auto, m === "code") +
    (m === "code"
      ? field(l("write"), area("write", c.write || "", l("relative"), 2)) +
        (info?.files?.length
          ? field(
              l("filePicker"),
              select("targets", [["", l("choose")], ...info.files.map((x) => [x, x])], ""),
            )
          : "")
      : m === "document"
        ? field(l("note"), input("note", c.note || "", l("note")))
        : "") +
    (info?.changes.length > 1 ? changePicker(info, state.selectedChange, "newChange") : "") +
    (info?.requireSpec && !state.selectedChange ? hint(l("specRequired")) : "") +
    (auto && info
      ? '<div class="autoAccess">' + warn(l("trustHelp")) + box("trust", l("trust"), !!c.trust) + "</div>"
      : "") +
    '</div><div class="feedback" role="alert" id="createError" hidden></div>' +
    '<aside id="providerOffer" class="rdWelcome" hidden></aside>';
  hooks.providerOffer();
  if ($("#write")) $("#write").oninput = (e) => (c.write = e.target.value);
  if ($("#note")) $("#note").oninput = (e) => (c.note = e.target.value);
  if ($("#trust")) $("#trust").onchange = (e) => (c.trust = e.target.checked);
  if ($("#useDirectories")) $("#useDirectories").onchange = (e) => {
    c.useDirectories = e.target.checked;
    c.trust = false;
    form();
    $("#useDirectories")?.focus();
  };
  if ($("#targets"))
    $("#targets").onchange = (e) => {
      if (!e.target.value) return;
      c.write = $("#write").value = [...new Set([...lines("#write"), e.target.value])].join("\n");
      e.target.value = "";
    };
  if ($("#newChange"))
    $("#newChange").onchange = (e) => {
      state.selectedChange = e.target.value;
      state.scope = null;
      newFoot();
    };
  $("#composer").hidden = false;
  $("#profile").innerHTML = icon("sliders") + '<span class="cut">' + esc(routeText({ ...s, mode: m })) + "</span>";
  $("#profile").title = l(state.override ? "oneTask" : "defaults");
  membersButton();
  $("#ctx").title = l("window");
  $("#ctx").innerHTML = icon("context") + "<span>" + esc(l("context")) + "</span>";
  newFoot();
  fit();
}
function newFoot() {
  const c = state.conditions;
  $("#footHint").innerHTML = !state.project
    ? button("addProject", l("addProject"), "folderplus")
    : !state.info
      ? button("rescan", l("refreshFolder"), "restore")
      : (c.feature ? button("conditions", "aw/" + c.feature.name, "branch") : "") +
        button(
          "chooseScope",
          state.selectedChange
            ? state.selectedChange + (state.scope ? " · " + state.scope.tasks.length : "")
            : l(state.info.requireSpec ? "specPrepare" : "specFree"),
          "layers",
          "cut",
        ) +
        gap +
        '<span class="hideMid cut">' +
        esc(
          state.info.requireSpec && !state.selectedChange ? l("specWait") : newMode() === "analysis" ? l("readonly") : l("projectData"),
        ) +
        "</span>";
}
actions.reviewOptions = () => settings(true, "roles");
actions.mode = (el) => {
  state.mode = el.dataset.mode;
  state.conditions.feature = null;
  state.conditions.trustFeature = null;
  form();
  $('[data-mode="' + state.mode + '"]').focus();
};
const parts = (value) =>
  (value || "")
    .split(/\r?\n/)
    .map((x) => x.trim())
    .filter(Boolean);
async function newRequest(goal) {
  const info = state.info;
  if (!state.project) {
    if (wantsProject(goal)) {
      await beginProject(goal);
      return;
    }
    addProject();
    return;
  }
  if (!info) throw Error(l("projectMissing"));
  const c = state.conditions,
    mode = newMode(),
    auto = mode === "agent",
    s = setting();
  if (c.reviewRecipient) throw Error(l("agentDraft"));
  if (s.team && !selectedTeam()) throw Error(l("teamStale"));
  if (mode === "code" && !parts(c.write).length) throw Error(l("write") + " · " + l("relative"));
  if (mode === "document" && !c.note?.trim()) throw Error(l("note"));
  if (
    auto &&
    (!available("trust", "scopeAuto", "trustHelp", "confirmTrust") ||
      (c.feature && !available("trustBranch")))
  )
    throw Error(l("noExplanation"));
  if (auto && (!c.trust || (c.feature && (!c.trustFeature || c.trustFeature.sha !== c.feature.sha))))
    throw Error(l("confirmTrust"));
  return {
    goal,
    root: info.root,
    projectKey: info.key,
    policyVersion: info.policy,
    directoryRevision: info.directoryRevision,
    useDirectories: useFolders(),
    settingsRevision: state.settings.revision,
    connectionId: s.connectionId,
    mode,
    change: state.selectedChange,
    ...(state.scope ? { scope: state.scope } : {}),
    write: mode === "code" ? parts(c.write) : [],
    note: mode === "document" ? c.note.trim() : mode === "code" ? c.extraNote || "" : "",
    required: parts(c.required),
    skills: c.skills || [],
    check: info.requiredCheck || c.check || "",
    libraries: s.answerBy === "agent" ? parts(c.libraries) : [],
    ...(auto ? { trust: info.key, trustFeature: c.trustFeature } : {}),
    ...(c.feature && ["code", "agent"].includes(mode) ? { feature: c.feature } : {}),
    ...state.override,
    ...routeRequest(),
  };
}

function prepareView(id = "") {
  const epoch = ++loading;
  if (!hooks.keepInitiative?.()) close();
  if (document.body.classList.contains("full")) expand(false);
  if (media.matches) panel(false);
  savePosition();
  clearView();
  Object.assign(state, {
    view: id,
    windowView: null,
    current: null,
    toRoot: false,
    history: [],
    raw: false,
    after: false,
    before: false,
    conditions: {},
    info: null,
    override: null,
    mode: "analysis",
    selectedChange: "",
    scope: null,
  });
  $("#banner").hidden = true;
  $("#draftError").hidden = true;
  return epoch;
}
async function inspect(project, epoch) {
  const info = await api("inspect", { root: project.root });
  if (epoch !== loading) return;
  if (info.key !== project.key) throw Error(l("replaced"));
  state.info = info;
  state.selectedChange = info.requireSpec && info.changes.length === 1 ? info.changes[0] : "";
  state.scope = null;
  state.conditions.trust = false;
  form();
}
actions.rescan = () => inspect(state.project, loading);
async function fresh(project, remember = true) {
  const carry = !state.current && !state.project && project && !wantsProject(entry.value) ? entry.value : "";
  const epoch = prepareView();
  state.project = project || null;
  rememberView(project ? destination("project", project.key) : null, true);
  breadcrumb();
  form();
  rail();
  await Promise.all([connectDraft(), project ? inspect(project, epoch).catch(feedback) : null]);
  if (epoch !== loading) return;
  if (carry) {
    if (entry.value.trim()) toast(l("useExisting"));
    else {
      entry.value = carry;
      entry.dispatchEvent(new Event("input"));
      await flush();
    }
  }
  if (remember && state.navigation.last) navigate("open", { id: "" }).catch(feedback);
  entry.focus();
  fit();
}
async function openTask(id, remember = true, event = null, target = null) {
  const epoch = prepareView(id);
  if (target) state.windowView = target;
  document.body.classList.remove("new");
  $("#formTop").hidden = true;
  $("#composer").hidden = true;
  $("#footHint").textContent = "";
  $("#pageTitle").textContent = l("loading");
  $("#flow").innerHTML = hint(l("loading"));
  rail();
  await refresh(true, true);
  if (epoch !== loading || !state.current) return;
  const task = state.selected?.id === id ? state.selected : state.tasks.get(id);
  if (remember && state.navigation.last !== id) await navigate("open", { id }).catch(feedback);
  if (epoch !== loading || state.current?.id !== id) return;
  if (target?.event) delete state.windowView.event;
  const focused = !state.toRoot && state.current.focus;
  rememberView(target || destination(focused ? "stage" : "task", state.current.projectKey, id, focused));
  if (event && event !== task?.attention) toast(l("eventChanged"));
  else if (!target?.node || target.node === state.current.focus) showEvent(task, event);
  $("#pageTitle").focus({ preventScroll: true });
  if (target?.node && state.current.focus !== target.node)
    await actions.stage({ dataset: { id: target.node } });
}
async function preferences(value, remote = false) {
  const prior = state.settings;
  if (prior && prior.revision > value.revision) return;
  const lang = language(),
    changed = !prior || lang !== value.language;
  state.settings = value;
  locale(value.language);
  scaleWorkspace(value.scale);
  if (!settingWidth) width(value.width);
  drawShortcutOffer();
  if (changed) {
    staticLabels();
    rail();
    breadcrumb();
    if (value.languageFallback) toast(l("languageFallback"));
    if (language() !== value.language) toast(l("missingLanguage"));
    if (remote && prior && inboxOpen()) drawInbox();
    else if (remote && prior && $("#modal").open) hooks.relabel?.();
    entry.placeholder = l(state.current?.question ? "answerHint" : state.current ? "continue" : "compose");
  }
  if (!prior) return;
  const roleChange = ["connectionId", "agentProfile", "route", "models", "answerBy", "window", "split", "reviewer"].some(
    (k) => JSON.stringify(prior[k]) !== JSON.stringify(value[k]),
  );
  if (!state.current && !state.view && (changed || roleChange)) {
    if (roleChange) {
      state.conditions.trust = false;
      state.conditions.trustFeature = null;
      if (remote && !state.override && entry.value.trim() &&
          (prior.connectionId !== value.connectionId ||
           JSON.stringify(prior.agentProfile) !== JSON.stringify(value.agentProfile))) {
        state.conditions.reviewRecipient = true;
        toast(l("agentDraft"));
      } else if (remote) toast(l("settingsUpdated"));
    }
    form();
    await connectDraft();
  } else if (changed && state.current) await renderTask();
}
function updateList(batch) {
  if (batch.reset) {
    state.tasks.clear();
    state.more = batch.more;
    state.offset = batch.tasks.length;
  }
  for (const id of batch.removed || []) {
    searchPage?.items.delete(id);
    notices.delete(id);
    if (state.selected?.id === id) state.selected = null;
    if (state.tasks.delete(id)) state.offset = Math.max(0, state.offset - 1);
  }
  for (const t of batch.tasks || []) {
    if (!batch.reset && !state.tasks.has(t.id)) state.offset++;
    state.tasks.set(t.id, t);
  }
}
let serial = Promise.resolve(),
  backoff = 0;
function refresh(force = false, switched = false) {
  const epoch = loading;
  const next = serial.then(async () => {
    if (epoch !== loading || state.stopped) return;
    const s = state.services,
      task = state.current;
    const after = state.history.at(-1)?.n;
    const batch = await api("workspace", {
      cursor,
      id: state.view,
      ...(state.windowView ? { windowView: state.windowView } : {}),
      open: !!force,
      ...(after != null ? { after } : {}),
    });
    if (epoch !== loading) return;
    if (s.profile && batch.profile && s.profile !== batch.profile) {
      state.stopped = true;
      throw Error(l("closed"));
    }
    if (backoff) {
      backoff = 0;
      feedback(null);
    }
    const auth = s.login !== batch.login || (batch.connections &&
      JSON.stringify(s.connections) !== JSON.stringify(batch.connections));
    for (const key of [
      "profile",
      "windowProtocol",
      "busy",
      "waiting",
      "active",
      "login",
      "fault",
      "workers",
      "maxWorkers",
      "version",
      "home",
      "strict",
      "disabled",
      "pendingTrees",
      "connections",
      "teams",
      "shortcutOffer",
      "limit",
      "maxRestarts",
      "turnSeconds",
    ])
      if (key in batch) s[key] = batch[key];
    if (batch.teams && !state.current && state.override?.team && !selectedTeam()) form();
    if (cursor && batch.settings) hooks.connectionsChanged();
    if (cursor && cursor.seq !== batch.cursor?.seq) hooks.initiativesChanged?.();
    cursor = batch.cursor;
    if (batch.navigation && batch.navigation.revision >= state.navigation.revision)
      state.navigation = batch.navigation;
    if (batch.attention) counts = batch.attention;
    if (batch.selected) state.selected = batch.selected;
    for (const id of batch.removed || []) detachedDraft(forgetRemoved(id, ""));
    if (batch.removed?.length || batch.reset) {
      searchSeq++;
      searchPage = null;
    }
    const gone = (task && batch.current?.id === task.id)
      ? task.plan.items.filter((x) => !batch.current.plan.items.some((y) => y.id === x.id)) : [];
    for (const row of gone) detachedDraft(forgetRemoved(task.id, row.id));
    if (batch.tasks || batch.removed) updateList(batch);
    if ((attention || inboxOpen()) && batch.attention) {
      if (batch.reset) await loadNotices();
      else {
        let changed = false;
        for (const id of batch.removed || []) if (notices.delete(id)) changed = true;
        for (const t of batch.tasks || []) {
          if (needsInput(t) || (t.attention && !t.seen)) {
            notices.set(t.id, t);
            changed = true;
          } else if (notices.delete(t.id)) changed = true;
        }
        if (changed) {
          noticeCursor = batch.cursor;
          if (inboxOpen()) drawInbox();
        }
      }
      if (epoch !== loading) return;
    }
    if (batch.settings && batch.settings.revision !== state.settings?.revision)
      await preferences(batch.settings, true);
    else if ("shortcutOffer" in batch) drawShortcutOffer();
    if (batch.tasks || batch.navigation || batch.removed) {
      rail();
      if (state.more && query.value.trim() && (batch.tasks?.length || batch.removed?.length || batch.reset)) {
        clearTimeout(searchTimer);
        searchTimer = setTimeout(safe(searchAll), 160);
      }
    }
    if (s.fault) feedback(l("serviceFault"));
    if ("current" in batch) {
      if (!batch.current) {
        if (state.view) detachedDraft(forgetRemoved(state.view, ""));
        state.selected = null;
        await fresh(state.project, false);
        return;
      }
      const t = (state.current = batch.current);
      if (t.focus !== task?.focus)
        state.toRoot = !!(t.focus && state.windowView && state.windowView.node !== t.focus);
      if (t.revision !== task?.revision) state.raw = false;
      const item = state.tasks.get(t.id);
      state.project = selectProject(item?.projectKey || t.projectKey) || {
        name: leaf(t.feature?.source || t.root),
        root: t.feature?.source || t.root,
        key: t.projectKey,
      };
      breadcrumb();
      if (gone.length) {
        if ($("#modal").open && ["plan","stage","removal"].includes($("#modal").dataset.kind)) close();
        batch.events = await api("history", { id: t.id });
        if (epoch !== loading) return;
      }
      const reset = !!batch.reset || switched || !state.history.length || gone.length > 0;
      mergePage(batch.events, { reset });
      if (!reset && state.after && !batch.events.items.length) state.after = false;
      await renderTask({ switching: switched });
      if (!switched && epoch === loading && t.id === state.selected?.id)
        showEvent(state.selected);
    } else if (state.current) {
      if (auth) await renderTask();
      else drawTools();
    }
    if (batch.reset && task && batch.current?.id === task.id && state.before) state.after = false;
  });
  serial = next.catch(() => {});
  return next;
}
let polling = false;
async function cycle() {
  clearTimeout(state.timer);
  if (state.stopped || document.hidden || polling) return;
  polling = true;
  try {
    await pollWorkspace();
  } finally {
    polling = false;
    if (!state.stopped && !document.hidden)
      state.timer = setTimeout(cycle, backoff || (state.services.busy || state.after ? 900 : 3800));
  }
}
async function pollWorkspace() {
  if (state.stopped || document.hidden) return;
  try {
    await refresh();
  } catch (e) {
    if (e.code === "windowTarget" && state.windowView) {
      detachedDraft(forgetRemoved(state.view, ""));
      rememberView(null);
      cursor = null;
      await fresh(null, false);
      if (!detached.open) projectDialog(true);
      feedback(l("windowTargetGone"));
    }
    backoff = Math.min(30000, (backoff || 1000) * 2);
    feedback(e);
  }
}
hooks.target = async (root) => {
  state.toRoot = root;
  updateWindowActions();
  const t = state.current;
  if (t) {
    const node = root ? "" : t.focus;
    const target = destination(node ? "stage" : "task", t.projectKey, t.id, node);
    state.windowView = target;
    rememberView(target);
  }
  await renderTask();
  entry.focus();
};
hooks.preferences = preferences;
hooks.form = form;
hooks.refresh = refresh;
hooks.fresh = fresh;
hooks.openCreated = async (item, original) => {
  if (original && !state.current && !state.project && entry.value === original) {
    entry.value = "";
    entry.dispatchEvent(new Event("input"));
    await flush();
  }
  await refresh(true);
  await fresh(selectProject(item.project) || { key: item.project, root: item.root, name: item.name });
};
hooks.open = openTask;
hooks.projects = projects;
hooks.initiativeTask = async (id) => {
  await protectInput();
  await openTask(id);
};
hooks.oneTask = async (project, text) => {
  await protectInput();
  await fresh(project);
  if (state.current || state.project?.key !== project.key) return;
  if (entry.value.trim()) return toast(l("inOccupied"));
  entry.value = text;
  entry.dispatchEvent(new Event("input"));
  await flush();
  entry.focus();
  fit();
};
hooks.newRequest = newRequest;
hooks.stop = () => {
  $("#shell").hidden = true;
  $("#boot").hidden = false;
  $("#boot").textContent = l("stopped");
};
$("#fresh").onclick = safe(() => fresh(state.project));
$("#inspect").onclick = () => details();
$("#profile").onclick = () => (state.current ? details("sessionInfo") : state.override?.team ? pickTeam() : settings(true));
$("#ctx").onclick = contextDialog;
$("#currentState").onclick = () => (state.current ? details() : settings());
document.addEventListener("keydown", (event) => {
  if (detached.open || $("#modal").open || event.isComposing) return;
  if (event.key === "Escape" && media.matches && document.body.classList.contains("showRail")) {
    panel(false);
    return;
  }
  if (document.body.classList.contains("full")) return;
  if (event.altKey && event.code === "KeyN") {
    event.preventDefault();
    $("#fresh").click();
  }
  if ((event.ctrlKey || event.metaKey) && event.code === "KeyK") {
    event.preventDefault();
    panel(true);
    query.focus();
    query.select();
  }
  if (event.key === "Escape" && event.target === query) {
    actions.clear();
    event.preventDefault();
  }
  if (nav.contains(event.target) && ["ArrowUp", "ArrowDown"].includes(event.key)) {
    const list = $$("#projects button"),
      index = list.indexOf(event.target);
    if (index >= 0) {
      event.preventDefault();
      list[index + (event.key === "ArrowUp" ? -1 : 1)]?.focus();
    }
  }
});
document.addEventListener("visibilitychange", () => {
  if (document.hidden) clearTimeout(state.timer);
  else if (state.settings) cycle();
});
hooks.openHere = async (target) => {
  await protectInput();
  await selectDestination(target);
};
actions.openGroup = (el) => hooks.openHere(destination("project", el.dataset.id));
async function selectDestination(target) {
  const resolved = await api("view-resolve", { target });
  const selected = resolved.target;
  if (selected.kind === "picker") {
    await fresh(null, false);
    rememberView(selected);
    projectDialog(true);
    return;
  }
  if (selected.kind === "project") {
    const rows = [...resolved.items];
    let more = resolved.more;
    while (more) {
      const page = await api("view-resolve", { target: selected, offset: rows.length });
      rows.push(...page.items);
      more = page.more;
    }
    const group = projects(new Map(rows.map((t) => [t.id, t]))).find((p) => p.key === selected.project);
    if (!group || group.hidden) throw Error(l("windowTargetGone"));
    await fresh(group, false);
    state.windowView = selected;
    rememberView(selected);
    dialog(
      group.name,
      hint(l("windowProject")) + (group.items.map(card).join("") || hint(l("empty"))),
      button("dismiss", l("close")) + button("startInWindow", l("new"), "compose", "mainButton"),
      "windowList",
    );
    return;
  }
  await openTask(selected.id, false, selected.event, selected);
}
$("#modal").addEventListener("close", () => {
  if ($("#modal").open || $("#modal").dataset.kind !== "windowList" || state.view || !state.project) return;
  rememberView(destination("project", state.project.key), true);
});
actions.startInWindow = () => {
  rememberView(destination("project", state.project.key), true);
  close();
  entry.focus();
};
async function restoreDestination(target) {
  try {
    if (target.kind === "project" && target.compose === true) {
      const { compose, ...address } = target;
      const { target: checked, items } = await api("view-resolve", { target: address });
      const group = projects(new Map(items.map((t) => [t.id, t]))).find((p) => p.key === checked.project);
      if (!group || group.hidden) throw Error(l("windowTargetGone"));
      await fresh(group, false);
      state.windowView = checked;
      return;
    }
    await selectDestination(target);
  } catch (error) {
    if (error.lost || error.message === l("closed")) throw error;
    rememberView(null);
    await fresh(null, false);
    projectDialog(true);
    feedback(l("windowTargetGone"));
  }
}
async function start() {
  await refresh();
  startDiscovery();
  const target = await registerWindow(cursor);
  rail();
  $("#boot").hidden = true;
  $("#shell").hidden = false;
  theme(storage("theme") || (matchMedia("(prefers-color-scheme:dark)").matches ? "night" : "day"));
  document.body.classList.toggle("compact", storage("compact") === "1");
  adapt();
  const last = state.navigation.last;
  const jump = sessionStorage.getItem("stolz:studio");
  if (/^task\/[0-9a-f]{32}$/.test(jump)) {
    sessionStorage.removeItem("stolz:studio");
    const id = jump.slice(5);
    await openTask(id, false);
    if (state.current?.id === id) {
      if (state.current.reviewStep) actions.reviewInfo();
      else await actions.routeMembers($("#members"));
    }
  } else if (jump === "projects") {
    sessionStorage.removeItem("stolz:studio");
    await fresh(null, false);
    projectDialog();
  } else if (sessionStorage.getItem("stolz:studio") === "open") {
    sessionStorage.removeItem("stolz:studio");
    await fresh(null, false);
    await actions.studio($("#studio"));
  } else if (target) await restoreDestination(target);
  else if (last) await openTask(last, false);
  else await fresh(selectProject(state.navigation.added) || projects().find((x) => !x.hidden), false);
  state.timer = setTimeout(cycle, 1200);
}
start().catch((e) => {
  const boot = $("#boot");
  if (boot.hidden) {
    feedback(e);
    state.timer = setTimeout(cycle, 3500);
  } else {
    boot.textContent = e.message + " ";
    const btn = document.createElement("button");
    btn.textContent = l("reconnect");
    btn.onclick = () => location.reload();
    boot.append(btn);
  }
});
