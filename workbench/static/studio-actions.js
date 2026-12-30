// Public operation names and local preferences. The service validates every assignment.
import { date, l, number } from "./locale.js";
import { $, $$, area, box, button, datum, esc, field, hint, input, select, warn } from "./widgets.js";

const VISION = "image.describe@1", IMAGE = "image.create@1", ASR = "audio.transcribe@1",
  TTS = "speech.synthesize@1", EFFECT = "audio.effect@1", OCR = "document.extract@1",
  WATCH = "video.describe@1", MOVIE = "video.create@1", FRAME = "video.animate@1";
const names = { [VISION]:"spVision", [IMAGE]:"spImage", [ASR]:"spAsr", [TTS]:"spTts", [EFFECT]:"spEffect",
  [OCR]:"spOcr", [WATCH]:"spWatch", [MOVIE]:"spMovie", [FRAME]:"spFrame" };
const legacy = { [VISION]:"vision", [IMAGE]:"generate" };
const video = [WATCH,MOVIE,FRAME];
const extra = Object.keys(names).filter((k) => !(k in legacy));
export const actionName = (id) => l(names[id] || "spDefault");
const actionKeys = (protocol) => extra.filter((a) =>
  protocol === "effects" ? a === EFFECT : protocol === "chat" ? a !== EFFECT :
  protocol === "responses" && ![EFFECT,OCR,WATCH].includes(a));

export function actionTerms(action, profile) {
  const critical = [FRAME, MOVIE].includes(action);
  const routes = {
    [VISION]: profile?.protocol === "responses" ? "/responses" : "/chat/completions",
    [IMAGE]: "/images/generations", [TTS]: "/audio/speech", [ASR]: "/audio/transcriptions",
    [EFFECT]: "/sound-generation", [OCR]: "/chat/completions", [WATCH]: "/chat/completions",
    [MOVIE]: "/videos", [FRAME]: "/files · /videos",
  };
  if (!action || !profile) return "";
  return hint(routes[action]) + (critical ? hint(l("spRemoteTerms")) : "") +
    (action === FRAME ? hint(l("spFileTerms")) : "") +
    (critical && profile.videoCancel ? hint(l("spCancelPossible")) : "") + (!profile.billing ? hint(l("spPrice")) : "");
}
export function details(o) {
  return (o.language ? datum(l("spLanguage"),o.language) : "") +
    (o.voice ? datum(l("spVoice"),o.voice) : "") +
    (o.seconds ? datum(l("spSeconds"),number(o.seconds)) : "") +
    (o.timestamps != null ? datum(l("spMarks"),l(o.timestamps ? "yes":"no")) : "") +
    (o.sound ? datum(l("spSound"),l(({required:"spRequired",silent:"spSilent",optional:"spOptional"})[o.sound])) : "") +
    (o.fields ? datum(l("spFields"),Object.entries(o.fields).map(([k,v])=>k+" "+v).join(", ")) : "");
}
export function balance(row) {
  if (!row) return "";
  return hint([row.group, l("spLeft")+" "+number(row.left)+" / "+number(row.daily),
    l("spHeld")+" "+number(row.held), l("spUsed")+" "+number(row.spent)].join(" · ")) +
    (row.maxUsd ? warn(l("spUnknownPrice")) : hint(l("spPrice")));
}
export function allowance(row) {
  const b = row.billing;
  return "<details><summary>"+esc(l("spPool"))+"</summary>"+hint(l("spMoneyHint"))+
    '<div class="grid">'+field(l("spGroup"),input("spGroup",b?.group,"studio",'maxlength="48"'))+
    field(l("spDaily"),input("spDaily",b?.daily,"",'type="number" min="1" max="1000000"'))+"</div>"+
    field(l("spMax"),input("spMax",b?.maxUsd,"",'inputmode="decimal"'))+"</details>";
}
export function capabilityChecks(profile, protocol) {
  const list = actionKeys(protocol);
  if (!list.length) return "";
  return "<details><summary>"+esc(l("spSet"))+"</summary>"+hint(l("spActionHint"))+
    list.map((k,i)=>box("spOp"+i,actionName(k),profile.actions?.includes(k),'data-sp="'+k+'"')).join("")+
    (list.includes(MOVIE) ? box("spCancel",l("spCancelOption"),profile.videoCancel) : "")+"</details>";
}
export function extraSettings() {
  const group = $("#spGroup").value.trim(), daily = $("#spDaily").value, maxUsd = $("#spMax").value.trim().replace(",",".");
  return { actions: $$("input[data-sp]:checked").map((el)=>el.dataset.sp),
    videoCancel: !!$("#spCancel")?.checked,
    billing: group || daily || maxUsd ? {group, daily:Number(daily), maxUsd} : null };
}
export function samples(row,index,enabled) {
  const items = (row.actions || []).map((action) => {
    const proof = row.verified?.[action];
    return '<div class="spSample"><span><strong>'+esc(actionName(action))+"</strong>"+
      hint(proof ? l("spChecked")+" "+date(proof.expires,true) : l("spNoTest"))+"</span>"+
      (enabled && row.ready && row.standalone ? button("spTrial",l("spTrial"),"play","subButton",
         'data-row="'+index+'" data-operation="'+action+'"') : "")+"</div>";
  });
  return items.join("")+(items.length && !row.standalone ? hint(l("spTrialNeed")) : "");
}
export function reason(profile, action) {
  if (!action) return profile.protocol === "effects" ? l("spEffectsOnly") : "";
  if (!profile.ready) return l("apiKeyMissing");
  if (legacy[action]) return profile.features?.includes(legacy[action]) ? "" : l("spNotDeclared");
  if (!profile.actions?.includes(action)) return l("spNotDeclared");
  return profile.verified?.[action]?.expires > Date.now()/1000 ? "" : l("spNoTest");
}
export function choices(row, catalog) {
  if (!["api","manual"].includes(row.mode)) return "";
  const a = row.operation || "", opt = row.options || {};
  let html = field(l("spAction"),select("stOperation",[["",l("spDefault")],
    ...Object.keys(catalog.actions).filter((k)=>names[k]).map((k)=>[k,actionName(k)])],a));
  if (!a) return html;
  const [kind,output] = catalog.actions[a];
  html += '<div class="spFlow">'+esc(l("stType_"+(kind || "text")))+" → "+esc(l("stType_"+output))+"</div>";
  if (a === WATCH || a === FRAME || a === ASR || a === TTS)
    html += hint(l(a===ASR ? "spAudioHint" : a===TTS ? "spVoiceHint" : a===FRAME ? "spFrameHint" : "spVideoHint"));
  if ([ASR,OCR].includes(a)) html += field(l("spLanguage"),input("spLanguage",opt.language||"ru","ru / en",'maxlength="2"'));
  if (a === ASR) html += box("spTimestamps",l("spMarks"),opt.timestamps);
  if (a === TTS) html += field(l("spVoice"),input("spVoice",opt.voice||"alloy","alloy",'maxlength="48"'));
  if (a === EFFECT || a === MOVIE || a === FRAME) html += field(l("spSeconds"),select("spSeconds",
    (a===EFFECT ? Array.from({length:22},(_,i)=>i+1) : [4,8,12]).map((n)=>[n,number(n)]),opt.seconds || (a===EFFECT ? 2:4)));
  if (video.includes(a)) html += field(l("spSound"),select("spSound",[
    ["optional",l("spOptional")],["required",l("spRequired")],["silent",l("spSilent")]],opt.sound));
  if (a === OCR) html += field(l("spFields"),area("spFields",Object.entries(opt.fields||{}).map(
    ([key,type])=>key+" "+type).join("\n"),"title text\namount number",3))+hint(l("spFieldHint"));
  return html;
}
export function bindAction(row, change, set) {
  if (!$("#stOperation")) return;
  $("#stOperation").onchange = e => set(e.target.value);
  for (const [id,key] of [["spLanguage","language"],["spTimestamps","timestamps"],["spVoice","voice"],
    ["spSeconds","seconds"],["spSound","sound"],["spFields","fields"]]) {
    const input = $("#"+id);
    if (!input) continue;
    input.oninput = () => {
      let v = input.value.trim();
      if (key === "seconds") v = Number(v);
      if (key === "timestamps") v = input.checked;
      if (key === "language") v = v.toLowerCase();
      if (key === "fields") {
        const lines = v.split(/\n/).map(x=>x.trim()).filter(Boolean).map(s=>s.split(/\s+/));
        v = Object.fromEntries(lines.map(([k,t])=>[k,t || ""]));
        if (lines.length !== Object.keys(v).length || lines.some(x=>x.length!==2)) v[""] = "";
      }
      row.options[key] = v;
      change();
    };
  }
}
