// File exchange. Only render the server's closed data model, never interpret instructions as markup.
import { l, language, number } from "./locale.js";
import {
  $, $$, actions, api, area, box, button, datum, esc, feedback, field, hint, icon, input, select, warn,
} from "./widgets.js";
import { download, typeName } from "./studio-materials.js";
import { actionName } from "./studio-actions.js";

const tr = (k) => l("sh" + k);
const cap = (s) => s[0].toUpperCase()+s.slice(1);
const title = (s) => "<h3>"+esc(s)+"</h3>";
const label = (s) => '<span class="stLabel">'+esc(s)+"</span>";
const plain = (s) => '<p dir="auto" class="shLiteral">'+esc(s)+"</p>";
const heading = (name, value) => '<div class="shHeading">'+icon("branch")+'<div>'+label(name)+title(value)+"</div></div>";
const msg = (s) => '<div class="stNote">'+icon("info")+"<span>"+esc(s)+"</span></div>";
const second = (name, text, glyph="", attrs="") => button("sh"+name, text, glyph, "subButton", attrs);
const primary = (name, key, glyph="check", attrs="") => button("sh"+name, tr(key), glyph, "mainButton", attrs);
const back = () => second("Back", l("stBack"), "back");
const request = (name, data) => api("studio-share-"+name, data);
const ref = ({id,revision}) => ({id,revision});
const cardKeys = {title:100, language:24, description:2000, author:120, terms:2000, changes:2000};
const labels = { name:"shTitle", instruction:"stInstruction", accept:"stAccept", operation:"shOp", type:"shTy",
  needs:"shLinks", skill:"shSkills", next:"shTransition", manual:"stmanual", enabled:"shOn", added:"shAdded", removed:"shRemoved" };
const actionsByName = {
  "text.compose@1":"stapi", "manual.review@1":"stmanual", "project.author@1":"stauthor",
  "agent.assist@1":"stagent", "tool.join@1":"stjoin", "tool.outline@1":"stoutline", "tool.bundle@1":"stbundle",
};
const action = (id) => !id ? tr("Input") : actionsByName[id] ? l(actionsByName[id]) : actionName(id);
const rowTitle = (r) => '<span class="shIndex">'+esc(r.id)+'</span><b>'+esc(action(r.operation))+
  '</b><span class="sp"></span><span class="shType">'+esc(typeName(r.type))+"</span>";
const summary = (r) => '<div class="shLine">'+rowTitle(r)+'</div>'+
  (r.needs?.length ? hint(l("stDepends")+" · "+r.needs.join(", ")) : "");
const buttons = (k) => '[data-act="sh'+k+'"]';
let flow;

function forget(s) {
  const prior = s.intent;
  s.intent = "";
  return prior ? request("cancel",{intent:prior}).catch(()=>{}) : Promise.resolve();
}
export function closeExchange() {
  const s = flow;
  flow = null;
  if (s) void forget(s);
}
function show(s, view, text, content, footer) {
  if (s !== flow) return;
  s.display("share"+view, text, '<section class="shWrap">'+content+"</section>",footer);
  $("#dialogText").scrollTop = 0;
  const contentRoot = $("#dialogText .shWrap");
  contentRoot.tabIndex = -1;
  contentRoot.focus({preventScroll:true});
}
function isCurrent(s, el) { return s === flow && !s.leaving && s.live(el); }
async function finish(s, next=s?.back) {
  if (!s || s !== flow || s.leaving) return;
  s.leaving = true;
  try {
    // Cancel and save use one service mutex. After this barrier a late save can no
    // longer create a copy. A successful save will appear in the fresh library.
    if (s.submitted && s.intent) {
      await request("cancel",{intent:s.intent});
      s.intent = "";
    }
    if (s === flow) {
      closeExchange();
      await next();
    }
  } catch (e) {
    s.leaving=false;
    if (!flow && s.live() && $(".shWrap")) flow=s;
    if (s === flow) throw Error(tr("Unclear"));
    throw e;
  }
}
actions.shBack = () => finish(flow);
export function pendingClose(e, close) {
  const s = flow;
  if (!s || !s.leaving && !(s.submitted && s.intent)) return false;
  e.preventDefault();
  e.stopImmediatePropagation();
  if (!s.leaving) void finish(s,close).catch(feedback);
  return true;
}

function help() {
  return '<details class="shHelp"><summary>'+esc(tr("Help"))+"</summary>"+
    ["HelpDoc","HelpRows","HelpStep","HelpCard"].map((k)=>hint(tr(k))).join("")+"</details>";
}
export function entry() {
  return '<div class="shEntry">'+icon("file")+'<div><b>'+esc(tr("Exchange"))+"</b>"+hint(tr("ShelfHint"))+
    "</div>"+second("Choose",tr("Open"),"folder")+
    '<input type="file" id="shUpload" accept=".json,application/json" hidden></div>'+help();
}
export function shareButton(row) {
  return second("Prepare",tr("Send"),"send",'data-id="'+esc(row.id)+'"');
}
export function connect(ctx) {
  closeExchange();
  const pick = $("#shUpload"), block = $(".shEntry");
  actions.shChoose = () => pick.click();
  const read = async (files) => {
    if (!ctx.live(block) || flow?.loading) return;
    if (files.length !== 1 || files[0].size > 262144 || !/\.stolz\.json$/i.test(files[0].name)) {
      feedback(tr("ChooseFile")); return;
    }
    const s = flow = {...ctx,loading:true};
    block.setAttribute("aria-busy","true");
    try {
      let text;
      try {
        const bytes = await files[0].arrayBuffer();
        text = new TextDecoder("utf-8",{fatal:true,ignoreBOM:true}).decode(bytes);
      } catch { throw Error(tr("ReadFail")); }
      checkSize(text);
      if (!isCurrent(s,block)) return;
      const preview = await request("open",{text,language:language()});
      s.intent = preview.intent;
      if (isCurrent(s,block)) reviewFile(s,preview);
      else await forget(s);
    } catch (e) {
      if (isCurrent(s,block)) feedback(e);
    } finally { s.loading = false; block.removeAttribute("aria-busy"); }
  };
  pick.onchange = () => { const files = [...pick.files]; pick.value = ""; if (files.length) void read(files); };
  block.ondragover = (e) => { e.preventDefault(); block.classList.add("shOver"); };
  block.ondragleave = () => block.classList.remove("shOver");
  block.ondrop = (e) => { e.preventDefault(); block.classList.remove("shOver"); void read([...e.dataTransfer.files]); };
  actions.shPrepare = async (el) => {
    const source = ctx.plans.find((p)=>p.id===el.dataset.id);
    const info = await request("fields",{ref:ref(source)});
    if (!ctx.live(el)) return;
    closeExchange();
    const s = flow = {...ctx, source, info, selection:{revision:1,fields:{}}, draft:{}, changes:{}};
    compose(s);
  };
}

// Preserve the original text. JSON.parse here would discard duplicate keys before the service sees them.
function checkSize(raw) {
  let quote = false, escaped = false, depth = 0, items = 0;
  for (const c of raw) {
    if (quote) {
      if (!escaped && c === '"') quote = false;
      escaped = !escaped && c === "\\";
    } else if (c === '"') quote = true;
    else if (c === "[" || c === "{") { items++; depth++; }
    else if (c === "]" || c === "}") depth--;
    else if (c === ",") items++;
    if (depth < 0 || depth > 12 || items > 8192) throw Error(l("error_shareJSON"));
  }
  if (quote || depth) throw Error(l("error_shareJSON"));
}
function dropText(id, key) {
  return second("Omit",tr("Omit"),"close",'data-ref="'+id+'" data-key="'+key+'"');
}
function card(info, canOmit=false) {
  if (!info || !Object.keys(info).length) return "";
  return '<div class="shCard">'+hint(tr("Untrusted"))+Object.keys(cardKeys).filter((k)=>info[k]).map((k)=>
    '<div class="shValue">'+label(tr(cap(k)))+plain(info[k])+
    (canOmit && ["changes","title","description"].includes(k) ? dropText("card",k) : "")+"</div>").join("")+"</div>";
}
function authorField(r,k,s) {
  const id = "sh_"+r.id+"_"+k, enabled = Object.hasOwn(s.selection.fields[r.id]||{},k);
  const text = s.draft[id] ?? r[k] ?? "";
  const editor = k==="name" ? input(id,text,"",'maxlength="100"') : area(id,text,"",k==="instruction"?4:2);
  return '<div class="shChoice">'+box(id+"_on",l(labels[k]),enabled,'data-pick="'+id+'"')+
    '<div class="shControls"'+(!enabled?" hidden":"")+'>'+field(l(labels[k]),editor)+
    (k==="name" ? "" : second("Replace",tr("Replace"),"compose",'data-part="'+id+'"'))+"</div></div>";
}
function count(s,r) {
  const total = s.selection.fields[r.id]?.params || 0;
  return total ? '<div class="shNew row wrap">'+label(tr("InputsAdded")+" · "+number(total))+
    second("UndoParam",tr("UndoParam"),"back",'data-ref="'+r.id+'"')+"</div>" : "";
}
function choice(s,r) {
  if (s.info.structure) return '<div class="shRow">'+summary(r)+"</div>";
  const parts = r.operation ? ["name","instruction","accept"] : ["name"];
  return '<details class="shRow" id="shRow_'+r.id+'"><summary>'+rowTitle(r)+
    '<span class="shSelected" aria-live="polite"></span></summary>'+
    (r.needs?.length ? hint(l("stDepends")+" · "+r.needs.join(", ")) : "")+
    (r.skill ? hint(tr("Skill")) : "")+parts.map((k)=>authorField(r,k,s)).join("")+
    (r.operation ? box("shNext_"+r.id,tr("Next"),s.selection.fields[r.id]?.next==="auto")+
      '<div id="shParams_'+r.id+'">'+count(s,r)+"</div>" : "")+"</details>";
}
function compose(s) {
  const { rows,structure,origin }=s.info, spec=s.selection;
  const details = Object.keys(cardKeys).map((k)=>{
    const value = spec.card?.[k]||"";
    return field(tr(cap(k)),cardKeys[k]<200 ? input("shCard_"+k,value,"",'maxlength="'+cardKeys[k]+'"') :
      area("shCard_"+k,value,"",2));
  }).join("");
  show(s,"Fields",tr("Export"),heading(tr("From"),s.source.name)+msg(tr("Structure"))+
    '<div class="shGrid"><div>'+field(tr("Revision"),input("shRevision",spec.revision,"",
      'type="number" min="1" max="999999999" step="1" required'))+
    (structure ? warn(tr("Restricted")) : '<details class="shDetails" id="shCard"'+(spec.card?" open":"")+
      '><summary>'+esc(tr("Card"))+"</summary>"+hint(tr("CardHint"))+details+"</details>")+
    (Object.keys(origin).length ? title(tr("Origin"))+card(origin) : "")+help()+
    "</div><div>"+title(tr("Selectors"))+(structure?"":hint(tr("Optional"))+hint(tr("ReplaceHint")))+
    rows.map((r)=>choice(s,r)).join("")+"</div></div>",back()+primary("Inspect","Full","go"));
  if (structure) return;
  const refresh = (id) => {
    const n = Object.keys(spec.fields[id]||{}).length;
    $("#shRow_"+id+" .shSelected").textContent = n ? "+"+number(n) : "";
  };
  for (const r of rows) {
    refresh(r.id);
    const chosen = $("#shRow_"+r.id);
    chosen.oninput = () => {
      const current = spec.fields[r.id] ||= {};
      for (const control of chosen.querySelectorAll("[data-pick]")) {
        const id = control.dataset.pick, key = id.split("_")[2], edit=$("#"+id);
        s.draft[id] = edit.value;
        edit.closest(".shControls").hidden = !control.checked;
        if (control.checked) current[key]=edit.value.trim();
        else delete current[key];
      }
      if ($("#shNext_"+r.id)?.checked) current.next="auto";
      else delete current.next;
      if (!Object.keys(current).length) delete spec.fields[r.id];
      refresh(r.id);
    };
  }
}
function collect(s) {
  const spec = structuredClone(s.selection);
  if (!$("#shRevision").reportValidity()) return;
  spec.revision = Number($("#shRevision").value);
  if (!s.info.structure) {
    const entries = Object.keys(cardKeys).map((k)=>[k,$("#shCard_"+k).value.trim()]).filter(([,v])=>v);
    if (entries.length) spec.card = Object.fromEntries(entries);
    else delete spec.card;
  }
  return spec;
}
actions.shReplace = (el) => {
  const s=flow, control=$("#"+el.dataset.part), id=el.dataset.part.split("_")[1];
  if (control.selectionStart===control.selectionEnd) { feedback(tr("SelectFirst")); control.focus(); return; }
  const total = s.info.rows.filter((r)=>!r.operation).length+
    Object.values(s.selection.fields).reduce((n,r)=>n+(r.params||0),0);
  if (total>=16) throw Error(l("error_shareSchema"));
  const current = s.selection.fields[id];
  (s.changes[id] ||= []).push({id:control.id,previous:control.value});
  current.params = (current.params || 0)+1;
  control.setRangeText("",control.selectionStart,control.selectionEnd,"start");
  s.changes[id].at(-1).after=control.value;
  if (!control.value.trim()) $("#"+control.id+"_on").checked=false;
  control.dispatchEvent(new Event("input",{bubbles:true}));
  $("#shParams_"+id).innerHTML = count(s,{id});
  feedback("");
};
actions.shUndoParam = (el) => {
  const s = flow, id=el.dataset.ref, history=s.changes[id], current=s.selection.fields[id];
  if (!current?.params) return;
  const prior = history.pop();
  if (!--current.params) delete current.params;
  const text = $("#"+prior.id);
  if (prior.after === text.value) {
    text.value=prior.previous;
    $("#"+prior.id+"_on").checked=true;
  }
  text.dispatchEvent(new Event("input",{bubbles:true}));
  $("#shParams_"+id).innerHTML=count(s,{id});
};
actions.shInspect = async (el) => {
  const s=flow, selection=collect(s);
  if (!selection) return;
  const view=await request("preview",{ref:ref(s.source),selection});
  if (!isCurrent(s,el) || JSON.stringify(selection)!==JSON.stringify(collect(s))) {
    await request("cancel",{intent:view.intent}); return;
  }
  s.selection=selection;
  s.intent=view.intent;
  show(s,"File",tr("Contents"),heading(tr("Revision")+" · "+number(selection.revision),"pipeline.stolz.json")+
    msg(tr("Verify"))+(Object.keys(s.info.origin).length ? title(tr("Origin"))+card(s.info.origin) : "")+
    '<pre id="shDocument" class="shDocument" tabindex="0">'+esc(view.text)+"</pre>"+
    hint(tr("NoUpload"))+box("shVerified",tr("Verified")),second("Modify",l("stBack"),"back")+
    primary("Download","Download","file","disabled"));
  $("#shVerified").onchange = (e)=>{ $(buttons("Download")).disabled=!e.target.checked; };
};
actions.shModify = () => { const s=flow; void forget(s); compose(s); };
actions.shDownload = async (el) => {
  const s=flow;
  if (!$("#shVerified").checked) return;
  const file=await request("file",{ref:ref(s.source),selection:s.selection,confirmed:true,intent:s.intent});
  if (!isCurrent(s,el)) return;
  s.intent="";
  download(new Blob([file.text],{type:"application/json"}),file.filename);
  await finish(s);
};

function incoming(r, hints, file=false) {
  const see = file && hints?.[r.id];
  const info = {missing:"Missing", local:"Local", author:"Owner", agent:"Agent"};
  return '<section class="shRow">'+summary(r)+
    (r.operation ? '<code>'+esc(r.operation)+'</code>' : "")+
    ["name","instruction","accept"].filter((k)=>r[k]).map((k)=>
      '<div class="shValue">'+label(l(labels[k]))+plain(r[k])+(file?dropText(r.id,k):"")+"</div>").join("")+
    (r.enabled===false ? warn(tr("Disabled")) : "")+
    (r.manual ? hint(tr("Manual")) : "")+
    (r.skill ? warn(tr("Skill")) : "")+
    (see && !r.instruction ? hint(tr("Blank")) : "")+
    (see ? (see==="missing"||see==="author" ? warn : hint)(tr(info[see])) : "")+
    (r.operation && !actionsByName[r.operation] ? hint(tr(r.operation==="document.extract@1"?"Ocr":"NoParams")) : "")+
    (r.next ? (file && r.next==="auto" ? warn(tr("Auto")) : hint(l(r.next==="auto"?"stAuto":"stAsk"))) : "")+
    "</section>";
}
function compare(s, local) {
  const {document:doc}=s.view, incomingRows=[...doc.inputs,...doc.steps];
  const left=new Map(local.rows.map((r)=>[r.id,r]));
  const right=new Map(incomingRows.map((r)=>[r.id,r]));
  const row = (r)=>r ? incoming(r) : hint(tr("MissingRow"));
  return msg(tr("CompareHint"))+
    (Object.keys(local.differences).length ? "" : hint(tr("Same")))+
    '<div class="shPair"><div>'+heading(tr("LocalCopy"),local.name)+card(local.card)+
      (local.revision ? datum(tr("Revision"),number(local.revision)) : "")+
    "</div><div>"+heading(tr("Incoming"),doc.card?.title || tr("Empty"))+card(doc.card)+
      datum(tr("Revision"),number(doc.revision))+"</div></div>"+
    [...new Set([...left.keys(),...right.keys()])].map((id)=>{
      const reasons = local.differences[id];
      return '<div class="shDiff" data-side="'+id+'">'+(reasons ?
        '<div class="shDelta">'+esc(id+" · "+tr("Changed")+" · "+reasons.map((k)=>l(labels[k])).join(", "))+"</div>" : "")+
        '<div class="shPair"><div data-label="'+esc(tr("LocalCopy"))+'">'+row(left.get(id))+
        '</div><div data-label="'+esc(tr("Incoming"))+'">'+row(right.get(id))+"</div></div></div>";
    }).join("");
}
function reviewFile(s, view) {
  s.view=view;
  s.intent=view.intent;
  const {document:doc,hints}=view;
  const options = [["",tr("Skip")],...s.plans.map((p)=>[p.id,p.name+" · v"+number(p.revision)+" · "+p.id.slice(0,6)])];
  show(s,"Import",tr("Preview"),heading(tr("Revision")+" · "+number(doc.revision),doc.card?.title||tr("Empty"))+
    msg(tr("Inert"))+
    (s.plans.length ? field(tr("Compare"),select("shCompare",options,"")) : "")+
    '<div id="shDifference"></div><div id="shPlan" class="shGrid"><div>'+card(doc.card,true)+
    (doc.inputs.length ? title(tr("Inputs"))+doc.inputs.map((r)=>incoming(r,hints,true)).join("") : "")+
    hint(tr("Price"))+help()+"</div><div>"+title(tr("Steps")+" · "+number(doc.steps.length))+
    doc.steps.map((r)=>incoming(r,hints,true)).join("")+"</div></div>",back()+primary("Import","Save","plus"));
  if ($("#shCompare")) $("#shCompare").onchange=async(e)=>{
    const el=e.target, current=el.value;
    $("#shDifference").replaceChildren();
    $("#shPlan").hidden=false;
    const save=$(buttons("Import"));
    save.disabled=!!current;
    if (!current) return;
    try {
      const result=await request("compare",{intent:s.intent,ref:ref(s.plans.find((p)=>p.id===current))});
      if (!isCurrent(s,el) || el.value!==current) return;
      $("#shDifference").innerHTML=compare(s,result);
      $("#shPlan").hidden=true;
      save.disabled=false;
    } catch (err) { if (isCurrent(s,el) && el.value===current) feedback(err); }
  };
}
actions.shOmit = async (el)=>{
  const s=flow, {ref:id,key}=el.dataset;
  if (s.saving || s.submitted || s.leaving) return;
  s.saving=true;
  const scroll=$("#dialogText").scrollTop;
  try {
    const next=await request("trim",{intent:s.intent,omit:{[id]:[key]}});
    if (isCurrent(s,el)) { reviewFile(s,next); $("#dialogText").scrollTop=scroll; }
    else await request("cancel",{intent:next.intent});
  } finally { s.saving=false; }
};
actions.shImport = async (el)=>{
  const s=flow;
  if (s.saving || s.leaving) return;
  s.saving=true;
  s.submitted=true;
  try {
    const saved=await request("save",{intent:s.intent,confirmed:true});
    s.intent="";
    s.register(saved);
    if (!isCurrent(s,el)) return;
    s.saved=saved;
    show(s,"Saved",tr("Saved"),heading(tr("LocalRev")+" · "+number(saved.revision),saved.value.name)+
      msg(tr("Detached"))+card(saved.shared.card),back()+primary("Edit","Edit","sliders"));
  } catch (err) {
    if (!isCurrent(s,el)) return;
    if (!err.lost) s.submitted=false;
    else {
      $$('[data-act="shOmit"]').forEach((b)=>{ b.disabled=true; });
      throw Error(tr("Unclear"));
    }
    throw err;
  } finally { s.saving=false; }
};
actions.shEdit = (el)=>flow.open(el,flow.saved);

export function originNote(shared,r) {
  if (!shared) return "";
  const decl = shared.fields[r?.id];
  const from = decl ? [decl.source,decl.operation,...decl.text.map((k)=>l(labels[k]))].filter(Boolean).join(" · ") : "";
  return '<div class="shFrom">'+label(tr("FileRow")+" · "+tr("Revision")+" "+number(shared.revision))+
    (from ? hint(from) : "")+(decl?.edited?.length ? hint(tr("Edited")+" · "+decl.edited.map((k)=>l(labels[k])).join(", ")) : "")+
    (decl?.skill ? hint(tr("Skill")) : "")+(decl?.next==="auto" && r.next!=="auto" ? hint(tr("Auto")) : "")+
    (Object.keys(shared.card).length ? "<details><summary>"+esc(tr("Origin"))+"</summary>"+card(shared.card)+"</details>" : "")+
    "</div>";
}
export function checkRow(proof,row,index) {
  const decision = proof?.review?.find((r)=>r.step===row.id);
  if (!decision) return "";
  return '<fieldset class="shCheck"><legend>'+esc(tr("Check"))+"</legend>"+
    (row.skills.length ? hint(row.skills.join(", ")) : "")+
    decision.flags.map((flag)=>box("shFlag"+index+"_"+flag,tr("Check"+cap(flag)),false,
      'data-sh-check="'+flag+'" data-row="'+esc(row.id)+'"')).join("")+"</fieldset>";
}
export function bindReview(proof) {
  if (!proof.review) return;
  const confirm=$('[data-act="stStart"]');
  const boxes=$$("[data-sh-check]");
  const update=()=>{ confirm.disabled=boxes.some((b)=>!b.checked); };
  boxes.forEach((b)=>{ b.onchange=update; });
  update();
}
export function decisions(proof) {
  if (!proof.review) return {};
  const picked=$$("[data-sh-check]").filter((b)=>b.checked);
  return {reviewed:proof.review.map(({step})=>({step,flags:picked.filter((b)=>b.dataset.row===step).map((b)=>b.dataset.shCheck)}))};
}
