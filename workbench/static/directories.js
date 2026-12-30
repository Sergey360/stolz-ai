import { l } from "./locale.js";
import {
  $, actions, api, box, button, close, dialog, esc, field, hint, hooks, ib,
  icon, input, leaf, select, state, toast, uid, warn,
} from "./widgets.js";

const mode = (item) => l(item.mode === "write" ? "dirWrite" : "dirRead");
const summary = (item) =>
  '<span class="dirSummary" title="' + esc(item.path) + '">' +
  '<code>' + esc(item.alias) + '</code> <b>' + esc(leaf(item.path)) + '</b>' +
  '<span>' + esc(mode(item)) + '</span></span>';

export function useFolders() {
  return !state.conditions.feature && state.conditions.useDirectories !== false;
}

export function folderSummary(info, auto, code) {
  if (!info?.directories?.length) return "";
  const on = useFolders();
  const rows = info.directories;
  return '<section class="dirOverview"><div class="row wrap">' +
    button("editDirectories", l("dirExtra") + " · " + rows.length, "folder", "dirHeading") +
    (state.conditions.feature ? hint(l("dirNoFeature")) : box("useDirectories", l("dirUse"), on)) +
    '</div>' + (on ? '<div class="dirTokens">' + rows.map(summary).join("") + '</div>' +
    (auto && rows.some((r) => r.mode === "read") ? warn(l("error_dirAuto")) : "") +
    (code && rows.some((r) => r.mode === "write") ? hint(l("dirAlias")) : "") : "") +
    '</section>';
}

export function taskFolders(t) {
  if (t.feature || t.exerciseKind || t.released) return "";
  return '<div class="dirTokens">' + (t.directories || []).map(summary).join("") + '</div>' +
    (t.state !== "cancelled" ? button("editDirectories", l("dirTitle"), "folder", "linkLine",
      'data-task="' + esc(t.id) + '"') : "");
}

function actionInfo(info) {
  return {
    projectKey: info.key, root: info.root, policyVersion: info.policy,
    directoryRevision: info.directoryRevision,
  };
}

const modes = () => [["read", l("dirRead")], ["write", l("dirWrite")]];
const cleanRows = (rows) => rows.map(({ path, mode }) => ({ path, mode }));

function edit(info, task, back) {
  let rows = info.directories.map((r) => ({...r}));
  let draft = "", choice = "read", request = uid(), pending = false;
  const draw = () => {
    const current = task?.directories || [];
    const same = current.every((old) => rows.some((r) =>
      r.path === old.path && r.alias === old.alias && r.mode === old.mode));
    const stable = JSON.stringify(cleanRows(rows)) === JSON.stringify(cleanRows(info.directories));
    const canApply = task && stable && same && rows.length > current.length &&
      !task.focus && !task.plan && ["done", "review", "manual", "paused", "blocked"].includes(task.state);
    const list = rows.map((item, i) => {
      const attr = 'data-row="' + i + '"';
      return '<div class="dirRow"><div class="dirPath">' +
        '<strong>' + esc(leaf(item.path)) + '</strong> ' +
        (item.alias ? '<code>' + esc(item.alias) + '</code>' : "") +
        '<small>' + esc(item.path) + '</small></div>' +
        select("dirMode" + i, modes(), item.mode, attr + ' aria-label="' + esc(l("dirMode") + " · " + item.path) + '"') +
        ib("removeDirectory", l("dirRemove") + " · " + leaf(item.path), "close", attr) + '</div>';
    }).join("");
    dialog(l("dirTitle") + " · " + info.name,
      '<section class="dirEditor"><div class="dirBase">' + icon("folder") +
      '<div class="dirPath"><strong>' + esc(l("dirMain")) + '</strong><small>' + esc(info.root) + '</small></div></div>' +
      '<h3>' + esc(l("dirExtra")) + '</h3>' + hint(l("dirScope")) + list +
      '<div class="dirAdd">' +
      field(l("dirPath"), input("dirPath", draft, l("dirPath"), 'autocomplete="off" spellcheck="false"')) +
      button("browseDirectory", l("browse"), "folder") +
      select("dirMode", modes(), choice, 'aria-label="' + esc(l("dirMode")) + '"') +
      button("addDirectory", l("dirAdd"), "plus", "subButton") + '</div>' +
      hint(l("dirWriteHint")) + (info.directories.length ? hint(l("dirKeep")) : "") +
      (task ? '<h3>' + esc(l("dirTask")) + '</h3>' +
        '<div class="dirTokens">' + current.map(summary).join("") + '</div>' +
        (!stable ? hint(l("dirPending")) : !same ? warn(l("dirMismatch")) :
          canApply ? hint(l("dirApplyHint")) + (task.route === "auto" ? hint(l("dirWriteHint")) : hint(l("dirFixedTargets"))) : "") : hint(l("dirNewOnly"))) + '</section>',
      button(back, l(back === "dismiss" ? "close" : "back")) +
      (canApply ? button("applyDirectories", l("dirApply"), "check", "mainButton") : "") +
      button("saveDirectories", l("save"), "", canApply ? "subButton" : "mainButton"),
      "directories");
    $("#dirPath").oninput = (e) => { draft = e.target.value; request = uid(); };
    $("#dirMode").onchange = (e) => { choice = e.target.value; request = uid(); };
    rows.forEach((item, i) => {
      $("#dirMode" + i).onchange = (e) => {
        item.mode = e.target.value;
        request = uid();
        draw();
        $("#dirMode" + i).focus();
      };
    });
  };
  actions.browseDirectory = async () => {
    const input = $("#dirPath");
    try {
      const result = await api("select");
      if (result.path && input === $("#dirPath")) {
        draft = input.value = result.path;
        request = uid();
        input.focus();
      }
    } catch {
      input.focus();
      throw Error(l("dirManual"));
    }
  };
  actions.addDirectory = () => {
    if (!draft.trim()) {
      $("#dirPath").focus();
      throw Error(l("dirManual"));
    }
    rows.push({ path: draft.trim(), mode: choice });
    draft = "";
    choice = "read";
    request = uid();
    draw();
    $("#dirPath").focus();
  };
  actions.removeDirectory = (el) => {
    rows.splice(Number(el.dataset.row), 1);
    request = uid();
    draw();
  };
  actions.saveDirectories = async () => {
    if (pending) return;
    if (draft.trim()) actions.addDirectory();
    pending = true;
    const editor = $("#dirPath");
    try {
      const result = await api("project-directories", { ...actionInfo(info), directories: cleanRows(rows), request });
      if (!state.current && state.info?.key === info.key) {
        Object.assign(state.info, result);
        state.conditions.trust = false;
        state.conditions.useDirectories = true;
        hooks.form();
      }
      if ($("#dirPath") !== editor) return;
      if (task) edit({ ...info, ...result }, task, back);
      else close();
      toast(l("saved"));
    } finally { pending = false; }
  };
  actions.applyDirectories = async () => {
    if (pending || !task || state.current?.id !== task.id || draft.trim()) throw Error(l("dirPending"));
    pending = true;
    try {
      await api("task-directories", { ...actionInfo(info), id: task.id, request,
        revision: task.revision, generation: task.generation });
      close();
      await hooks.refresh(true);
      toast(l("dirApplied"));
    } finally { pending = false; }
  };
  draw();
}

actions.editDirectories = async (el) => {
  const task = el.dataset.task ? state.current : null;
  const group = task ? {root: task.root, key: task.projectKey} :
    el.dataset.id ? hooks.projects().find((p) => p.key === el.dataset.id) : state.info;
  if (!group || (el.dataset.task && el.dataset.task !== task?.id)) throw Error(l("projectMissing"));
  const info = await api("inspect", {root: group.root});
  if (info.key !== group.key) throw Error(l("replaced"));
  if (el.isConnected) edit(info, task, el.dataset.id ? "projects" : "dismiss");
};
