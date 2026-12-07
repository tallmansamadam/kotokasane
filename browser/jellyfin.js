// Kotokasane inside Jellyfin's player. The Jellyfin plugin serves this file followed by content.js, in one scope:
// this part provides what content.js needs (`chrome` storage/messages, the video) and adds the 言 button.
// Works on a browser's <video> and on Jellyfin Desktop, where mpv draws the picture behind the page.

const style = document.createElement("style");
style.textContent = KOTOKASANE_CSS;
document.head.appendChild(style);
document.documentElement.dataset.kotokasane = "jellyfin"; // the browser extension stands down here

// ----------------------------------------------------------------------------------- server

const jf = {
  get: (path) => ApiClient.ajax({ type: "GET", url: ApiClient.getUrl("Kotokasane/" + path), dataType: "json" }),
  post: (path, body) => ApiClient.ajax({ type: "POST", url: ApiClient.getUrl("Kotokasane/" + path), data: JSON.stringify(body || {}),
    contentType: "application/json", dataType: "json" }),
  api: (name, body) => jf.post("Api/" + name, body).catch(() => ({ error: "Kotokasane not reachable" })),
};

// ------------------------------------------------------------------------- mpv (Jellyfin Desktop)

const mpv = {
  player: null, active: false, paused: true, pos: 0, at: 0, rate: 1, item: "", loads: 0,
  subtitle: -1, hiding: false, // the subtitle Jellyfin asked for, and whether we are keeping it off
  hook() {
    const p = window.api && window.api.player;
    if (!p || !p.positionUpdate || mpv.player === p) return;
    mpv.player = p;
    const { load, setSubtitleStream, setPlaybackRate, seekTo } = p;
    const stamp = (ms) => { mpv.pos = ms; mpv.at = performance.now(); };
    p.positionUpdate.connect((ms) => stamp(Number(ms)));
    p.playing.connect(() => { mpv.active = true; mpv.paused = false; mpv.at = performance.now(); });
    p.paused.connect(() => { stamp(mpv.now()); mpv.paused = true; });
    for (const s of ["stopped", "finished", "canceled", "error"]) p[s].connect(() => { mpv.active = false; mpv.paused = true; });
    p.load = (url, options, data, audio, subtitle, ...rest) => {
      mpv.item = ((String(url).match(/\/videos\/([0-9a-f-]{32,36})/i) || [])[1] || "").replace(/-/g, "").toLowerCase();
      mpv.loads++;
      mpv.subtitle = subtitle === undefined ? -1 : subtitle;
      mpv.hiding = false;
      return load.call(p, url, options, data, audio, subtitle, ...rest);
    };
    p.setSubtitleStream = (s) => { mpv.subtitle = s; return setSubtitleStream.call(p, mpv.hiding ? -1 : s); };
    p.setPlaybackRate = (r) => { stamp(mpv.now()); mpv.rate = r / 1000; return setPlaybackRate.call(p, r); };
    p.seekTo = (ms) => { stamp(ms); return seekTo.call(p, ms); };
    mpv.hideSubtitles = (on) => {
      if (mpv.hiding === on) return;
      mpv.hiding = on;
      setSubtitleStream.call(p, on ? -1 : mpv.subtitle);
    };
  },
  // between position updates, keep counting; not for long, in case mpv is buffering
  now: () => mpv.pos + (mpv.paused ? 0 : Math.min(performance.now() - mpv.at, 400) * mpv.rate),
};

// the parts of an HTMLVideoElement content.js uses
const mpvVideo = {
  textTracks: [],
  get isConnected() { return mpv.active && !!playerBox(); },
  get paused() { return mpv.paused; },
  get playbackRate() { return mpv.rate; },
  get currentTime() { return mpv.now() / 1000; },
  set currentTime(s) { mpv.player.seekTo(Math.round(s * 1000)); },
  play() { mpv.player.play(); },
  pause() { mpv.player.pause(); },
  getBoundingClientRect: () => ({ left: 0, top: 0, right: innerWidth, bottom: innerHeight, width: innerWidth, height: innerHeight }),
};

const playerBox = () => document.querySelector(".videoPlayerContainer");
function currentVideo() {
  if (!playerBox()) return null;
  return mpv.player ? (mpv.active ? mpvVideo : null) : document.querySelector(".videoPlayerContainer video");
}

// ------------------------------------------------------------------------ what content.js sees

let overlay = null; // content.js's message listener
let opts = {};
const KEY = "kotokasane-jellyfin";
try { opts = JSON.parse(localStorage.getItem(KEY)) || {}; } catch (e) { opts = {}; }
if (opts.show === undefined && matchMedia("(pointer: coarse)").matches) opts.show = false; // phones: off until switched on

const chrome = {
  storage: { local: {
    get: (keys, done) => done({ [keys[0]]: opts }),
    set: (o) => { opts = Object.values(o)[0]; localStorage.setItem(KEY, JSON.stringify(opts)); changed(); },
  } },
  runtime: {
    sendMessage: (m, reply) => { jf.api(m.path.replace(/^\//, "").split("?")[0], m.body || {}).then(reply); },
    onMessage: { addListener: (fn) => { overlay = fn; } },
  },
};
const tell = (msg) => { let r; if (overlay) overlay(msg, null, (x) => { r = x; }); return r; };

const KotokasaneHost = {
  video: currentVideo,
  say: (text) => jf.api("say", { text }),
  card: (what, w, cue, en) => jf.api("session_card", { what, itemId: now.item, jp: w.jp, index: w.index, start: cue.start, end: cue.end,
    sentence: cue.text, en, mt: !!cue.mt }),
  // always clear of the player's controls: they appear whenever the mouse moves, and words must not jump away from it
  bottom: () => {
    const c = document.querySelector(".videoOsdBottom .osdControls");
    const r = c && c.getBoundingClientRect();
    if (r && r.height && r.bottom <= innerHeight + 1) controls = innerHeight - r.top + 10;  // remembered while they're hidden
    return controls;
  },
};
let controls = 125;

// --------------------------------------------------------------------------- following playback

const now = { item: "", ready: false, seen: "", since: 0, asked: "", busy: false, japanese: null };
const shown = () => opts.show !== false;

function reset() {
  now.item = now.asked = "";
  now.ready = false;
  now.since = performance.now();
  tell({ type: "clear" });
  status("");
  hideNative(false);
}

function hideNative(on) {
  if (mpv.player) mpv.hideSubtitles(on);
  document.documentElement.classList.toggle("ds-hide-native", on);
}

function changed() { // the overlay was switched on or off (button or Alt+J)
  hideNative(shown() && now.ready);
  if (!shown()) status("");
  paintButton();
}

async function follow() {
  mpv.hook();
  const v = currentVideo();
  if (!v || !window.ApiClient) {
    if (now.seen) { now.seen = ""; reset(); }
    return;
  }
  addButton();
  const seen = mpv.player ? "mpv" + mpv.loads : v.currentSrc || v.src;
  if (seen !== now.seen) { now.previous = now.item; now.seen = seen; reset(); }
  if (!shown() || now.ready || now.busy) return;
  now.busy = true;
  try { await load(seen); } catch (e) { /* server restarting: try again on the next tick */ } finally { now.busy = false; }
}

async function load(seen, asked = false) {
  const n = await jf.get("Now");
  // right after switching episodes the server may still name the last one
  const wrong = mpv.player && mpv.item ? n.itemId !== mpv.item && n.source !== mpv.item : n.itemId === now.previous;
  if (!n.playing || (wrong && performance.now() - now.since < 5000) || seen !== now.seen) return;
  if (now.asked === n.itemId && !asked) return; // already told: nothing for this one
  now.item = n.itemId;
  const stale = () => seen !== now.seen;
  const at = () => Math.round((currentVideo() || { currentTime: 0 }).currentTime * 1000);
  const want = { itemId: n.itemId, build: n.japanese != null || (asked && n.unlabelled), at: at() };
  let r = await jf.api("session_load", want);
  while (r.state === "building" && !stale()) {
    const j = await jf.api("job", { id: r.job });
    if (j.state === "running") {
      status("Making Japanese subtitles… " + ((j.log || []).slice(-1)[0] || "").replace(/\s+/g, " ").slice(0, 90));
      await new Promise((ok) => setTimeout(ok, 1500));
      continue;
    }
    r = j.state === "done" ? await jf.api("session_load", { ...want, build: false, at: at() }) : { error: j.error || "stopped" };
  }
  if (stale()) return;
  status("");
  if (r.error === "not playing") return;
  if (r.state !== "ready" || !r.tl.length) {
    now.asked = n.itemId;
    if (asked || want.build) status(r.error ? "Kotokasane: " + r.error : want.build ? "No Japanese subtitles could be made for this one" : "No Japanese audio in this video", 5000);
    return;
  }
  tell({ type: "clear" });
  tell({ type: "addCues", cues: r.tl, name: "Japanese", lang: "ja", slot: "tl", quiet: true });
  tell({ type: "addCues", cues: r.nl, name: "English", lang: "en", slot: "nl", quiet: true });
  now.ready = true;
  hideNative(shown());
  if (n.japanese != null && n.audio !== n.japanese && now.switched !== n.itemId) {
    now.switched = n.itemId; // once: switching back to the dub afterwards is respected
    await jf.post("JapaneseAudio").catch(() => {});
  }
}

// ------------------------------------------------------------------------------ button and options

let pill = null, pillTimer = null;
function status(text, ms = 0) {
  if (!pill) {
    pill = document.createElement("div");
    pill.id = "kotokasane-status";
    document.documentElement.appendChild(pill);
  }
  clearTimeout(pillTimer);
  pill.textContent = text;
  pill.classList.toggle("ds-on", !!text);
  if (ms) pillTimer = setTimeout(() => status(""), ms);
}

function addButton() {
  const subtitles = document.querySelector(".videoOsdBottom .btnSubtitles");
  if (!subtitles || subtitles.parentNode.querySelector(".ds-toggle")) return;
  const make = (cls, text, title, click) => {
    const b = document.createElement("button");
    b.type = "button";
    b.className = "paper-icon-button-light autoSize " + cls;
    b.title = title;
    b.textContent = text;
    b.addEventListener("click", (e) => { e.stopPropagation(); click(b); });
    subtitles.parentNode.insertBefore(b, subtitles);
  };
  make("ds-toggle", "言", "Japanese study subtitles on/off (Alt+J)", () => {
    const on = !shown();
    tell({ type: "opts", opts: { show: on } });
    if (on && !now.ready && !now.busy) { now.busy = true; load(now.seen, true).catch(() => {}).finally(() => { now.busy = false; }); }
  });
  make("ds-options", "▾", "Study subtitle options", options);
  paintButton();
}

function paintButton() {
  for (const b of document.querySelectorAll(".ds-toggle")) b.classList.toggle("ds-on", shown());
  for (const b of document.querySelectorAll(".ds-options")) b.style.visibility = shown() ? "" : "hidden";
}

function options(button) {
  const open = document.querySelector(".ds-panel");
  if (open) { open.remove(); return; }
  const s = tell({ type: "getState" });
  if (!s) return;
  const panel = document.createElement("div");
  panel.className = "ds-panel";
  const check = (k, text, key = "") => `<label><input type="checkbox" data-k="${k}" ${s.opts[k] ? "checked" : ""}> ${text}<kbd>${key}</kbd></label>`;
  panel.innerHTML = check("furigana", "Furigana", "Alt+F") + check("match", "Match colours with the English", "Alt+M") +
    check("speak", "Pronounce words on hover", "Alt+K") + check("pauseOnHover", "Pause while on a word") + check("autoPause", "Pause after each line", "Alt+P") +
    `<label>English<select>${[["show", "always"], ["hover", "on hover"], ["hide", "hidden"]].map(([v, t]) =>
      `<option value="${v}" ${s.opts.nativeMode === v ? "selected" : ""}>${t}</option>`).join("")}</select><kbd>Alt+E</kbd></label>` +
    `<div class="ds-keys">Alt+, previous line · Alt+. next line · Alt+R replay line<br>Alt+[ ] shift Japanese · Alt+Shift+[ ] shift English</div>`;
  panel.addEventListener("change", (e) => {
    const k = e.target.dataset.k;
    tell({ type: "opts", opts: k ? { [k]: e.target.checked } : { nativeMode: e.target.value } });
  });
  for (const ev of ["click", "mousedown", "pointerdown", "dblclick", "keydown"]) panel.addEventListener(ev, (e) => e.stopPropagation());
  document.documentElement.appendChild(panel);
  const r = button.getBoundingClientRect();
  panel.style.right = Math.max(8, innerWidth - r.right - 60) + "px";
  panel.style.bottom = innerHeight - r.top + 10 + "px";
  const close = (e) => {
    if (panel.contains(e.target) || button.contains(e.target)) return;
    panel.remove();
    window.removeEventListener("pointerdown", close, true);
  };
  window.addEventListener("pointerdown", close, true);
}

(async () => { // administrators only: the overlay reads and writes the study cards
  for (;;) {
    try {
      if (window.ApiClient && ApiClient.getCurrentUserId() && (await ApiClient.getCurrentUser()).Policy.IsAdministrator) break;
    } catch (e) { /* not signed in yet */ }
    mpv.hook(); // see the first load even if it comes early
    await new Promise((ok) => setTimeout(ok, 1500));
  }
  setInterval(follow, 400);
})();
