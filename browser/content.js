// Kotokasane overlay: shows a Japanese and an English track over the page's main <video>, in sync with
// video.currentTime (frame-accurate via requestVideoFrameCallback where available).
(() => {
  if (window.__kotokasaneContent) return;
  window.__kotokasaneContent = true;

  const host = typeof KotokasaneHost === "undefined" ? null : KotokasaneHost;  // set inside Jellyfin (jellyfin.js)
  const state = {
    tracks: [],          // {id, label, lang, cues, source}
    tl: null, nl: null,  // assigned track ids
    offsets: { tl: 0, nl: 0 },
    opts: { show: true, furigana: true, match: true, speak: true, nativeMode: "show", hideSite: false, pauseOnHover: true, autoPause: false },
    server: false,
  };
  let video = null;
  let overlay, tlBox, nlBox, toast;
  let lastKey = "";
  let mediaTimeMs = 0, mediaTimeAt = 0;
  let pausedFor = null;
  let nextId = 1;

  // ------------------------------------------------------------------------------ storage

  const siteKey = "opts:" + location.hostname;
  chrome.storage.local.get([siteKey], (r) => {
    Object.assign(state.opts, r[siteKey] || {});
    applySiteHiding();
  });
  const saveOpts = () => chrome.storage.local.set({ [siteKey]: state.opts });

  function server(path, body) {
    return new Promise((resolve) => {
      try {
        chrome.runtime.sendMessage({ type: "server", path, body }, (r) => resolve(r || { error: "no response" }));
      } catch (e) { resolve({ error: String(e) }); }
    });
  }
  if (host) state.server = true;  // the plugin starts the service when it's needed
  else server("/status").then((r) => { state.server = !!(r && r.ok); });

  // ------------------------------------------------------------------------------ tracks

  function addTrack(cues, label, url, lang, quiet) {
    if (!cues || cues.length < 3) return null;
    lang = lang || KotokasaneParse.detectLang(cues, url);
    const sig = cues.length + ":" + cues[0].start + ":" + cues[cues.length - 1].end + ":" + lang;
    if (state.tracks.some((t) => t.sig === sig)) return null;
    const t = { id: nextId++, label: label || url || "track", lang, cues, sig, source: url ? "page" : "file" };
    state.tracks.push(t);
    if (lang === "ja" && state.tl == null) state.tl = t.id;
    else if (lang && lang !== "ja" && state.nl == null && (lang === "en" || !state.tracks.some((x) => x.lang === "en"))) state.nl = t.id;
    if (!quiet) showToast(`Subtitles found: ${label || lang} (${cues.length} lines)`);
    lastKey = "";
    return t;
  }

  window.addEventListener("message", (e) => {
    const d = e.data;
    if (!d || d.__kotokasane !== "captured") return;
    try {
      const cues = KotokasaneParse.parse(d.text);
      const name = decodeURIComponent((d.url.split("?")[0].split("/").pop() || "subtitles")).slice(0, 60);
      addTrack(cues, name, d.url);
    } catch (err) { /* not subtitles after all */ }
  });

  function scanTextTracks() {
    if (!video) return;
    for (const tt of video.textTracks || []) {
      if (tt.mode === "disabled") tt.mode = "hidden"; // loads cues without showing them
      if (!tt.cues || tt.cues.length < 3 || tt.__kotokasaneTaken) continue;
      const cues = [...tt.cues].map((c) => ({ start: Math.round(c.startTime * 1000), end: Math.round(c.endTime * 1000),
        text: (c.text || "").replace(/<[^>]+>/g, ""), kind: "dialogue" })).filter((c) => c.text);
      if (addTrack(cues, tt.label || tt.language || "text track", "", (tt.language || "").slice(0, 2))) tt.__kotokasaneTaken = true;
    }
  }

  const byId = (id) => state.tracks.find((t) => t.id === id) || null;

  // ------------------------------------------------------------------------------- video

  function pickVideo() {
    if (host) { video = host.video(); return; }
    if (document.documentElement.dataset.kotokasane) { video = null; return; }  // Jellyfin with the plugin: it draws the overlay
    let best = null, area = 0;
    for (const v of document.querySelectorAll("video")) {
      const r = v.getBoundingClientRect();
      const a = r.width * r.height;
      if (a > area && r.width > 160) { best = v; area = a; }
    }
    if (best !== video) {
      video = best;
      if (video && video.requestVideoFrameCallback) {
        const onFrame = (now, meta) => {
          mediaTimeMs = meta.mediaTime * 1000;
          mediaTimeAt = performance.now();
          if (video === best) video.requestVideoFrameCallback(onFrame);
        };
        video.requestVideoFrameCallback(onFrame);
      }
    }
  }

  function currentMs() {
    if (!video) return 0;
    const ct = video.currentTime * 1000;
    // mediaTime is the presentation time of the frame on screen; extrapolate between frames.
    if (mediaTimeAt && !video.paused) {
      const est = mediaTimeMs + (performance.now() - mediaTimeAt) * video.playbackRate;
      if (Math.abs(est - ct) < 250) return est;
    }
    return ct;
  }

  // ----------------------------------------------------------------------------- overlay

  function ensureOverlay() {
    if (overlay) return;
    overlay = document.createElement("div");
    overlay.id = "kotokasane-overlay";
    tlBox = document.createElement("div");
    tlBox.className = "ds-tl";
    nlBox = document.createElement("div");
    nlBox.className = "ds-nl";
    overlay.append(tlBox, nlBox);
    if (host) for (const ev of ["click", "dblclick", "mousedown", "pointerdown"]) overlay.addEventListener(ev, (e) => e.stopPropagation());
    overlay.addEventListener("mouseenter", () => {
      if (state.opts.nativeMode === "hover") nlBox.classList.add("ds-reveal");
    });
    overlay.addEventListener("mouseleave", (e) => {
      const into = e.relatedTarget && e.relatedTarget.closest && e.relatedTarget.closest(".ds-card, .ds-popup");
      if (into) return;
      resumeAfterHover();
      nlBox.classList.remove("ds-reveal");
    });
    document.documentElement.appendChild(overlay);
    toast = document.createElement("div");
    toast.id = "kotokasane-toast";
    document.documentElement.appendChild(toast);
  }

  function placeOverlay() {
    const fs = document.fullscreenElement || document.webkitFullscreenElement;
    const parent = fs && fs !== video ? fs : document.documentElement;
    if (overlay.parentNode !== parent) parent.appendChild(overlay);
    const r = video.getBoundingClientRect();
    overlay.style.left = r.left + "px";
    overlay.style.width = r.width + "px";
    overlay.style.bottom = (window.innerHeight - r.bottom + Math.max(r.height * 0.06, host ? host.bottom() : 0)) + "px";
    overlay.style.fontSize = Math.max(14, Math.min(42, r.height / 22)) + "px";
  }

  function active(track, t, off) {
    if (!track) return [];
    const cues = track.cues;
    let lo = 0, hi = cues.length;
    while (lo < hi) { const mid = (lo + hi) >> 1; if (cues[mid].start + off <= t) lo = mid + 1; else hi = mid; }
    const out = [];
    for (let i = lo - 1; i >= 0 && i >= lo - 8; i--) {
      const c = cues[i];
      if (c.kind !== "sign" && c.start + off <= t && t < c.end + off) out.unshift(c);
    }
    return out;
  }

  function escapeHtml(s) {
    return s.replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[c]);
  }

  function resumeAfterHover() {
    if (overlay && overlay.__pausedByHover && video && !document.querySelector(".ds-popup")) video.play();
    if (overlay) overlay.__pausedByHover = false;
  }

  // popups live next to the overlay so they also show in fullscreen
  const popupHost = () => (overlay && overlay.parentNode) || document.documentElement;

  let currentEn = "";
  const annotateCache = new Map();

  function renderTl(cues, enText) {
    tlBox.innerHTML = "";
    const lines = [];  // every row on screen, with its cue
    for (const c of cues) {
      const box = document.createElement("div");
      box.className = "ds-cue";
      for (const t of c.text.split("\n")) {
        const d = document.createElement("div");
        d.className = "ds-line" + (c.mt ? " ds-mt" : "");
        d.textContent = t;
        box.appendChild(d);
        lines.push({ d, cue: c, t });
      }
      tlBox.appendChild(box);
    }
    if (state.server && lines.length) decorate(lines, enText);
  }

  async function decorate(lines, enText, tries = 0) {
    const jp = lines.map((l) => l.t).join("\n");
    const key = jp + "\u0000" + enText + "\u0000" + state.opts.match;
    let r = annotateCache.get(key);
    if (!r) {
      r = await server("/annotate", { jp, en: enText, match: state.opts.match });
      if (!r || !r.lines) return;
      if (!r.pending) annotateCache.set(key, r);
      else if (tries < 6) setTimeout(() => { if (lines[0].d.isConnected && !card) decorate(lines, enText, tries + 1); }, 1200);  // better colours are coming
    }
    let index = 0;
    r.lines.forEach((words, i) => {
      const { d: line, cue } = lines[i] || {};
      if (!line || !line.isConnected) return;
      line.innerHTML = "";
      for (const word of words) {
        const w = { ...word, jp, index: index++ };
        const span = document.createElement("span");
        span.className = "ds-word" + (w.content ? ` ds-${w.status}` : "") + (w.color ? " ds-paired" : "");
        if (w.color) { span.style.color = w.color; span.style.borderBottomColor = w.color; }
        span.innerHTML = w.furigana.map(([t, rd]) =>
          rd && state.opts.furigana ? `<ruby>${escapeHtml(t)}<rt>${escapeHtml(rd)}</rt></ruby>` : escapeHtml(t)).join("");
        if (w.content) {
          span.addEventListener("click", (e) => { e.stopPropagation(); hideCard(); lookup(w, cue, span); });
          span.addEventListener("mouseenter", () => hoverStart(w, span));
          span.addEventListener("mouseleave", () => hoverEnd());
        }
        line.appendChild(span);
      }
    });
    if (r.en_spans && r.en_spans.length && enText === currentEn) colorNative(r.en_spans);
  }

  function colorNative(spans) {
    const text = currentEn;
    spans = [...spans].sort((x, y) => x[0] - y[0]);
    let html = "", pos = 0;
    for (const [a, b, color] of spans) {
      if (a < pos) continue;
      html += escapeHtml(text.slice(pos, a)) +
        `<span class="ds-en-paired" style="color:${color};border-bottom-color:${color}">${escapeHtml(text.slice(a, b))}</span>`;
      pos = b;
    }
    nlBox.innerHTML = html + escapeHtml(text.slice(pos));
  }

  // ------------------------------------------------------------------------- hover card

  let card = null, cardFor = null, cardTimer = null, cardLeaveTimer = null;
  const infoCache = new Map();

  // Pause only while a Japanese word (or its card / popup) is under the mouse.
  let overWord = false, overCard = false, resumeTimer = null;

  function scheduleResume() {
    clearTimeout(resumeTimer);
    resumeTimer = setTimeout(() => {  // grace period: lets the mouse travel from a word onto its card
      if (!overWord && !overCard && !document.querySelector(".ds-popup")) resumeAfterHover();
    }, 360);
  }

  function hoverStart(w, span) {
    overWord = true;
    clearTimeout(resumeTimer);
    if (state.opts.pauseOnHover && video && !video.paused) { video.pause(); overlay.__pausedByHover = true; }
    clearTimeout(cardLeaveTimer);
    if (card && cardFor === span) return;
    clearTimeout(cardTimer);
    cardTimer = setTimeout(() => showCard(w, span), 350);
  }

  function hoverEnd() {
    overWord = false;
    scheduleResume();
    clearTimeout(cardTimer);
    clearTimeout(cardLeaveTimer);
    cardLeaveTimer = setTimeout(hideCard, 250);
  }

  function hideCard() {
    clearTimeout(cardTimer);
    if (card) card.remove();
    card = cardFor = null;
  }

  function speak(text) {
    if (!state.opts.speak || !text) return;
    if (host && !(window.speechSynthesis && speechSynthesis.getVoices().some((v) => /^ja/i.test(v.lang)))) { host.say(text); return; }
    if (!window.speechSynthesis) return;
    speechSynthesis.cancel();
    const u = new SpeechSynthesisUtterance(text);
    u.lang = "ja-JP";
    const voices = speechSynthesis.getVoices().filter((v) => v.lang && v.lang.toLowerCase().startsWith("ja"));
    // prefer the natural-sounding online voices Edge/Chrome offer
    u.voice = voices.find((v) => /natural|online|google/i.test(v.name)) || voices[0] || null;
    u.rate = 0.9;
    speechSynthesis.speak(u);
  }

  // what the server needs to explain the highlighted text as written (not just its dictionary form)
  function wordQuery(w) {
    return { text: w.text, surface_reading: w.reading, lemma: w.lemma, reading: w.lemma_reading, pos: w.pos || "", parts: w.parts || 1,
      jp: w.jp, index: w.index };
  }

  const REG = { common: "#5fd3c6", polite: "#7fb2ff", honorific: "#c79bff", humble: "#c79bff", formal: "#7fb2ff", casual: "#ffb454",
    slang: "#ff8d6b", rough: "#ff6b7a", dialect: "#e3c15a", neutral: "#8b91a3" };
  function registerHtml(badges) {
    if (!badges || !badges.length) return "";
    return `<div class="ds-reg">` + badges.map(([label, tip, kind]) =>
      `<span style="color:${REG[kind] || REG.neutral}" title="${escapeHtml(tip)}">${escapeHtml(label)}</span>`).join("") + `</div>`;
  }

  const toHira = (s) => (s || "").replace(/[ァ-ヶ]/g, (c) => String.fromCharCode(c.charCodeAt(0) - 0x60));

  // the highlighted text with its reading, then the dictionary form it comes from
  function headHtml(w, e0, whole) {
    const rd = w.reading && w.reading !== toHira(w.text) ? w.reading : "";
    const pos = whole ? "set phrase" : (e0 && e0.senses[0] && e0.senses[0].pos ? e0.senses[0].pos.slice(0, 2).join(", ") : "");
    let html = `<div class="ds-h"><b>${escapeHtml(w.text)}</b>` + (rd ? ` <span class="ds-rd">${escapeHtml(rd)}</span>` : "") +
      (pos ? ` <span class="ds-pos">${escapeHtml(pos)}</span>` : "") + `</div>`;
    if (!whole && w.text !== w.lemma) {
      const alt = e0 && e0.headword !== w.lemma ? e0.headword : "";
      const shown = alt ? (toHira(e0.reading) === toHira(w.lemma_reading) ? `${w.lemma}（${alt}）` : `${w.lemma} → ${alt}`) : w.lemma;
      const r = e0 ? e0.reading : w.lemma_reading;
      html += `<div class="ds-from"><span class="ds-dim">dictionary form</span> <b>${escapeHtml(shown)}</b>` +
        (r && r !== w.lemma ? ` <span class="ds-rd">${escapeHtml(r)}</span>` : "") + `</div>`;
    }
    return html;
  }

  function breakdownHtml(w) {
    const bd = w.breakdown || [];
    if (!(bd.length > 1 || (bd.length && w.text !== w.lemma))) return "";
    return `<div class="ds-sec">How it's built</div><table class="ds-bd">` +
      bd.map(([piece, desc]) => `<tr><td>${escapeHtml(piece)}</td><td>${escapeHtml(desc)}</td></tr>`).join("") + `</table>`;
  }

  async function showCard(w, span) {
    speak(w.reading || w.text);
    const key = w.text + "|" + w.lemma + "|" + w.reading;
    let info = infoCache.get(key);
    if (!info) {
      info = await server("/wordinfo", wordQuery(w));
      if (!info || info.error) return;
      infoCache.set(key, info);
    }
    if (!span.isConnected) return;
    hideCard();
    const e0 = (info.entries || [])[0];
    let html = headHtml(w, e0, info.whole) + registerHtml(info.register);
    if (e0) html += e0.senses.slice(0, 3).map((s, i) => `<div class="ds-s">${i + 1}. ${escapeHtml(s.gloss.slice(0, 4).join("; "))}</div>`).join("");
    else html += `<div class="ds-s ds-dim">${info.dictionary_installed ? "(no dictionary entry)" : "Dictionary not installed (Kotokasane → Settings)"}</div>`;
    html += breakdownHtml(w);
    if (info.kanji && info.kanji.length) {
      html += `<div class="ds-sec">Kanji</div>`;
      const split = info.kanji.filter((k) => k.here && k.here[0]);  // how a compound's reading divides over its kanji
      if (split.length > 1) html += `<div class="ds-split">${split.map((k) => `<b>${escapeHtml(k.literal)}</b> ${escapeHtml(k.here[0])}`).join(" · ")}</div>`;
      for (const k of info.kanji.slice(0, 4)) {
        const meta = [];
        if (k.strokes) meta.push(`${k.strokes} strokes`);
        if (k.grade) meta.push(k.grade <= 6 ? `grade ${k.grade}` : k.grade === 8 ? "secondary school" : "jinmeiyō");
        if (k.jlpt) meta.push(`old JLPT ${k.jlpt}`);
        if (k.freq) meta.push(`#${k.freq} most common`);
        const svg = k.paths && k.paths.length
          ? `<svg viewBox="0 0 109 109" class="ds-strokes">` +
            k.paths.map((d) => `<path class="ds-ghost" d="${escapeHtml(d)}"/>`).join("") +
            k.paths.map((d) => `<path class="ds-stroke" d="${escapeHtml(d)}"/>`).join("") + `</svg>`
          : `<div class="ds-kbig">${escapeHtml(k.literal)}</div>`;
        html += `<div class="ds-krow">${svg}<div class="ds-kinfo">` +
          (k.meanings ? `<b>${escapeHtml(k.meanings.join(", "))}</b>` +
            (k.here && k.here[0] ? `<div class="ds-here">here <b>${escapeHtml(k.here[0])}</b>${k.here[1] ? ` ${k.here[1]}` : ""}</div>` : "") +
            (k.on && k.on.length ? `<div>On: ${escapeHtml(k.on.join("、"))}</div>` : "") +
            (k.kun && k.kun.length ? `<div>Kun: ${escapeHtml(k.kun.join("、"))}</div>` : "") +
            `<div class="ds-dim">${escapeHtml(meta.join(" · "))}</div>`
            : `<span class="ds-dim">${info.kanji_installed ? "" : "Kanji details: Kotokasane → Settings → Download kanji data"}</span>`) +
          `</div></div>`;
      }
    }
    html += `<div class="ds-foot">click the word for word status and flashcards</div>`;
    card = document.createElement("div");
    card.className = "ds-card";
    card.innerHTML = html;
    cardFor = span;
    card.addEventListener("mouseenter", () => { overCard = true; clearTimeout(cardLeaveTimer); clearTimeout(resumeTimer); });
    card.addEventListener("mouseleave", (e) => {
      overCard = false;
      if (overlay && e.relatedTarget && overlay.contains(e.relatedTarget)) { hoverEnd(); return; }
      hideCard();
      scheduleResume();
    });
    popupHost().appendChild(card);
    const a = span.getBoundingClientRect();
    if (a.top > window.innerHeight / 2) card.style.maxHeight = a.top - 44 + "px";  // fits above the word
    const top = a.top - card.offsetHeight - 10;
    card.style.left = Math.max(8, Math.min(window.innerWidth - card.offsetWidth - 8, a.left)) + "px";
    card.style.top = (top > 8 ? top : a.bottom + 10) + "px";
    animateStrokes([...card.querySelectorAll("svg.ds-strokes")]);
  }

  // stroke order for each kanji in turn: the next one starts only when the previous is finished
  function animateStrokes(svgs) {
    if (!svgs.length) return;
    const ns = "http://www.w3.org/2000/svg";
    const all = svgs.map((svg) => {
      const strokes = [...svg.querySelectorAll("path.ds-stroke")];
      strokes.forEach((p, i) => {  // stroke numbers at each stroke's start, shown as its stroke begins
        const pt = p.getPointAtLength(0);
        const t = document.createElementNS(ns, "text");
        t.setAttribute("x", pt.x - 3);
        t.setAttribute("y", pt.y - 2);
        t.setAttribute("class", "ds-num");
        t.textContent = i + 1;
        svg.appendChild(t);
        p._num = t;
      });
      return strokes;
    });
    const run = () => {
      if (!svgs[0].isConnected) return;
      let delay = 200;
      for (const strokes of all) {
        for (const p of strokes) {
          const len = p.getTotalLength();
          p.getAnimations().forEach((an) => an.cancel());
          p.style.strokeDasharray = len;
          p.style.strokeDashoffset = len;
          p._num.getAnimations().forEach((an) => an.cancel());
          p._num.style.opacity = 0;
          const dur = 150 + len * 7;
          p.animate([{ strokeDashoffset: len }, { strokeDashoffset: 0 }], { duration: dur, delay, fill: "forwards", easing: "ease-in-out" });
          p._num.animate([{ opacity: 0 }, { opacity: 1 }], { duration: 1, delay, fill: "forwards" });
          delay += dur + 120;
        }
        delay += 250;  // a beat between kanji
      }
      setTimeout(run, delay + 1400);
    };
    run();
  }

  let closePopup = () => {};

  async function lookup(w, cue, anchor) {
    closePopup();
    if (video && !video.paused) { video.pause(); if (overlay) overlay.__pausedByHover = true; }
    const a = anchor.getBoundingClientRect();
    const r = await server(host ? "/wordinfo" : "/lookup", wordQuery(w));
    const pop = document.createElement("div");
    pop.className = "ds-popup";
    const entries = (r && r.entries) || [];
    const head = entries[0];
    const kanji = [...new Set(w.text)].filter((c) => /[\u3400-\u9fff々]/.test(c));
    const noCard = cue.mt ? "disabled title='machine translated line'" : "";
    const tick = (st) => (r && r.status === st ? "✓ " : "");
    pop.innerHTML = headHtml(w, head, r && r.whole) + registerHtml(r && r.register) +
      (entries.length ? entries.map((e, k) => (k ? `<div class="ds-alt">${escapeHtml(e.headword)}【${escapeHtml(e.reading)}】</div>` : "") +
        e.senses.slice(0, 4).map((s, i) => `<div class="ds-s">${i + 1}. ${escapeHtml(s.gloss.slice(0, 4).join("; "))} <i>${escapeHtml((s.pos || []).slice(0, 2).join(", "))}</i></div>`).join("")).join("")
        : `<div class="ds-s">${escapeHtml((r && r.error) || "No entry")}</div>`) + breakdownHtml(w) +
      `<div class="ds-btns"><button data-s="known">${tick("known")}Known</button>` +
      `<button data-s="learning" title="Marks the word and adds its sentence card and kanji cards">${tick("learning")}Learning</button>` +
      `<button data-s="ignored">${tick("ignored")}Ignore</button><button data-mine="card" ${noCard}>＋ Card</button>` +
      (host && kanji.length ? `<button data-mine="kanji">＋ Kanji (${kanji.join(" ")})</button>` : "") +
      (host && r && r.form ? `<button data-mine="form">＋ Form card</button>` : "") + `</div><div class="ds-msg"></div>`;
    const mine = () => {
      const native = active(byId(state.nl), cue.start + state.offsets.tl + 1, state.offsets.nl).map((c) => c.text).join(" ");
      return server("/mine", { lemma: r && r.whole && head ? head.headword : w.lemma, reading: head ? head.reading : w.lemma_reading,
        meaning: head ? head.senses.slice(0, 2).map((s) => s.gloss.slice(0, 3).join("; ")).join(" / ") : "",
        sentence: cue.text.replace(/\n/g, " "), sentence_native: native, url: location.href, time: cue.start, mt: !!cue.mt });
    };
    const say = (text) => { pop.querySelector(".ds-msg").textContent = text; };
    const en = currentEn;
    // stays open: keep exploring the word
    pop.addEventListener("click", async (e) => {
      e.stopPropagation();
      const b = e.target.closest("button");
      if (!b) return;
      const st = b.dataset.s, what = b.dataset.mine;
      let done;
      if (host && (what || st === "learning")) {
        say("…");
        done = await host.card(what || "learn", w, cue, en);
      } else if (st) {
        // Learning also adds the sentence card and (on the server) the kanji cards
        if (st === "learning" && !cue.mt) await mine();
        done = await server("/word", { ...wordQuery(w), lemma: w.lemma, status: st });
      } else done = await mine();
      if (!done || done.error) { say((done && done.error) || "Kotokasane not reachable"); return; }
      say(done.message || (st ? { known: "Marked as known", learning: "Learning · cards added", ignored: "Ignored" }[st] : "Card added"));
      annotateCache.clear(); infoCache.clear(); lastKey = "";
      const is = st || done.status;
      for (const x of pop.querySelectorAll("[data-s]")) x.textContent = (x.dataset.s === is ? "✓ " : "") + x.textContent.replace("✓ ", "");
    });
    for (const ev of ["mousedown", "pointerdown", "dblclick"]) pop.addEventListener(ev, (e) => e.stopPropagation());
    popupHost().appendChild(pop);
    pop.style.left = Math.max(8, Math.min(window.innerWidth - pop.offsetWidth - 8, a.left)) + "px";
    pop.style.top = Math.max(8, a.top - pop.offsetHeight - 10) + "px";
    const outside = (e) => {
      if (pop.contains(e.target)) return;
      if (e.type === "keydown" && e.key !== "Escape") return;
      const onWord = e.target.closest && e.target.closest(".ds-word");
      if (!onWord) { e.stopPropagation(); e.preventDefault(); }  // closing must not also pause or leave the player
      closePopup();
      if (!onWord) resumeAfterHover();
    };
    closePopup = () => {
      pop.remove();
      window.removeEventListener("click", outside, true);
      window.removeEventListener("keydown", outside, true);
      closePopup = () => {};
    };
    window.addEventListener("click", outside, true);
    window.addEventListener("keydown", outside, true);
  }

  function renderNl(cues) {
    currentEn = cues.map((c) => c.text.replace(/\n/g, " ")).join(" ");
    nlBox.textContent = currentEn;
    nlBox.classList.toggle("ds-mt", cues.some((c) => c.mt));
    nlBox.classList.toggle("ds-hidden", state.opts.nativeMode === "hide");
    nlBox.classList.toggle("ds-hoveronly", state.opts.nativeMode === "hover");
  }

  function frame() {
    requestAnimationFrame(frame);
    if (!video || !video.isConnected) pickVideo();
    if (!video || (!state.tl && !state.nl) || !state.opts.show) {
      if (overlay) overlay.style.display = "none";
      return;
    }
    ensureOverlay();
    overlay.style.display = "";
    placeOverlay();
    const t = currentMs();
    const tl = active(byId(state.tl), t, state.offsets.tl);
    const nl = active(byId(state.nl), t, state.offsets.nl);
    const key = tl.map((c) => c.start).join(",") + "|" + nl.map((c) => c.start).join(",") + "|" + state.opts.nativeMode +
      state.opts.furigana + state.opts.match;
    if (key !== lastKey) {
      // auto-pause: the Japanese line we were showing just ended
      if (state.opts.autoPause && !video.paused && lastTl && lastTl !== pausedFor && !tl.includes(lastTl)) {
        pausedFor = lastTl;
        video.pause();
        return;
      }
      lastKey = key;
      lastTl = tl[tl.length - 1] || lastTl;
      // keep the last lines on screen while paused, so they can be read and hovered
      if (!(video.paused && !nl.length)) renderNl(nl);
      if (!(video.paused && !tl.length)) { hideCard(); renderTl(tl, currentEn); }
    }
  }
  let lastTl = null;

  // ---------------------------------------------------------------------------- controls

  function seekLine(dir) {
    const track = byId(state.tl) || byId(state.nl);
    if (!track || !video) return;
    const off = track.id === state.tl ? state.offsets.tl : state.offsets.nl;
    const t = currentMs();
    const starts = track.cues.filter((c) => c.kind === "dialogue").map((c) => c.start + off);
    let target = null;
    if (dir < 0) target = [...starts].reverse().find((s) => s < t - 1500);
    else if (dir > 0) target = starts.find((s) => s > t + 200);
    else target = [...starts].reverse().find((s) => s <= t);
    if (target != null) { video.currentTime = Math.max(0, (target - 150) / 1000); pausedFor = null; video.play(); }
  }

  function showToast(msg) {
    if (!toast) ensureOverlay();
    toast.textContent = msg;
    toast.classList.add("ds-on");
    clearTimeout(toast.__t);
    toast.__t = setTimeout(() => toast.classList.remove("ds-on"), 1800);
  }

  window.addEventListener("keydown", (e) => {
    if (!e.altKey || !video) return;
    const k = e.code;
    let handled = true;
    if (k === "KeyJ") { state.opts.show = !state.opts.show; showToast(state.opts.show ? "Subtitles on" : "Subtitles off"); }
    else if (k === "KeyE") { state.opts.nativeMode = { show: "hover", hover: "hide", hide: "show" }[state.opts.nativeMode]; showToast("English: " + state.opts.nativeMode); }
    else if (k === "KeyF") { state.opts.furigana = !state.opts.furigana; }
    else if (k === "KeyK") { state.opts.speak = !state.opts.speak; showToast("Pronounce on hover " + (state.opts.speak ? "on" : "off")); }
    else if (k === "KeyM") { state.opts.match = !state.opts.match; showToast("Colour matching " + (state.opts.match ? "on" : "off")); }
    else if (k === "KeyP") { state.opts.autoPause = !state.opts.autoPause; showToast("Auto-pause " + (state.opts.autoPause ? "on" : "off")); }
    else if (k === "BracketLeft" || k === "BracketRight") {
      const which = e.shiftKey ? "nl" : "tl";
      state.offsets[which] += k === "BracketLeft" ? -100 : 100;
      showToast(`${which === "tl" ? "Japanese" : "English"} ${state.offsets[which] >= 0 ? "+" : ""}${state.offsets[which]} ms`);
    }
    else if (k === "Comma") seekLine(-1);
    else if (k === "Period") seekLine(1);
    else if (k === "KeyR") seekLine(0);
    else handled = false;
    if (handled) { e.preventDefault(); e.stopPropagation(); saveOpts(); lastKey = ""; }
  }, true);

  // ------------------------------------------------------------------------- site subtitles

  const SITE_SUB_SELECTORS = [
    ".player-timedtext", ".ytp-caption-window-container", ".caption-window", "#vilosVttJs",
    ".vjs-text-track-display", ".shaka-text-container", ".atvwebplayersdk-captions-overlay",
    "[class*='captions-overlay']", "[class*='subtitle-container']", "[class*='SubtitleContainer']",
  ];
  function applySiteHiding() {
    let style = document.getElementById("kotokasane-hide-site");
    if (!state.opts.hideSite) { if (style) style.remove(); return; }
    if (!style) {
      style = document.createElement("style");
      style.id = "kotokasane-hide-site";
      document.documentElement.appendChild(style);
    }
    style.textContent = SITE_SUB_SELECTORS.join(",") + "{visibility:hidden !important}" +
      "video::cue{color:transparent !important;background:transparent !important}";
  }

  // ------------------------------------------------------------------------- popup messages

  chrome.runtime.onMessage.addListener((msg, sender, reply) => {
    pickVideo();
    const hasVideo = !!video;
    if (msg.type === "clear") {  // another episode
      state.tracks = [];
      state.tl = state.nl = lastTl = pausedFor = null;
      state.offsets = { tl: 0, nl: 0 };
      lastKey = "";
      closePopup(); hideCard();
      if (overlay) { tlBox.innerHTML = nlBox.innerHTML = currentEn = ""; overlay.style.display = "none"; overlay.__pausedByHover = false; }
      return false;
    }
    if (msg.type === "getState") {
      if (!hasVideo && !state.tracks.length) return false;
      reply({
        hasVideo, server: state.server, tl: state.tl, nl: state.nl, offsets: state.offsets, opts: state.opts,
        tracks: state.tracks.map((t) => ({ id: t.id, label: t.label, lang: t.lang, n: t.cues.length, source: t.source })),
        guess: guessTitle(),
      });
      return false;
    }
    if (!hasVideo) return false;
    if (msg.type === "assign") { state[msg.slot] = msg.id || null; lastKey = ""; }
    else if (msg.type === "opts") { Object.assign(state.opts, msg.opts); saveOpts(); applySiteHiding(); lastKey = ""; }
    else if (msg.type === "offset") { state.offsets[msg.slot] += msg.delta; lastKey = ""; }
    else if (msg.type === "addText") {
      const t = addTrack(KotokasaneParse.parse(msg.text), msg.name, "", msg.lang);
      if (t && msg.slot) state[msg.slot] = t.id;
      reply({ ok: !!t });
      return false;
    }
    else if (msg.type === "addCues") {
      const t = addTrack(msg.cues, msg.name, "", msg.lang, msg.quiet);
      if (t) { t.source = msg.source || "kotokasane"; if (msg.slot) state[msg.slot] = t.id; }
    }
    else if (msg.type === "pageTracks") {
      // the site's own tracks: these define the stream's timing, used to sync fetched subtitles
      reply(state.tracks.filter((t) => t.source === "page").map((t) => ({ lang: t.lang, source: t.label,
        cues: t.cues.map((c) => ({ start: c.start, end: c.end, text: c.text })) })));
      return false;
    }
    reply({ ok: true });
    return false;
  });

  function guessTitle() {
    const title = (document.querySelector("meta[property='og:title']") || {}).content || document.title || "";
    const m = title.match(/^(.*?)(?:\s*[-–|:]\s*)?(?:S(\d+)\s*)?(?:E|Ep(?:isode)?\.?\s*|第)\s*(\d+)/i);
    if (m) return { title: m[1].replace(/\s*(Watch|on Crunchyroll|Netflix).*$/i, "").trim(), season: m[2] || "", episode: m[3] };
    return { title: title.split(/[|–-]/)[0].trim(), season: "", episode: "" };
  }

  setInterval(() => { pickVideo(); scanTextTracks(); }, 2000);
  requestAnimationFrame(frame);
})();
