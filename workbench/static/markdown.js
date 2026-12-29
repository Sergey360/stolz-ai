// Trusted nodes are created here. No user markup enters the HTML parser.
import { l } from "./locale.js";
export function markdown(target, source) {
  try {
    if (source.length > 160000) throw RangeError();
    textBlocks(target, source);
  } catch {
    const raw = document.createElement("pre");
    raw.className = "raw";
    raw.textContent = source;
    target.replaceChildren(raw);
  }
}
function textBlocks(target, str) {
  let remaining = 6000;
  const t = (text) => document.createTextNode(text);
  const lines = String(str).replace(/\r\n?/g, "\n").split("\n"),
    node = (name, parent, body) => {
      if (--remaining < 0) throw RangeError();
      const a = document.createElement(name);
      parent.appendChild(a);
      if (body != null) a.textContent = body;
      return a;
    };
  function inline(el, text) {
    const re =
      /`([^`\n]{1,2048})`|\*\*([^*\n]{1,1500})\*\*|\*([^*\n]{1,1500})\*|(!?)\[([^\[\]\n]{1,400})\]\(([^()\s]{1,1500})\)/g;
    let m,
      at = 0;
    while ((m = re.exec(text)) !== null) {
      el.append(t(text.slice(at, m.index)));
      at = re.lastIndex;
      if (m[1]) node("code", el, m[1]);
      else if (m[2]) node("strong", el, m[2]);
      else if (m[3]) node("em", el, m[3]);
      else if (m[4]) el.append(t(m[5]));
      else {
        let valid = null;
        try {
          const u = new URL(m[6]);
          if (/^https?:\/\//i.test(m[6]) && !u.username && !u.password && !/[\u0000-\u0020\\]/.test(m[6]))
            valid = u.href;
        } catch (e) {}
        if (valid) {
          const a = node("a", el, m[5]);
          a.rel = "noopener noreferrer";
          a.referrerPolicy = "no-referrer";
          a.target = "_blank";
          a.href = valid;
        } else el.append(t(m[5]));
      }
    }
    el.append(t(text.slice(at)));
  }
  target.replaceChildren();
  const block = /^(?:\s*$|#{1,6}\s+|\s*[-+*]\s+|\s*\d+\.\s+|```|>|\|)/;
  const cells = (q) =>
    q
      .trim()
      .replace(/^\||\|$/g, "")
      .split("|")
      .map((p) => p.trim());
  for (let k = 0; k < lines.length; ) {
    const line = lines[k++],
      list = /^\s*(?:([-+*])|\d+\.)\s+/.exec(line);
    if (!line.trim()) continue;
    if (/^```/.test(line)) {
      let plain = [];
      while (k < lines.length && !/^```\s*$/.test(lines[k])) plain.push(lines[k++]);
      if (k < lines.length) k++;
      const p = node("pre", target);
      p.tabIndex = 0;
      node("code", p, plain.join("\n"));
      const copy = node("button", p, l("copy"));
      copy.type = "button";
      copy.className = "copyCode";
      copy.dataset.act = "copyCode";
      continue;
    }
    if (/^#{1,6}\s/.test(line)) {
      inline(node(/^#{1,2}\s/.test(line) ? "h2" : "h3", target), line.replace(/^#{1,6}\s+/, ""));
      continue;
    }
    if (list) {
      const ul = node(list[1] ? "ul" : "ol", target);
      const p = list[1] ? /^\s*[-+*]\s+/ : /^\s*\d+\.\s+/;
      inline(node("li", ul), line.replace(p, ""));
      while (k < lines.length && p.test(lines[k])) inline(node("li", ul), lines[k++].replace(p, ""));
      continue;
    }
    if (/^>/.test(line)) {
      inline(node("blockquote", target), line.replace(/^>\s*/, ""));
      continue;
    }
    if (
      line.includes("|") &&
      k < lines.length &&
      lines[k].includes("|") &&
      cells(line).length === cells(lines[k]).length &&
      cells(lines[k]).every((q) => /^:?-{3,}:?$/.test(q))
    ) {
      const pane = node("div", target);
      pane.className = "scrollTable";
      pane.tabIndex = 0;
      const table = node("table", pane),
        row = node("tr", node("thead", table));
      cells(line).forEach((s) => inline(node("th", row), s));
      const contents = node("tbody", table);
      k++;
      while (k < lines.length && lines[k].includes("|") && cells(lines[k]).length === row.cells.length) {
        const r = node("tr", contents);
        cells(lines[k++]).forEach((x) => {
          const td = node("td", r);
          inline(td, x);
        });
      }
      continue;
    }
    let part = line;
    while (
      k < lines.length &&
      !block.test(lines[k]) &&
      !(lines[k].includes("|") && lines[k + 1]?.includes("---"))
    )
      part += " " + lines[k++];
    inline(node("p", target), part);
  }
}
