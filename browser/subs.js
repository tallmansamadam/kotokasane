// Subtitle parsing for the browser (mirrors kotokasane/subs.py). All times are integer milliseconds.
const KotokasaneParse = (() => {
  function parseTime(s) {
    const m = String(s).trim().match(/^(?:(\d+):)?(\d{1,2}):(\d{1,2})(?:[,.:](\d{1,3}))?$/);
    if (!m) return NaN;
    const ms = parseInt((m[4] || "0").padEnd(3, "0").slice(0, 3), 10);
    return ((parseInt(m[1] || "0", 10) * 60 + parseInt(m[2], 10)) * 60 + parseInt(m[3], 10)) * 1000 + ms;
  }

  const decoder = document.createElement("textarea");
  function clean(text) {
    text = text.replace(/\{[^}]*\}/g, "").replace(/<\d{1,2}:\d{2}(?::\d{2})?\.\d{3}>/g, "")
      .replace(/<\/?(i|b|u|s|font|span|c|v|ruby|rt|rp|lang)([ .][^>]*)?>/gi, "")
      .replace(/\\N|\\n/g, "\n").replace(/\\h/g, " ");
    decoder.innerHTML = text;
    text = decoder.value;
    return text.split(/\r?\n/).map((l) => l.trim()).filter(Boolean).join("\n");
  }

  function srt(text) {
    const cues = [];
    const timing = /^\s*((?:\d+:)?\d{1,2}:\d{1,2}(?:[,.:]\d{1,3})?)\s*-->\s*((?:\d+:)?\d{1,2}:\d{1,2}(?:[,.:]\d{1,3})?)/;
    let cur = null, buf = [];
    const flush = () => {
      if (!cur) return;
      while (buf.length && (!buf[buf.length - 1].trim() || /^\d+$/.test(buf[buf.length - 1].trim()))) buf.pop();
      cur.text = clean(buf.join("\n"));
      if (cur.text) cues.push(cur);
    };
    for (const line of text.replace(/\r\n?/g, "\n").split("\n")) {
      const m = line.match(timing);
      if (m) { flush(); buf = []; cur = { start: parseTime(m[1]), end: parseTime(m[2]), text: "" }; continue; }
      if (cur) buf.push(line);
    }
    flush();
    return cues;
  }

  function ass(text) {
    const cues = [];
    let fields = ["layer", "start", "end", "style", "name", "marginl", "marginr", "marginv", "effect", "text"];
    let inEvents = false;
    for (const raw of text.replace(/\r\n?/g, "\n").split("\n")) {
      const line = raw.trim();
      if (line.startsWith("[")) { inEvents = line.toLowerCase() === "[events]"; continue; }
      if (!inEvents) continue;
      if (/^format:/i.test(line)) { fields = line.slice(7).split(",").map((f) => f.trim().toLowerCase()); continue; }
      if (!/^dialogue:/i.test(line)) continue;
      const parts = [];
      let rest = line.slice(9);
      for (let i = 0; i < fields.length - 1; i++) {
        const j = rest.indexOf(",");
        if (j < 0) break;
        parts.push(rest.slice(0, j));
        rest = rest.slice(j + 1);
      }
      parts.push(rest);
      const rec = Object.fromEntries(fields.map((f, i) => [f, parts[i] || ""]));
      if (/\\p[1-9]/.test(rec.text)) continue;
      const body = clean(rec.text);
      const style = (rec.style || "").trim();
      const kind = /sign|^ts|title|note|screen/i.test(style) || /\\(pos|move)\(/.test(rec.text) ? "sign"
        : (/kara|song|^op|^ed|lyric/i.test(style) ? "song" : "dialogue");
      if (body) cues.push({ start: parseTime(rec.start), end: parseTime(rec.end), text: body, kind });
    }
    return cues;
  }

  function ttmlTime(v, tickRate, frameRate) {
    v = v.trim();
    if (v.endsWith("t")) return Math.round(parseInt(v, 10) * 1000 / tickRate);
    if (v.endsWith("ms")) return Math.round(parseFloat(v));
    if (v.endsWith("s")) return Math.round(parseFloat(v) * 1000);
    const p = v.split(":");
    if (p.length === 4) return Math.round(((+p[0] * 60 + +p[1]) * 60 + +p[2]) * 1000 + +p[3] * 1000 / frameRate);
    return parseTime(v);
  }

  function ttml(text) {
    const doc = new DOMParser().parseFromString(text, "text/xml");
    const root = doc.documentElement;
    if (root.nodeName === "timedtext") { // YouTube srv3
      return [...doc.getElementsByTagName("p")].map((p) => {
        const start = parseInt(p.getAttribute("t") || "0", 10);
        return { start, end: start + parseInt(p.getAttribute("d") || "0", 10), text: clean(p.textContent || "") };
      }).filter((c) => c.text);
    }
    const attr = (el, name) => {
      for (const a of el.attributes) if (a.localName === name) return a.value;
      return null;
    };
    const tickRate = parseInt(attr(root, "tickRate") || "10000000", 10);
    const frameRate = parseFloat(attr(root, "frameRate") || "30");
    const out = [];
    const collect = (el) => {
      let s = "";
      for (const n of el.childNodes) {
        if (n.nodeType === 3) s += n.nodeValue;
        else if (n.nodeType === 1) {
          const role = attr(n, "role") || "";
          if (n.localName === "br") s += "\n";
          else if (n.localName === "rt" || /ruby-text/.test(role)) { /* skip furigana */ }
          else s += collect(n);
        }
      }
      return s;
    };
    for (const p of doc.getElementsByTagNameNS("*", "p")) {
      const b = attr(p, "begin");
      if (b == null) continue;
      const start = ttmlTime(b, tickRate, frameRate);
      const e = attr(p, "end");
      const end = e != null ? ttmlTime(e, tickRate, frameRate) : start + ttmlTime(attr(p, "dur") || "2s", tickRate, frameRate);
      const body = clean(collect(p).replace(/\n/g, "\\N"));
      if (body) out.push({ start, end, text: body });
    }
    return out;
  }

  function json3(text) {
    const data = JSON.parse(text);
    return (data.events || []).filter((e) => e.segs).map((e) => ({
      start: e.tStartMs | 0, end: (e.tStartMs | 0) + (e.dDurationMs | 0),
      text: clean(e.segs.map((s) => s.utf8 || "").join("")),
    })).filter((c) => c.text);
  }

  function sniff(text) {
    const head = text.replace(/^﻿/, "").trimStart().slice(0, 4000);
    if (head.startsWith("WEBVTT")) return "vtt";
    if (head.includes("[Script Info]") || /^\s*Dialogue:/m.test(head)) return "ass";
    if (head.startsWith("<")) return "ttml";
    if (head.startsWith("{")) return "json3";
    if (head.includes("-->")) return "srt";
    return "";
  }

  function parse(text) {
    const fmt = sniff(text);
    const fn = { vtt: srt, srt, ass, ttml, json3 }[fmt];
    if (!fn) return [];
    const cues = fn(text).filter((c) => Number.isFinite(c.start) && Number.isFinite(c.end) && c.text);
    cues.sort((a, b) => a.start - b.start || a.end - b.end);
    const seen = new Set();
    return cues.filter((c) => {
      const k = `${c.start}|${c.end}|${c.text}`;
      if (seen.has(k)) return false;
      seen.add(k);
      c.kind = c.kind || "dialogue";
      return true;
    });
  }

  function detectLang(cues, url) {
    const m = String(url || "").match(/[?&/._-](?:lang|language|tlang|hl)?=?(ja|jp|jpn|en|eng|zh|ko|es|fr|de|pt)(?:[-_][A-Za-z]{2,4})?(?=[&/._-]|$)/i);
    const sample = cues.slice(0, 300).map((c) => c.text).join("");
    let kana = 0, han = 0, hangul = 0, latin = 0;
    for (const ch of sample) {
      const o = ch.codePointAt(0);
      if (o >= 0x3040 && o <= 0x30ff) kana++;
      else if (o >= 0x4e00 && o <= 0x9fff) han++;
      else if (o >= 0xac00 && o <= 0xd7af) hangul++;
      else if (/[A-Za-z]/.test(ch)) latin++;
    }
    const total = kana + han + hangul + latin || 1;
    if (kana > 0.05 * total) return "ja";
    if (hangul > 0.3 * total) return "ko";
    if (han > 0.3 * total) return "zh";
    if (m) return { jp: "ja", jpn: "ja", eng: "en" }[m[1].toLowerCase()] || m[1].toLowerCase().slice(0, 2);
    return latin > 0.5 * total ? "en" : "";
  }

  return { parse, parseTime, detectLang };
})();
