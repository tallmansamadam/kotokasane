const $ = (id) => document.getElementById(id);
let tabId = null;
let st = null;
let loadSlot = "tl";

function toTab(msg) {
  return new Promise((resolve) => chrome.tabs.sendMessage(tabId, msg, (r) => {
    void chrome.runtime.lastError; // no listener in this tab: content script not injected
    resolve(r);
  }));
}
const server = (path, body) => new Promise((resolve) =>
  chrome.runtime.sendMessage({ type: "server", path, body }, (r) => resolve(r || {})));

async function refresh() {
  st = await toTab({ type: "getState" });
  if (!st || !st.hasVideo) { $("novideo").hidden = false; $("main").hidden = true; return; }
  $("novideo").hidden = true;
  $("main").hidden = false;
  for (const slot of ["tl", "nl"]) {
    const sel = $(slot);
    sel.innerHTML = `<option value="">(none)</option>` + st.tracks.map((t) =>
      `<option value="${t.id}">${t.lang || "?"} · ${t.label.slice(0, 34)} (${t.n})</option>`).join("");
    sel.value = st[slot] || "";
  }
  $("otl").textContent = st.offsets.tl;
  $("onl").textContent = st.offsets.nl;
  for (const k of ["show", "furigana", "match", "speak", "pauseOnHover", "autoPause", "hideSite"]) $(k).checked = !!st.opts[k];
  $("nativeMode").value = st.opts.nativeMode;
  if (!$("title").value) { $("title").value = st.guess.title || ""; $("episode").value = st.guess.episode || ""; }
}

async function init() {
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  tabId = tab.id;
  const s = await server("/status");
  $("server").textContent = s.ok ? "app connected" : "app offline";
  $("server").className = "pill " + (s.ok ? "ok" : "off");
  await refresh();
}

for (const slot of ["tl", "nl"]) {
  $(slot).addEventListener("change", (e) => toTab({ type: "assign", slot, id: Number(e.target.value) || null }));
}
for (const k of ["show", "furigana", "match", "speak", "pauseOnHover", "autoPause", "hideSite"]) {
  $(k).addEventListener("change", (e) => toTab({ type: "opts", opts: { [k]: e.target.checked } }));
}
$("nativeMode").addEventListener("change", (e) => toTab({ type: "opts", opts: { nativeMode: e.target.value } }));
document.querySelectorAll("[data-o]").forEach((b) => b.addEventListener("click", async () => {
  const [slot, d] = b.dataset.o.split(":");
  await toTab({ type: "offset", slot, delta: Number(d) });
  refresh();
}));

$("loadTl").onclick = () => { loadSlot = "tl"; $("file").click(); };
$("loadNl").onclick = () => { loadSlot = "nl"; $("file").click(); };
$("file").addEventListener("change", async (e) => {
  const f = e.target.files[0];
  if (!f) return;
  const buf = await f.arrayBuffer();
  let text = new TextDecoder("utf-8").decode(buf);
  if (text.includes("�")) text = new TextDecoder("shift_jis").decode(buf); // old Japanese files
  await toTab({ type: "addText", text, name: f.name, slot: loadSlot, lang: loadSlot === "tl" ? "ja" : "" });
  e.target.value = "";
  refresh();
});

$("find").onclick = async () => {
  const status = $("findStatus");
  status.textContent = "Searching…";
  const tracks = (await toTab({ type: "pageTracks" })) || [];
  const start = await server("/fetch", { title: $("title").value, episode: $("episode").value, tracks });
  if (!start.job) { status.textContent = start.error || "Kotokasane app not running"; return; }
  for (let i = 0; i < 600; i++) {
    await new Promise((r) => setTimeout(r, 1000));
    const j = await server("/job?id=" + start.job);
    if (j.state === "running") { status.textContent = (j.log || []).slice(-1)[0] || "Working…"; continue; }
    if (j.state !== "done") { status.textContent = "Failed: " + (j.error || j.state); return; }
    const res = j.result;
    for (const [lang, t] of Object.entries(res.tracks)) {
      await toTab({ type: "addCues", cues: t.cues, name: t.source, lang, source: "kotokasane",
        slot: lang === "ja" ? "tl" : "nl" });
    }
    status.textContent = Object.entries(res.sync).map(([k, v]) => `${k}: ${v}`).join(" · ") || "No subtitles found";
    if (res.pending && res.pending.length) status.textContent += " · waiting for a manual translation (see the app)";
    refresh();
    return;
  }
};

init();
