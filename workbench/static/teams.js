// A named team is a local preset. Only an explicit, versioned choice travels with a task.
import { l, number, date } from "./locale.js";
import {
  $, $$, actions, api, area, box, button, close, confirm, copy, datum, dialog, esc,
  field, hint, hooks, icon, input, requestFor, select, state, toast, uid, warn,
} from "./widgets.js";

const roles = ["primary", "planner", "reviewer", "delegate", "documentation"];
const marks = { primary: "code", planner: "layers", reviewer: "check", delegate: "question", documentation: "doc" };
const suffix = (role) => role[0].toUpperCase() + role.slice(1);
export const roleName = (role) => role.startsWith("reviewer-")
  ? l("teamReviewer") + " " + role.slice(9) : l("team" + suffix(role));
export const roleHelp = (role) => l("teamHelp" + suffix(role));
const title = (s) => "<h3>" + esc(s) + "</h3>";
const main = (action, key) => button(action, l(key), "check", "mainButton");
const leave = () => button("dismiss", l("close"));
const live = (el) => el.isConnected && $("#modal").open;
const oneLine = (a) => [a.label, a.model?.id, a.model?.effort].filter(Boolean).join(" · ");
const teamList = () => state.services.teams || { revision: 0, items: [] };
const teamRoles = (row) => roles.filter((k) => row.roles[k]);
const keyFor = (a) => a?.connection === "api" ? "api/" + a.profile : a?.connection || "";
const stamp = (team) => ({ id: team.id, revision: team.revision });
const shortName = (team) => team.name + (teamList().items.filter((t) => t.name === team.name).length > 1
  ? " · " + team.id.slice(0, 6) : "");

export function roleSummary(team, task) {
  return teamRoles(team).map((role) => {
    const row = team.roles[role], seen = task?.appliedModels?.[role],
      attempts = (task?.roleAttempts || []).filter((x) => x.role === role);
    return '<div class="teamSummary">' + icon(marks[role]) + '<div><strong>' +
      esc(roleName(role)) + '</strong> · ' + esc(oneLine(row)) +
      hint(row.recipient + (row.protocol ? " · " + row.protocol : "")) +
      hint(roleHelp(role)) +
      (task ? datum(l("teamUsed"), number(attempts.length) + " / " + number(row.budget)) +
        (attempts.length ? datum(l("applied"), seen?.id ? oneLine(seen) : l("teamUnknown")) : "") +
        (attempts.at(-1)?.state === "unknown" ? warn(l("teamNoResult")) : "")
        : datum(l("teamCap"), number(row.budget))) + "</div></div>";
  }).join("");
}

export function teamSettings(tabs) {
  const snapshot = teamList();
  const back = () => teamSettings(tabs);
  dialog(l("settings"), tabs + hint(l("teamExplain")) +
    snapshot.items.map((row, i) => {
      const attr = "data-row=" + i;
      return '<section class="teamLine"><div class="row wrap"><strong class="cut">' +
        esc(shortName(row)) + '</strong><span class="sp"></span>' +
        button("editTeam", l("teamEdit"), "sliders", "subButton", attr) +
        button("deleteTeam", l("teamRemove"), "trash", "danger", attr) + "</div>" +
        hint(teamRoles(row).map((role) => roleName(role) + " · " + row.roles[role].label).join("  /  ")) +
        hint(Object.values(row.projects).join(" · ")) + "</section>";
    }).join("") + button("newTeam", l("teamNew"), "plus", "mainButton"), leave(), "team");
  actions.newTeam = (el) => edit(el, snapshot, null, back);
  actions.editTeam = (el) => edit(el, snapshot, snapshot.items[Number(el.dataset.row)], back);
  actions.deleteTeam = (el) => {
    const row = snapshot.items[Number(el.dataset.row)];
    confirm("teamRemove", l("teamRemoveNote"), async (ok) => {
      const response = await api("team-drop", { revision: snapshot.revision, id: row.id, confirmed: true });
      state.services.teams = response;
      if (live(ok)) back();
      hooks.form();
    }, title(shortName(row)));
  };
}

export function selectionKit(profiles, claude = null) {
  const cache = new Map(), services = state.services.connections || [];
  const profileFor = (a) => profiles.find((p) => p.id === a?.profile);
  const stale = (a) => a?.connection === "api" && profileFor(a)?.revision !== a.profileRevision;
  const items = (primary = false, role = "") => [
    ...(claude?.roles.includes(role) ? [["claude", claude.label]] : []),
    ...services.map((r) => [r.id, r.label]),
    ...(!primary ? profiles.map((r) => ["api/" + r.id, r.name + " · API"]) : []),
  ];
  const create = (id, budget) => {
    if (!id) return null;
    const base = { connection: id, budget, model: {} };
    if (id.startsWith("api/")) {
      const row = profiles.find((p) => "api/" + p.id === id);
      return { ...base, connection: "api", profile: row.id, profileRevision: row.revision, label: row.name,
        recipient: row.base, model: row.model ? { id: row.model, ...(row.effort && { effort: row.effort }) } : {} };
    }
    if (id === "claude" && claude)
      return { ...base, model: claude.model, label: claude.label, agentProfile: claude.profile };
    const selected = cache.get(id)?.profile;
    return { ...base, label: services.find((s) => s.id === id)?.label, ...(selected && { agentProfile: selected }) };
  };
  function catalog(a) {
    const row = profileFor(a), values = cache.get(keyFor(a))?.models || [];
    if (!row?.model) return values;
    return [{ id: row.model, efforts: row.efforts }, ...values.filter((m) => m.id !== row.model)];
  }
  async function load(a) {
    let source;
    if (a.connection === "api") {
      const result = await api("api-catalog", { profile: a.profile, revision: a.profileRevision });
      if (result.error) throw Error(l("apiIssue_" + result.error));
      source = { models: Object.keys(result.models).map((id) => ({ id, efforts: [] })) };
    } else {
      source = await api("models", { connectionId: a.connection });
      if (source.profile) a.agentProfile = source.profile;
    }
    cache.set(keyFor(a), source);
  }
  function controls(a, prefix, action, attrs = "") {
    if (stale(a)) return warn(l("teamMissing"));
    if (a.connection === "claude") return claude && a.agentProfile?.program === claude.profile.program
      ? hint([claude.profile.recipient, claude.model.id, l("spClaudeRole")].join(" · ")) : warn(l("checkFirst"));
    const id = a.model?.id || "", list = catalog(a), found = list.find((m) => m.id === id);
    const apiRole = a.connection === "api", profile = profileFor(a);
    const options = [[ "", l(apiRole ? "apiNoModel" : "native") ],
      ...(id && !found ? [[id, id]] : []), ...list.map((m) => [m.id, m.id])];
    const efforts = new Set(found?.efforts || []);
    if (a.model?.effort) efforts.add(a.model.effort);
    const dest = apiRole ? profile?.base : a.agentProfile?.recipient || a.recipient;
    return (dest ? hint(l("teamReply") + " · " + dest) : "") +
      (apiRole && !profile?.ready ? warn(l("apiKeyMissing")) : "") +
      '<div class="grid">' + field(l("model"), select(prefix + "Model", options, id)) +
      (efforts.size ? field(l("effort"), select(prefix + "Effort",
        [["", l("default")], ...[...efforts].map((e) => [e, e])], a.model?.effort || "")) : "") +
      "</div>" + button(action, l("teamCheck"), "restore", "subButton", attrs) +
      (cache.has(keyFor(a)) && id && (!found || (a.model.effort && !found.efforts?.includes(a.model.effort)))
        ? warn(l("invalidChoice")) : "");
  }
  function validate(a) {
    if (stale(a)) throw Error(l("teamMissing"));
    if (a.connection === "api" && !a.model?.id) throw Error(l("apiNoModel"));
    if (!["api", "gigacode"].includes(a.connection) && !a.agentProfile) throw Error(l("checkFirst"));
    if (cache.has(keyFor(a)) && a.model?.id && !catalog(a).some((m) =>
      m.id === a.model.id && (!a.model.effort || m.efforts.includes(a.model.effort)))) throw Error(l("invalidChoice"));
  }
  return { items, create, controls, load, validate, keyFor };
}

async function edit(el, snapshot, source, back) {
  const { profiles, claude } = await api("api-profiles");
  if (!live(el)) return;
  const kit = selectionKit(profiles.filter((p)=>p.protocol !== "effects"), claude), choices = new Set([state.project?.root, ...Object.values(source?.projects || {})]);
  for (const p of Object.values(state.navigation.projects)) choices.add(p.root);
  for (const t of state.tasks.values()) choices.add(t.source || t.root);
  const roots = [...choices].filter(Boolean);
  const initial = state.settings;
  const author = initial.connectionId === "manual" ? { connection: "gigacode" } : {
    connection: initial.connectionId, model: initial.models.primary,
    ...(initial.agentProfile && { agentProfile: initial.agentProfile }),
  };
  const draft = structuredClone(source || { name: "", roles: { primary: author }, rounds: 3 });
  const selected = new Set(source ? Object.values(source.projects) : [state.project?.root].filter(Boolean));
  let active = "primary";
  const chooser = () => {
    const a = draft.roles[active], primary = active === "primary";
    const list = [...(primary ? [] : [["", l("teamOff")]]), ...kit.items(primary, active)];
    if (a && !list.some(([value]) => value === keyFor(a))) list.push([keyFor(a), l("teamMissing")]);
    return '<div class="teamRoleHead">' + icon(marks[active]) + title(roleName(active)) + "</div>" +
      hint(roleHelp(active)) + (primary && a.connection === "gigacode" ? hint(l("teamManaged")) : "") +
      field(l("teamKit"), select("member", list, keyFor(a))) +
      (a ? kit.controls(a, "member", "checkMember") +
        '<div class="grid">' + field(l("teamCap"), input("memberCap", a.budget ?? state.services.limit, "",
          'type="number" min="1" max="500" step="1"')) +
        (active === "reviewer" ? field(l("reviewRounds"),
          select("teamRounds", [1,2,3,4,5].map((n) => [n, number(n)]), draft.rounds)) : "") + "</div>" : "") +
      (!primary && !profiles.length ? hint(l("teamConnectFirst")) : "");
  };
  function render(focus) {
    const body = $("#teamMembers");
    const scroll = $("#dialogText").scrollTop;
    body.innerHTML = '<div class="teamRoles" role="group" aria-label="' + esc(l("roles")) + '">' +
      roles.map((name) => {
        const a = draft.roles[name];
        return '<button type="button" class="teamRole" aria-pressed="' + (active === name) +
          '" data-act="editRole" data-role="' + name + '">' + icon(marks[name]) +
          '<span><strong>' + esc(roleName(name)) + '</strong><small>' +
          esc(a ? a.label || state.services.connections.find((r) => r.id === a.connection)?.label || l("teamMissing")
            : l("teamOff")) + '</small></span>' + (a ? icon("check") : "") + "</button>";
      }).join("") + '</div><div class="teamPanel">' + chooser() + "</div>";
    $("#member").onchange = (e) => {
      const row = kit.create(e.target.value, draft.roles[active]?.budget ?? state.services.limit);
      if (row) draft.roles[active] = row;
      else delete draft.roles[active];
      render("#member");
    };
    const a = draft.roles[active];
    if ($("#memberModel")) $("#memberModel").onchange = (e) => {
      a.model = e.target.value ? { id: e.target.value } : {};
      render("#memberModel");
    };
    if ($("#memberEffort")) $("#memberEffort").onchange = (e) => {
      if (e.target.value) a.model.effort = e.target.value;
      else delete a.model.effort;
    };
    if ($("#memberCap")) $("#memberCap").oninput = (e) => a.budget = Number(e.target.value);
    if ($("#teamRounds")) $("#teamRounds").onchange = (e) => draft.rounds = Number(e.target.value);
    $("#dialogText").scrollTop = scroll;
    if (focus) $(focus)?.focus({ preventScroll: true });
  }
  dialog(l(source ? "teamEdit" : "teamNew"),
    field(l("teamTitle"), input("teamName", draft.name, l("teamNameHint"), 'maxlength="80"')) +
    '<div id="teamMembers"></div>' + hint(l("teamGrantHint")) +
    title(l("apiPermitted")) + (roots.length ? '<div class="apiRoots">' +
      roots.map((r, i) => box("teamRoot" + i, r, selected.has(r), 'data-index="' + i + '"')).join("") +
      "</div>" : hint(l("teamNewProject"))) + (source ? hint(l("teamChange")) : "") +
    hint(l("teamNotice")) + box("teamApproved", l("teamAccess")),
    button("listTeams", l("back")) + main("saveTeam", "save"), "team");
  $("#teamApproved").onchange = () => { $("#dialogError").hidden = true; };
  actions.listTeams = back;
  actions.editRole = (el) => {
    active = el.dataset.role;
    render('[data-role="' + active + '"]');
  };
  actions.checkMember = async (target) => {
    const value = draft.roles[active];
    $("#teamApproved").checked = false;
    target.textContent = l("loading");
    try {
      await kit.load(value);
      if (live(target)) render("#memberModel");
    } finally {
      if (live(target)) target.textContent = l("teamCheck");
    }
  };
  actions.saveTeam = async (save) => {
    const name = $("#teamName").value.trim();
    const picked = $$("#dialogText [data-index]:checked").map((x) => roots[Number(x.dataset.index)]);
    if (!name || !picked.length || !$("#teamApproved").checked) throw Error(l("teamUnsaved"));
    for (const name of teamRoles(draft)) {
      try {
        kit.validate(draft.roles[name]);
      } catch (e) {
        active = name;
        render("#member");
        throw e;
      }
    }
    const result = await api("team-save", { id: draft.id, revision: snapshot.revision,
      name, roles: draft.roles, rounds: draft.rounds, roots: picked, approved: true });
    state.services.teams = result;
    if (live(save)) {
      back();
      toast(l("saved"));
    }
    hooks.form();
  };
  $("#teamMembers").onchange = () => { $("#teamApproved").checked = false; };
  for (const root of $$("#dialogText [data-index]")) root.onchange = () => { $("#teamApproved").checked = false; };
  render(source ? null : "#teamName");
}

export function selectedTeam() {
  const ref = state.override?.team;
  return ref && teamList().items.find((x) =>
    x.id === ref.id && x.revision === ref.revision && x.projects[state.info?.key] === state.info?.root);
}

export function teamButton() {
  if (!state.info || state.services.disabled?.includes("teams")) return "";
  const row = selectedTeam();
  return button("pickTeam", row ? shortName(row) : state.override?.team ? l("teamStale") : l("team"),
    "layers", "cut teamChoice", 'aria-label="' + esc(row ? l("teamUse") + " · " + shortName(row) : l("teamUse")) + '"');
}

export function pickTeam() {
  const list = teamList().items.filter((x) => x.projects[state.info?.key] === state.info?.root);
  const info = state.info;
  const apply = (row) => {
    if (!info || state.info !== info || state.current) throw Error(l("teamStale"));
    state.conditions.reviewRecipient = false;
    state.conditions.trust = false;
    state.conditions.trustFeature = null;
    if (row) {
      const a = row.roles.primary;
      state.override = {
        connectionId: a.connection, agentProfile: a.agentProfile || null, route: "cli",
        models: { primary: a.model, delegate: "inherit" }, team: stamp(row),
        answerBy: row.roles.delegate ? "agent" : "user",
        reviewer: { enabled: !!row.roles.reviewer, model: "inherit", rounds: row.rounds },
        split: state.settings.split, window: state.settings.window,
      };
      if (!selectedTeam()) throw Error(l("teamStale"));
    } else state.override = null;
    close();
    hooks.form();
    $("#entry").focus();
  };
  const display = (row) => {
    dialog(l("teamAsk"), field(l("team"), select("pickRoster", [
      ["", l("teamActive")], ...list.map((item) => [item.id, shortName(item)]),
    ], row?.id || "")) + (row ? hint(l("teamChooseNote")) +
        (row.roles.primary.connection === "gigacode" ? hint(l("teamManaged")) : "") + roleSummary(row) + hint(l("teamNotice")) :
      hint(l("teamExplain"))) + button("manageTeams", l("teams"), "sliders", "linkLine"),
      leave() + main("useTeam", "apply"), "team");
    $("#pickRoster").onchange = (e) => {
      display(list.find((x) => x.id === e.target.value));
      $("#pickRoster").focus();
    };
    actions.useTeam = () => apply(row);
    actions.manageTeams = () => hooks.teamOptions();
  };
  display(selectedTeam());
}
actions.pickTeam = pickTeam;

export function teamActivity(task) {
  if (!task.team) return "";
  const doc = task.team.roles.documentation, planner = task.teamPlan, notes = (task.teamNotes || [])
    .filter((x) => x.node === (task.focus || "") && x.revision === task.revision);
  return '<div class="teamActivity"><div class="row wrap">' +
    button("teamInfo", task.team.name, "layers", "subButton") +
    (doc && task.result && ["review", "done"].includes(task.state) && !task.released && !task.question
      ? button("teamDocument", l("teamCopy"), "doc", "subButton") : "") +
    "</div>" +
    (planner?.state === "ready" && !task.focus && planner.revision === task.revision
      ? '<details><summary>' + esc(l("teamPlan")) + '</summary><div class="teamText">' +
        esc(planner.text) + "</div></details>" : "") +
    (planner?.state === "unknown" ? warn(l("teamNoResult")) : "") +
    notes.map((row) => '<details><summary>' + esc(l("teamDraft") + " · " + date(row.at)) +
      '</summary><div class="teamText">' + esc(row.text) + "</div>" +
      button("teamCopyNote", l("copy"), "copy", "subButton", 'data-id="' + esc(row.id) + '"') +
      "</details>").join("") + "</div>";
}

actions.teamCopyNote = (el) => copy(state.current.teamNotes.find((x) => x.id === el.dataset.id).text);
actions.teamInfo = () => {
  const task = state.current;
  dialog(task.team.name, roleSummary(task.team, task) +
    title(l("teamCalls")) + [...(task.roleAttempts || [])].reverse().map((x) =>
      datum(roleName(x.role) + " · " + date(x.at), [
        l(x.state === "unknown" ? "teamUnknown" : x.state === "received" ? "teamReceived" : "teamTurn"),
        x.model?.id, x.model?.effort, l("version") + " " + number(x.revision),
      ].filter(Boolean).join(" · "))).join(""), leave(), "team");
};
actions.teamDocument = () => {
  const t = state.current;
  const selection = getSelection(), a = t.team.roles.documentation;
  const selected = selection && !selection.isCollapsed && $("#flow").contains(selection.anchorNode) &&
    $("#flow").contains(selection.focusNode) ? selection.toString().trim() : "";
  dialog(l("teamCopy"), datum(l("teamReply"), oneLine(a)) + hint(a.recipient) +
    field(l("teamInstruction"), area("noteGoal", l("teamExample"), "", 3)) +
    field(l("teamFragment"), area("noteText", selected || t.result, "", 10)) + hint(roleHelp("documentation")),
    leave() + main("sendDocument", "teamSend"), "team");
  const request = uid();
  actions.sendDocument = async (target) => {
    const data = { ...requestFor(t), team: stamp(t.team), request,
      instruction: $("#noteGoal").value, fragment: $("#noteText").value, confirmed: true };
    if (!data.instruction.trim() || !data.fragment.trim() || data.fragment.length > 24000)
      throw Error(l("error_input"));
    target.textContent = l("loading");
    try {
      const row = await api("team-document", data);
      if (live(target)) {
        dialog(l("teamDraft"), '<div class="teamText">' + esc(row.text) + "</div>",
          leave() + button("copyDocument", l("copy"), "copy", "mainButton"), "team");
        actions.copyDocument = () => copy(row.text);
      }
    } finally {
      if (live(target)) target.textContent = l("teamSend");
      await hooks.refresh(true);
    }
  };
};
