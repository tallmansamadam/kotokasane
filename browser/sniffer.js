// Runs in the page itself (MAIN world) at document_start: watches fetch/XHR for subtitle files the
// site's own player downloads (WebVTT, TTML/DFXP, ASS, SRT, YouTube timedtext) and hands their text
// to content.js. Nothing is sent anywhere else.
(() => {
  if (window.__kotokasaneSniffer) return;
  window.__kotokasaneSniffer = true;

  const URL_HINT = /\.(vtt|webvtt|srt|ass|ssa|ttml|dfxp|ttml2)(\?|$)|timedtext|subtitle|caption|\/subs?\/|texttrack/i;
  const TYPE_HINT = /text\/vtt|ttml|dfxp|x-subrip|text\/x-ssa|text\/plain/i;
  const BODY_HINT = /^\s*(WEBVTT|\[Script Info\]|<\?xml[^>]*>\s*<tt|<tt[\s>]|<timedtext|\{"wireMagic"|\{\s*"events"|1\s*\r?\n\d{1,2}:\d{2}:\d{2}[,.]\d{3}\s*-->)/;
  const MAX = 3_000_000;

  function post(url, text) {
    if (!text || text.length > MAX || !BODY_HINT.test(text.slice(0, 400))) return;
    window.postMessage({ __kotokasane: "captured", url: String(url), text }, "*");
  }

  const origFetch = window.fetch;
  window.fetch = async function (input, init) {
    const resp = await origFetch.apply(this, arguments);
    try {
      const url = typeof input === "string" ? input : (input && input.url) || "";
      const type = resp.headers.get("content-type") || "";
      if (URL_HINT.test(url) || TYPE_HINT.test(type)) {
        resp.clone().text().then((t) => post(url, t)).catch(() => {});
      }
    } catch (e) { /* never break the site */ }
    return resp;
  };

  const origOpen = XMLHttpRequest.prototype.open;
  const origSend = XMLHttpRequest.prototype.send;
  XMLHttpRequest.prototype.open = function (method, url) {
    this.__kotokasaneUrl = url;
    return origOpen.apply(this, arguments);
  };
  XMLHttpRequest.prototype.send = function () {
    this.addEventListener("load", () => {
      try {
        const url = String(this.__kotokasaneUrl || "");
        const type = this.getResponseHeader("content-type") || "";
        if (!(URL_HINT.test(url) || TYPE_HINT.test(type))) return;
        if (this.responseType === "" || this.responseType === "text") post(url, this.responseText);
        else if (this.responseType === "json" && this.response) post(url, JSON.stringify(this.response));
        else if (this.responseType === "arraybuffer" && this.response)
          post(url, new TextDecoder("utf-8").decode(this.response));
      } catch (e) { /* ignore */ }
    });
    return origSend.apply(this, arguments);
  };
})();
