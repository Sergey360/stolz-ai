// One local wizard for the project switcher and project-free composer.
// Source links never enter a model request, a task or a persisted chat draft.
import { $, actions, api, box, button, datum, dialog, esc, feedback, field, hint, hooks,
  icon, input, select, uid, warn } from "./widgets.js";
import { available, l } from "./locale.js";

let defaults, plan, inputData, request, chat, revision = 0, lastSuggested = "";
const tr = (key) => l("bp" + key);
const message = (key) => tr(available("bp_" + key) ? "_" + key : "_unavailable");
const main = (act, key, symbol = "go", attrs = "") => button(act, tr(key), symbol, "mainButton", attrs);
const active = () => $("#modal").open && $("#modal").dataset.kind === "bootstrap";
const option = (k, label) => [k, tr(label)];
const back = () => button("dismiss", l("close"));
const execute = async (method, body = {}) => {
  const result = await api("bootstrap-" + method, body);
  if (result.error) throw Object.assign(Error(message(result.error)), { issue: result.error });
  return result;
};
const path = (v) => `<code class="bpPath">${esc(v)}</code>`;
const kind = (value) => !value ? "empty" : /\.(zip|tar\.gz|tgz)(?:\?|$)/i.test(value) ? "archive" : "git";

function indicator(stage) {
  return `<ol class="bpTrack">${["Title", "Plan", "OpenNow"].map((key, i) =>
    `<li class="${i < stage ? "done" : ""}" ${i === stage ? 'aria-current="step"' : ""}>
      <span>${i < stage ? icon("check") : i + 1}</span>${esc(tr(key))}</li>`).join("")}</ol>`;
}
function render(title, content, footer) {
  dialog(tr(title), content, footer, "bootstrap");
}
function pending(rows) {
  if (!rows.length) return "";
  return `<h3>${esc(tr("ResumeTitle"))}</h3>` + rows.map((r) =>
    `<button type="button" class="bpPending" data-act="bpResume" data-id="${r.id}">${icon("restore")}
      <span>${esc(r.root)}<small>${esc(stepLabel(r))}</small></span>${icon("go")}</button>`).join("");
}
function stepLabel(row) {
  if (row.state === "unknown") return tr("Unknown");
  if (row.state === "running") return tr("Busy");
  const map = { setup: "Spec", plan: "Plan", trust: "TrustTitle", ready: "OpenNow" };
  return tr(map[row.state] || "Resume");
}
export function attachProjects() {
  const el = $("#bpPending");
  if (!el) return;
  execute("defaults").then((info) => {
    if (el.isConnected) el.innerHTML = pending(info.pending);
  }).catch(() => {});
}

export function wantsProject(text) {
  return /^(?:create|start|make|set up)\s+(?:a\s+)?(?:new\s+)?project\b/i.test(text.trim())
    || /^(?:(?:пожалуйста[ ,]+)?(?:создай(?:те)?|сделай(?:те)?|заведи(?:те)?|создать|начни)\s+(?:новый\s+)?проект(?=\s|$|[.,:]))/iu.test(text.trim())
    || /^(?:https:\/\/|ssh:\/\/|git@)\S+$/i.test(text.trim());
}
export async function beginProject(text = "", preset = {}) {
  const epoch = ++revision;
  inputData = null;
  plan = null;
  chat = text;
  lastSuggested = "";
  request = uid();
  render("Title", hint(l("loading")), back());
  defaults = await execute("defaults");
  if (!active() || epoch !== revision) return;
  let suggested, issue;
  if (text) {
    try {
      suggested = await execute("suggest", { text });
    } catch (e) {
      issue = e.message;
    }
  }
  if (!active() || epoch !== revision) return;
  lastSuggested = suggested?.name || "";
  edit({ ...suggested, ...preset });
  if (issue) feedback(issue);
}
actions.bpStart = () => beginProject();

function skillField(rows, selected = "", id = "bpSkill") {
  return rows.length ? field(tr("Skill"), select(id, [
    ["", tr("NoSkill")], ...rows.map((r) => [r.id, r.name + " · " + r.source]),
  ], selected)) + hint(tr("SkillHint")) : "";
}

function edit(value = {}) {
  const git = value.git === "clone" ? "none" : value.git || "none";
  const services = defaults.services.map((s) => [s.id, s.account + " · " + s.host]);
  const options = [option("none", "None"), option("local", "LocalGit"), option("origin", "Link")];
  if (services.length) options.push(option("service", "Remote"));
  render("Title", indicator(0) + `<div class="bpForm">
    ${field(tr("Name"), input("bpName", value.name || "", "", 'maxlength="160"'))}
    <div class="bpLocation">
      ${field(tr("Parent"), input("bpParent", value.parent || defaults.parent))}
      ${button("bpBrowse", l("browse"), "folder", "subButton")}
    </div>
    <div id="bpLocationNote" role="status"></div>
    <details ${value.source || chat ? "open" : ""}>
      <summary>${icon("layers")}${esc(tr("From"))}</summary>
      ${field(tr("Source"), input("bpSource", value.source || "", "", 'spellcheck="false" maxlength="4096"'))}
      ${hint(tr("FromHelp"))}
      <div id="bpLocalBox">${box("bpLocal", tr("Local"), value.localGit)}</div>
      <div id="bpSourceMode" aria-live="polite"></div>
    </details>
    <details id="bpGitOptions" ${git !== "none" || value.spec ? "open" : ""}>
      <summary>${icon("branch")}${esc(tr("Settings"))}</summary>
      <div id="bpGitBox">${field("Git", select("bpGit", options, git))}
      <div id="bpOriginBox">${field(tr("Origin"), input("bpOrigin", value.origin || ""))}${hint(tr("OriginHint"))}</div>
      <div id="bpRemoteBox">
        ${field(tr("Service"), select("bpService", services, value.service))}
        <div class="grid">${field(tr("Namespace"), input("bpSpace", value.space || ""))}
        ${field(tr("Slug"), input("bpSlug", value.slug || value.name || ""))}</div>
        ${field(tr("Visibility"), select("bpVisibility", [option("private","Private"),option("public","Public")],
          value.visibility || "private"))}
      </div>${services.length ? "" : hint(tr("ServiceHint"))}</div>
      ${box("bpSpec", tr("Spec"), value.spec)}
      <div id="bpClientBox">${field(tr("ChooseCLI"), select("bpClient",
        [option("none", "NoCLI"), ["gigacode", "GigaCode"], ["codex", "Codex"], ["qwen", "Qwen Code"]],
        value.client || "none"))}${hint(tr("SpecHint"))}</div>
      <div id="bpSkillBox"></div>
    </details>
    <div id="bpOpenExisting"></div>${pending(defaults.pending.filter((r) => r.id !== plan?.id))}
  </div>`, back() + main("bpPlan", "Plan"));
  const source = $("#bpSource"), name = $("#bpName");
  function sync() {
    const raw = source.value.trim(), type = kind(raw), mode = $("#bpGit").value;
    $("#bpGitBox").hidden = type === "git";
    $("#bpOriginBox").hidden = mode !== "origin";
    $("#bpRemoteBox").hidden = mode !== "service";
    $("#bpClientBox").hidden = !$("#bpSpec").checked;
    $("#bpLocalBox").hidden = type !== "git" || /^(?:https?:|ssh:|git@)/i.test(raw);
    $("#bpSourceMode").innerHTML = type === "empty" ? "" :
      hint(tr(type === "git" ? "CloneHelp" : "ArchiveHelp"));
    const suggested = raw.split(/[?#]/)[0].replace(/\/+$/, "").split(/[\\/:]/).pop()
      .replace(/\.(?:git|zip|tgz|tar\.gz)$/i, "");
    if (raw && (!name.value || name.value === lastSuggested)) {
      lastSuggested = suggested;
      name.value = suggested;
    }
    const purposes = new Set($("#bpSpec").checked ? ["openspec"] : []);
    if (type === "git" || mode !== "none") {
      purposes.add("git");
      const match = (type === "git" ? raw : $("#bpOrigin").value).match(/(?:github|gitlab|bitbucket)/i);
      if (mode === "service" && type !== "git") purposes.add("gitlab");
      else if (match) purposes.add(match[0].toLowerCase());
    }
    $("#bpSkillBox").innerHTML = skillField(defaults.skills.filter((s) => s.purposes.some((p) => purposes.has(p))),
      $("#bpSkill")?.value || value.skill);
    $("#bpOpenExisting").replaceChildren();
  }
  $("#bpSpec").onchange = $("#bpGit").onchange = $("#bpOrigin").oninput = source.oninput = sync;
  name.oninput = () => { if (!value.slug) $("#bpSlug").value = name.value; };
  sync();
  name.focus();
}
actions.bpBrowse = async (el) => {
  try {
    const reply = await api("select");
    if (el.isConnected && reply.path) $("#bpParent").value = reply.path;
  } catch {
    if (el.isConnected) $("#bpLocationNote").textContent = l("noPicker");
  }
};
actions.bpPlan = async (el) => {
  const val = (id) => $("#bp" + id)?.value.trim() || "";
  inputData = { name: val("Name"), parent: val("Parent"), source: val("Source"), git: val("Git"),
    localGit: $("#bpLocal").checked && !$("#bpLocalBox").hidden, origin: val("Origin"), service: val("Service"),
    space: val("Space"), slug: val("Slug"), visibility: val("Visibility"), spec: $("#bpSpec").checked,
    client: val("Client"), skill: val("Skill") };
  el.disabled = true;
  try {
    const result = await execute("plan", { ...inputData, request });
    if (el.isConnected) await show(result);
  } catch (e) {
    if (e.issue === "existing" && el.isConnected) {
      $("#bpOpenExisting").innerHTML = button("bpExisting", tr("Open"), "folder", "linkLine");
    }
    throw e;
  } finally {
    el.disabled = false;
  }
};
actions.bpExisting = () => {
  actions.addProject();
  $("#root").value = inputData.parent.replace(/[\\/]+$/, "") + "/" + inputData.name;
};

function overview(item) {
  const src = item.source, origin = item.origin, service = item.service;
  const git = { none: "None", local: "LocalGit", origin: "Link", service: "Remote", clone: "Clone" }[item.git];
  const action = item.state === "trust" ? "TrustTitle" : item.state === "running" ? "Busy" : "Overview";
  return indicator(action === "TrustTitle" ? 2 : 1) +
    `<div class="bpReview"><strong>${esc(tr("Target"))}</strong>${path(item.root)}
      <details><summary>${esc(tr("Folders"))} · ${item.missing.length}</summary>
      ${item.missing.map(path).join("")}</details></div>` +
    (src.kind !== "empty" ? datum(tr("Source"), src.url || src.path || src.host) : "") +
    datum("Git", tr(git)) +
    (origin ? datum("origin", origin.url || origin.path) : "") +
    (service ? datum(tr("Service"), service.account + " · " + service.host) +
      datum(tr("Visibility"), tr(service.visibility === "public" ? "Public" : "Private")) : "") +
    (item.skill ? datum(tr("Skill"), item.skill.source) : "") +
    datum("OpenSpec", item.spec ? tr("Spec") : tr("Optional")) +
    (item.required ? warn(tr("Required")) : "") + (item.git !== "none" ? hint(tr("NoPublish")) : "") +
    (item.gitAvailable === false ? warn(message("noGit")) : "") +
    (item.issue ? warn(message(item.issue)) : "");
}

function setup(item) {
  const info = item.specStatus, help = item.help, i = item.instructions;
  const review = button("bpSpecCheck", tr("SpecCheck"), "restore", "subButton");
  const side = info?.ready ? main("bpComplete", "OpenNow") : main("bpOpen", "OpenLater");
  const ready = info?.ready ? hint(tr("SpecExisting")) : "";
  const manual = `<details><summary>${esc(tr("SpecManual"))}</summary>
      ${hint(tr("SpecGlobal"))}${path("npm install -g " + i.package)}
      ${path(i.init)}${path(i.check)}</details>`;
  const missing = info?.reason === "noSpec";
  const actions = missing ? hint(tr("SpecHere")) + path(i.install) +
    button("bpSpecInstall", tr("SpecInstall"), "plus", "subButton")
    : info?.reason === "unbound" ? hint(tr("SpecTarget")) + path(i.init) +
      button("bpSpecInit", tr("SpecInit"), "plus", "subButton") : "";
  const options = [["gigacode", "GigaCode"], ["codex", "Codex CLI"], ["qwen", "Qwen Code CLI"]];
  const skills = [...defaults.skills, ...(item.projectSkills || [])].filter((s) => s.purposes.includes("openspec"));
  const advice = `<details ${help || item.advice ? "open" : ""}><summary>${esc(tr("Help"))}</summary>
    ${item.advice ? `<p>${esc(tr("Advice"))}</p>${path(item.advice)}` : ""}
    ${help ? datum(tr("Agent"), [help.recipient, help.model.id, help.model.effort].filter(Boolean).join(" · ")) +
      path(help.prompt) + warn(tr("HelpNote")) + button("bpHelpSend", tr("SendHelp"), "send", "mainButton")
      : field(tr("Agent"), select("bpAgent", options, defaults.agent)) +
        skillField(skills, item.skill?.id, "bpSetupSkill") + button("bpHelp", tr("Plan"), "go", "subButton")}</details>`;
  render("Spec", indicator(2) + `<div class="bpForm">${path(item.root)}${item.required ? warn(tr("Required")) : ""}
    ${item.issue ? warn(message(item.issue)) : ""}
    ${info ? datum("OpenSpec " + info.version, message(info.reason)) : hint(tr("SpecRead"))}
    ${ready}${review}
    ${item.state === "unknown" ? warn(tr("Unknown")) : actions + (info?.ready ? "" : manual + advice)}
  </div>`, back() + side);
}

function show(item) {
  plan = item;
  if (item.state === "ready") return openCreated(item);
  if (item.state === "closed") return actions.addProject();
  if (item.project) return setup(item);
  let body = overview(item), footer = back();
  if (item.state === "running") {
    body += hint(tr("Busy"));
    footer += main("bpStatus", "Update", "restore");
  } else if (item.state === "unknown") {
    body += warn(tr("Unknown"));
    footer += item.step === "remote" ? main("bpFind", "CheckRemote", "search") : main("bpStatus", "Update", "restore");
  } else if (item.state === "remoteReview") {
    body += warn(tr("MatchRemote"));
    footer += main("bpAcceptRemote", "Attach", "branch");
  } else if (item.received && !item.done.includes("place")) {
    const src = item.received;
    body = indicator(2) + datum(tr("Files"), src.files) + (src.flattened ? hint(tr("Flattened")) : "") +
      (src.read ? hint(tr("UnknownRights")) : "") +
      `<div class="bpReview"><strong>${esc(tr("Staging"))}</strong>${path(item.stage)}
      <strong>${esc(tr("Target"))}</strong>${path(item.root)}</div>` +
      (item.issue ? warn(message(item.issue)) : "") + hint(tr("TrustNote")) +
      (src.pointers ? warn(tr("Pointers") + " · " + src.pointers) + box("bpPointers", tr("AcceptPointers")) : "") +
      box("bpTrust", tr("Trust"));
    footer += main("bpPlace", "Place", "check", "disabled");
    render("TrustTitle", body, footer);
    const allow = () => {
      $("[data-act=bpPlace]").disabled = !$("#bpTrust").checked || $("#bpPointers")?.checked === false;
    };
    $("#bpTrust").onchange = allow;
    if ($("#bpPointers")) $("#bpPointers").onchange = allow;
    return;
  } else {
    // Parent folders created before a read failure can be reused safely.
    if (!item.done.length || (!item.received && item.source.kind !== "empty" &&
        item.done.every((s) => ["folder", "linkAccepted"].includes(s)))) {
      footer += button("bpEdit", tr("Change"));
    }
    if (item.gitAvailable === false) {
      body += hint(tr("Keep"));
    } else if (item.origin && !item.authority) {
      body += hint(tr("InspectHelp"));
      footer += main("bpInspect", "Inspect", "search");
    } else if (item.git === "origin" && item.authority.history && !item.done.length) {
      body += warn(tr("NonEmpty")) + hint(tr("UnknownRights"));
      footer += button("bpClone", tr("Clone"), "branch") + main("bpAttach", "Attach");
    } else {
      if (item.authority) body += hint(tr(item.service ? "UnknownCreate" : "UnknownRights"));
      const key = item.service ? "ConfirmRemote" : item.source.kind !== "empty" ? "Receive" : "Approve";
      footer += main("bpRun", item.done.length ? "Resume" : key);
    }
    body += `<div class="bpClose">${button("bpDiscard", tr("Discard"), "close", "subButton")}${hint(tr("Keep"))}</div>`;
  }
  render("Overview", body, footer);
}
async function openCreated(item) {
  if (!active()) return;
  await hooks.openCreated(item, chat);
  inputData = plan = chat = null;
}
async function act(action, extra = {}) {
  const submitted = plan;
  if (!submitted || !active()) return;
  const epoch = ++revision;
  render("Overview", hint(tr("Busy")) + path(submitted.root), back());
  try {
    const result = await execute("action", {
      ...extra, id: submitted.id, revision: submitted.revision, action, confirmed: true,
    });
    if (epoch === revision && active()) return await show(result);
  } catch (e) {
    if (epoch !== revision || !active()) return;
    render("Overview", warn(e.message), back() + main("bpStatus", "Update", "restore"));
  }
}
actions.bpEdit = async () => {
  const source = plan.source.url || plan.source.path || "";
  const saved = inputData || { name: plan.name,
    parent: plan.root.replace(/[\\/][^\\/]+$/, (s, at) => at <= 2 ? s[0] : ""),
    source, localGit: plan.source.kind === "git" && !!plan.source.path,
    git: plan.git, spec: plan.spec, client: plan.client, skill: plan.skill?.id,
    origin: plan.origin?.url || plan.origin?.path, service: plan.service?.service,
    space: plan.service?.space, slug: plan.service?.slug, visibility: plan.service?.visibility };
  await execute("action", { id: plan.id, revision: plan.revision, action: "close", confirmed: true });
  request = uid();
  edit(saved);
  if (plan.source.web && !saved.source) {
    $("#bpSource").closest("details").open = true;
    $("#bpSource").focus();
    feedback(message("expiredLink"));
  }
};
actions.bpClone = async () => {
  const source = plan.origin.url || plan.origin.path;
  const values = { name: plan.name, parent: plan.missing.at(-1).replace(/[\\/][^\\/]+$/, ""),
    source, localGit: !!plan.origin.path, spec: plan.spec, client: plan.client };
  await execute("action", { id: plan.id, revision: plan.revision, action: "close", confirmed: true });
  return beginProject("", values);
};
actions.bpResume = async (el) => {
  const epoch = ++revision;
  inputData = plan = chat = null;
  render("Title", hint(l("loading")), back());
  defaults = await execute("defaults");
  const row = await execute("status", { id: el.dataset.id });
  if (active() && epoch === revision) await show(row);
};
actions.bpStatus = async () => show(await execute("status", { id: plan.id }));
actions.bpInspect = () => act("inspect");
actions.bpDiscard = () => act("close");
actions.bpFind = () => act("find-remote");
actions.bpAcceptRemote = () => act("accept-remote");
actions.bpRun = () => act("run");
actions.bpAttach = () => act("run", { linkOnly: true });
actions.bpPlace = () => act("run", { trust: $("#bpTrust").checked, acceptPointers: !!$("#bpPointers")?.checked });
actions.bpSpecCheck = () => act("spec-check");
actions.bpSpecInit = () => act("spec-init");
actions.bpSpecInstall = () => act("spec-install");
actions.bpHelp = () => act("ask-plan", { connection: $("#bpAgent").value, skill: $("#bpSetupSkill")?.value });
actions.bpHelpSend = () => act("ask");
actions.bpComplete = () => act("complete");
actions.bpOpen = () => openCreated(plan);
