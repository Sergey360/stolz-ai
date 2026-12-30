// Browser previews always originate from complete, validated local snapshots.
import { l, number } from "./locale.js";
import { $, api, area, esc, feedback, field, hint, icon, select } from "./widgets.js";

const tr = (k) => l("st" + k);
const types = ["text", "image", "file", "json", "patch", "evidence", "audio", "video"];
const CHUNK = 384 * 1024;
const uploaded = new Map();
const typesOf = (mode) => types.filter((kind) =>
  !(mode === "author" && binary(kind)) && !(mode === "agent" && ["image","audio","video"].includes(kind)) &&
  !(mode === "api" && ["audio","video"].includes(kind)));
export const binary = (kind) => ["image","file","audio","video"].includes(kind);
export const typeName = (kind) => tr("Type_"+kind);
export function formatField(id, row, attr = "") {
  const available = typesOf(row.mode);
  // Retain a previously selected, incompatible format until an explicit correction.
  if (!available.includes(row.type)) available.push(row.type);
  return field(tr(row.mode ? "OutputFormat" : "InputFormat"),
    select(id, available.map((kind) => [kind,typeName(kind)]), row.type, attr));
}
export function measures(meta) {
  const size = meta.size;
  const amount = size < 1024 ? number(size)+" "+tr("Bytes") : size < 1048576 ?
    number(Math.ceil(size/1024))+" "+tr("KiB") : number(Math.round(size/104857.6)/10)+" "+tr("MiB");
  return [meta.width && meta.width+" × "+meta.height,meta.durationMs && number(meta.durationMs/1000)+" "+l("spSecondsUnit"),
    meta.codec,meta.type==="video" && l(meta.sound ? "spHasAudio" : "spNoAudio"),meta.metadata && l("spTags"),amount].filter(Boolean).join(" · ");
}
export function fileLabel(meta) {
  return `<span class="stFileLabel">${icon(meta.type === "image" ? "focus" : "file")}
    <span><b>${esc(meta.name)}</b><small>${esc(measures(meta))}</small></span></span>`;
}
function description(kind) {
  if (kind === "evidence") return '{"status":"passed","details":"…"}';
  if (kind === "json") return '{"name":"…"}';
  if (kind === "patch") return "--- a/file\n+++ b/file\n@@ -1 +1 @@\n-old\n+new";
  return tr("TextHint");
}
function encode(bytes) {
  let s = "";
  for (let i=0; i<bytes.length; i+=8192) s+=String.fromCharCode(...bytes.subarray(i,i+8192));
  return btoa(s);
}
function release(token, consumed = false) {
  const value = uploaded.get(token);
  if (value?.url) URL.revokeObjectURL(value.url);
  uploaded.delete(token);
  if (token && !consumed) api("studio-release",{upload:token}).catch(()=>{});
}
export function keepUploads(...drafts) {
  const tokens = new Set(drafts.flatMap((values) => Object.values(values || {}).map((v) => v?.upload)));
  for (const token of uploaded.keys()) if (!tokens.has(token)) release(token);
}
export function clearUploads(consumed = []) {
  for (const token of uploaded.keys()) release(token,consumed.includes(token));
}
export function stagedLabel(value) {
  const meta = uploaded.get(value?.upload);
  if (!meta) return "";
  return fileLabel(meta) + (meta.url ? `<img class="stPreviewImage" alt="${esc(meta.name)}" src="${esc(meta.url)}">` : "");
}
export function entry(id, label, kind, value = "", rows = 4) {
  if (!binary(kind)) return field(label,area(id,typeof value === "string" ? value : "",description(kind),rows));
  return `<div class="stUpload"><label for="${id}">${esc(label)}</label>
    <div class="stUploadInfo">${stagedLabel(value)}</div>
    <label class="stDrop" for="${id}"><input type="file" id="${id}"
      ${kind === "image" ? 'accept="image/png,image/jpeg"' : kind === "audio" ? 'accept="audio/wav,.wav"' :
        kind === "video" ? 'accept="video/mp4,.mp4"' : ""}>
      ${icon("plus")}<span>${esc(tr("PickFile"))}</span></label>
    <span class="stUploadProgress" role="status"></span>${hint(kind === "audio" ? l("spAudioFormats") : kind === "video" ? l("spVideoFormats") : tr(kind === "image" ? "ImageLimit" : "FileLimit"))}</div>`;
}

export function bindEntry(id, kind, update) {
  const input = $("#"+id);
  if (!input) return;
  if (!binary(kind)) {
    input.oninput = () => update(input.value);
    return;
  }
  const wrap = input.closest(".stUpload"), info = wrap.querySelector(".stUploadInfo");
  const progress = wrap.querySelector(".stUploadProgress");
  const drop = wrap.querySelector(".stDrop");
  drop.ondragover = (e) => { e.preventDefault(); drop.classList.add("stHover"); };
  drop.ondragleave = () => drop.classList.remove("stHover");
  drop.ondrop = (e) => {
    e.preventDefault();
    drop.classList.remove("stHover");
    if (!input.disabled) receive(e.dataTransfer.files);
  };
  input.onchange = () => { if (input.files.length) receive(input.files); };
  async function receive(files) {
    const file = files[0];
    let token, url;
    feedback("");
    const snapshot = [];
    input.disabled = true;
    wrap.setAttribute("aria-busy","true");
    try {
      if (files.length !== 1 || !file.size || file.size > 8*1024*1024) throw Error(tr("SizeError"));
      let part;
      for (let offset=0; offset<file.size; offset+=CHUNK) {
        const bytes = new Uint8Array(await file.slice(offset,offset+CHUNK).arrayBuffer());
        if (!input.isConnected) return;
        if (kind === "image") snapshot.push(bytes);
        part = await api("studio-part", { upload:token, offset, type:kind, name:file.name,
          size:file.size, chunk:encode(bytes) });
        token = part.upload;
        progress.textContent = number(Math.floor(part.offset/file.size*100))+"%";
      }
      if (!part.complete || part.offset !== file.size) throw Error(tr("Incomplete"));
      if (kind === "image") {
        url = URL.createObjectURL(new Blob(snapshot,{ type:part.mime }));
        const image = new Image();
        image.src = url;
        await image.decode();
      }
      if (!input.isConnected) return;
      uploaded.set(token,{...part,url});
      const value = {upload:token};
      update(value);
      info.innerHTML = stagedLabel(value);
      token = url = null;
    } catch (e) {
      if (input.isConnected) feedback(e);
    } finally {
      if (token) release(token);
      if (url) URL.revokeObjectURL(url);
      input.value = "";
      input.disabled = false;
      progress.textContent = "";
      wrap.removeAttribute("aria-busy");
    }
  }
}
export function checkUploads() {
  if ($(".stUpload[aria-busy]")) throw Error(tr("WaitFile"));
}

export async function fileBlob(run, ref, live) {
  const meta = run.materials[ref], chunks = [];
  let offset = 0;
  while (offset < meta.size) {
    if (!live()) throw Error(tr("Incomplete"));
    const part = await api("studio-value",{ id:run.id,ref,offset });
    const data = Uint8Array.from(atob(part.chunk), (ch) => ch.charCodeAt(0));
    if (part.size !== meta.size || data.length === 0 || part.offset !== offset+data.length ||
        part.offset > meta.size) throw Error(tr("Incomplete"));
    offset = part.offset;
    chunks.push(data);
  }
  return new Blob(chunks,{type:["image","audio","video"].includes(meta.type) ? meta.mime : "application/octet-stream"});
}

export function download(blob,name) {
  const anchor = document.createElement("a");
  anchor.href = URL.createObjectURL(blob);
  anchor.download = /\.(?:png|jpe?g|wav|mp4|pdf|jsonl?|md|txt|csv|tsv|diff|patch|zip|bin|log|docx|xlsx|pptx|od[tsp])$/i.test(name)
      ? name : name+".bin";
  anchor.rel = "noopener";
  document.body.append(anchor);
  anchor.click();
  anchor.remove();
  setTimeout(() => URL.revokeObjectURL(anchor.href),60000);
}
