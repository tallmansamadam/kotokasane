// Relays requests to the Kotokasane companion server on 127.0.0.1 (content scripts can't reach it
// directly because of the page's CORS rules; the extension's own origin is allowed by the server).
const DEFAULT_PORT = 47321;

async function port() {
  const r = await chrome.storage.local.get(["port"]);
  return r.port || DEFAULT_PORT;
}

chrome.runtime.onMessage.addListener((msg, sender, reply) => {
  if (msg.type !== "server") return false;
  (async () => {
    try {
      const resp = await fetch(`http://127.0.0.1:${await port()}${msg.path}`, {
        method: msg.body ? "POST" : "GET",
        headers: { "Content-Type": "application/json" },
        body: msg.body ? JSON.stringify(msg.body) : undefined,
      });
      reply(await resp.json());
    } catch (e) {
      reply({ error: "Kotokasane app not running (start it, or run: python -m kotokasane serve)" });
    }
  })();
  return true; // async reply
});
