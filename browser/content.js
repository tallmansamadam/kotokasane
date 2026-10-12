// DualSub overlay: shows a Japanese and an English track over the page's main <video>, in sync with
// video.currentTime (frame-accurate via requestVideoFrameCallback where available).
(() => {
  if (window.__dualsubContent) return;
  window.__dualsubContent = true;

  const state = {
    tracks: [],          // {id, label, lang, cues, source}
    tl: null, nl: null,  // assigned track ids
    offsets: { tl: 0, nl: 0 },
    opts: { show: true, furigana: true, nativeMode: "show", hideSite: false, pauseOnHover: true, autoPause: false },
    server: false,
  };
  let video = null;
  let overlay, tlBox, nlBox, toast;
  let lastKey = "";
  let mediaTimeMs = 0, mediaTimeAt = 0;
  let pausedFor = null;
  const analyzeCache = new Map();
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
  server("/status").then((r) => { state.server = !!(r && r.ok); });

  // ------------------------------------------------------------------------------ tracks

  function addTrack(cues, label, url, lang) {
    if (!cues || cues.length < 3) return null;
    lang = lang || DualSubParse.detectLang(cues, url);
    const sig = cues.length + ":" + cues[0].start + ":" + cues[cues.length - 1].end + ":" + lang;
    if (state.tracks.some((t) => t.sig === sig)) return null;
    const t = { id: nextId++, label: label || url || "track", lang, cues, sig, source: url ? "page" : "file" };
    state.tracks.push(t);
    if (lang === "ja" && state.tl == null) state.tl = t.id;
    else if (lang && lang !== "ja" && state.nl == null && (lang === "en" || !state.tracks.some((x) => x.lang === "en"))) state.nl = t.id;
    showToast(`Subtitles found: ${label || lang} (${cues.length} lines)`);
    lastKey = "";
    return t;
  }

  window.addEventListener("message", (e) => {
    const d = e.data;
    if (!d || d.__dualsub !== "captured") return;
    try {
      const cues = DualSubParse.parse(d.text);
      const name = decodeURIComponent((d.url.split("?")[0].split("/").pop() || "subtitles")).slice(0, 60);
      addTrack(cues, name, d.url);
    } catch (err) { /* not subtitles after all */ }
  });

  function scanTextTracks() {
    if (!video) return;
    for (const tt of video.textTracks || []) {
      if (tt.mode === "disabled") tt.mode = "hidden"; // loads cues without showing them
      if (!tt.cues || tt.cues.length < 3 || tt.__dualsubTaken) continue;
      const cues = [...tt.cues].map((c) => ({ start: Math.round(c.startTime * 1000), end: Math.round(c.endTime * 1000),
        text: (c.text || "").replace(/<[^>]+>/g, ""), kind: "dialogue" })).filter((c) => c.text);
      if (addTrack(cues, tt.label || tt.language || "text track", "", (tt.language || "").slice(0, 2))) tt.__dualsubTaken = true;
    }
  }

  const byId = (id) => state.tracks.find((t) => t.id === id) || null;

  // ------------------------------------------------------------------------------- video

  function pickVideo() {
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
    overlay.id = "dualsub-overlay";
    tlBox = document.createElement("div");
    tlBox.className = "ds-tl";
    nlBox = document.createElement("div");
    nlBox.className = "ds-nl";
    overlay.append(tlBox, nlBox);
    overlay.addEventListener("mouseenter", () => {
      if (state.opts.pauseOnHover && video && !video.paused) { video.pause(); overlay.__pausedByHover = true; }
      if (state.opts.nativeMode === "hover") nlBox.classList.add("ds-reveal");
    });
    overlay.addEventListener("mouseleave", () => {
      if (overlay.__pausedByHover && video && !document.querySelector(".ds-popup")) video.play();
      overlay.__pausedByHover = false;
      nlBox.classList.remove("ds-reveal");
    });
    document.documentElement.appendChild(overlay);
    toast = document.createElement("div");
    toast.id = "dualsub-toast";
    document.documentElement.appendChild(toast);
  }

  function placeOverlay() {
    const fs = document.fullscreenElement || document.webkitFullscreenElement;
    const host = fs && fs !== video ? fs : document.documentElement;
    if (overlay.parentNode !== host) host.appendChild(overlay);
    const r = video.getBoundingClientRect();
    overlay.style.left = r.left + "px";
    overlay.style.width = r.width + "px";
    overlay.style.bottom = (window.innerHeight - r.bottom + r.height * 0.06) + "px";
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

  function renderTl(cues) {
    tlBox.innerHTML = "";
    for (const c of cues) {
      const line = document.createElement("div");
      line.className = "ds-line" + (c.mt ? " ds-mt" : "");
      line.textContent = c.text;
      tlBox.appendChild(line);
      if (state.server && (state.opts.furigana || true)) decorate(line, c);
    }
  }

  async function decorate(line, cue) {
    let words = analyzeCache.get(cue.text);
    if (!words) {
      const r = await server("/analyze", { lines: [cue.text.replace(/\n/g, " ")] });
      if (!r || !r.lines) return;
      words = r.lines[0];
      analyzeCache.set(cue.text, words);
    }
    if (!line.isConnected) return;
    line.innerHTML = "";
    for (const w of words) {
      const span = document.createElement("span");
      span.className = "ds-word" + (w.content ? ` ds-${w.status}` : "");
      span.innerHTML = w.furigana.map(([t, r]) =>
        r && state.opts.furigana ? `<ruby>${escapeHtml(t)}<rt>${escapeHtml(r)}</rt></ruby>` : escapeHtml(t)).join("");
      if (w.content) span.addEventListener("click", (e) => { e.stopPropagation(); lookup(w, cue, span); });
      line.appendChild(span);
    }
  }

  async function lookup(w, cue, anchor) {
    document.querySelectorAll(".ds-popup").forEach((p) => p.remove());
    if (video && !video.paused) video.pause();
    const r = await server("/lookup", { lemma: w.lemma, reading: w.lemma_reading });
    const pop = document.createElement("div");
    pop.className = "ds-popup";
    const entries = (r && r.entries) || [];
    const head = entries[0];
    pop.innerHTML = `<div class="ds-h"><b>${escapeHtml(w.lemma)}</b> 【${escapeHtml(head ? head.reading : w.lemma_reading)}】</div>` +
      (entries.length ? entries.map((e, k) => (k ? `<div class="ds-alt">${escapeHtml(e.headword)}【${escapeHtml(e.reading)}】</div>` : "") +
        e.senses.slice(0, 4).map((s, i) => `<div class="ds-s">${i + 1}. ${escapeHtml(s.gloss.slice(0, 4).join("; "))} <i>${escapeHtml((s.pos || []).slice(0, 2).join(", "))}</i></div>`).join("")).join("")
        : `<div class="ds-s">${escapeHtml((r && r.error) || "No entry")}</div>`) +
      `<div class="ds-btns"><button data-s="known">Known</button><button data-s="learning">Learning</button>` +
      `<button data-s="ignored">Ignore</button><button data-mine="1" ${cue.mt ? "disabled title='machine translated line'" : ""}>＋ Card</button></div>`;
    pop.addEventListener("click", async (e) => {
      e.stopPropagation();
      const b = e.target.closest("button");
      if (!b) return;
      if (b.dataset.s) {
        await server("/word", { lemma: w.lemma, status: b.dataset.s });
        analyzeCache.clear(); lastKey = "";
        pop.remove();
      } else if (b.dataset.mine) {
        const native = active(byId(state.nl), cue.start + state.offsets.tl + 1, state.offsets.nl).map((c) => c.text).join(" ");
        await server("/mine", { lemma: w.lemma, reading: head ? head.reading : w.lemma_reading,
          meaning: head ? head.senses.slice(0, 2).map((s) => s.gloss.slice(0, 3).join("; ")).join(" / ") : "",
          sentence: cue.text.replace(/\n/g, " "), sentence_native: native, url: location.href, time: cue.start, mt: !!cue.mt });
        b.textContent = "Added ✓";
      }
    });
    document.documentElement.appendChild(pop);
    const a = anchor.getBoundingClientRect();
    pop.style.left = Math.max(8, Math.min(window.innerWidth - 400, a.left)) + "px";
    pop.style.top = Math.max(8, a.top - pop.offsetHeight - 10) + "px";
    setTimeout(() => document.addEventListener("click", function close(ev) {
      if (!pop.contains(ev.target)) { pop.remove(); document.removeEventListener("click", close); }
    }), 0);
  }

  function renderNl(cues) {
    nlBox.textContent = cues.map((c) => c.text.replace(/\n/g, " ")).join("\n");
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
    const key = tl.map((c) => c.start).join(",") + "|" + nl.map((c) => c.start).join(",") + "|" + state.opts.nativeMode + state.opts.furigana;
    if (key !== lastKey) {
      // auto-pause: the Japanese line we were showing just ended
      if (state.opts.autoPause && !video.paused && lastTl && lastTl !== pausedFor && !tl.includes(lastTl)) {
        pausedFor = lastTl;
        video.pause();
        return;
      }
      lastKey = key;
      lastTl = tl[tl.length - 1] || lastTl;
      if (!(video.paused && !tl.length)) renderTl(tl); // keep the last line on screen while paused
      if (!(video.paused && !nl.length)) renderNl(nl);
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
    else if (k === "KeyF") { state.opts.furigana = !state.opts.furigana; analyzeCache.clear(); }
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
    let style = document.getElementById("dualsub-hide-site");
    if (!state.opts.hideSite) { if (style) style.remove(); return; }
    if (!style) {
      style = document.createElement("style");
      style.id = "dualsub-hide-site";
      document.documentElement.appendChild(style);
    }
    style.textContent = SITE_SUB_SELECTORS.join(",") + "{visibility:hidden !important}" +
      "video::cue{color:transparent !important;background:transparent !important}";
  }

  // ------------------------------------------------------------------------- popup messages

  chrome.runtime.onMessage.addListener((msg, sender, reply) => {
    pickVideo();
    const hasVideo = !!video;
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
    else if (msg.type === "opts") { Object.assign(state.opts, msg.opts); saveOpts(); applySiteHiding(); analyzeCache.clear(); lastKey = ""; }
    else if (msg.type === "offset") { state.offsets[msg.slot] += msg.delta; lastKey = ""; }
    else if (msg.type === "addText") {
      const t = addTrack(DualSubParse.parse(msg.text), msg.name, "", msg.lang);
      if (t && msg.slot) state[msg.slot] = t.id;
      reply({ ok: !!t });
      return false;
    }
    else if (msg.type === "addCues") {
      const t = addTrack(msg.cues, msg.name, "", msg.lang);
      if (t) { t.source = msg.source || "dualsub"; if (msg.slot) state[msg.slot] = t.id; }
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
