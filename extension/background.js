// Taste extension: sends what you like to your Taste agent on a Fly.io Sprite.
chrome.runtime.onInstalled.addListener(() => {
  chrome.contextMenus.create({ id: "taste", title: "Add to Taste", contexts: ["page", "selection", "image", "link"] });
  chrome.runtime.openOptionsPage();
});

const SKIP = /^(chrome|chrome-extension|edge|about|devtools|view-source):/;

// A small toast drawn inside the page (shadow DOM, so the page's CSS can't touch it).
function pageToast(message, kind) {
  const ID = "taste-toast-host";
  let host = document.getElementById(ID);
  if (!host) {
    host = document.createElement("div");
    host.id = ID;
    host.style.cssText = "all:initial;position:fixed;z-index:2147483647;right:20px;bottom:20px;";
    const root = host.attachShadow({ mode: "open" });
    root.innerHTML = `<style>
      .t{font:14px/1.45 system-ui,-apple-system,"Segoe UI",sans-serif;display:flex;gap:12px;align-items:flex-start;max-width:340px;
         padding:14px 16px;border-radius:16px;background:#1f1d1a;color:#f6f1ea;box-shadow:0 12px 40px #0000004d;
         transform:translateY(16px);opacity:0;transition:transform .35s cubic-bezier(.2,.7,.2,1),opacity .35s}
      .t.on{transform:none;opacity:1}
      .dot{flex:none;width:10px;height:10px;margin-top:6px;border-radius:50%;background:#d39a5e}
      .saving .dot{animation:p 1.2s ease-in-out infinite} .ok .dot{background:#8fbf98} .err .dot{background:#e08b76}
      b{display:block;font-weight:600;margin-bottom:2px}
      @keyframes p{50%{opacity:.35}}
      @media (prefers-reduced-motion:reduce){.t{transition:none}.saving .dot{animation:none}}
    </style><div class="t"><span class="dot"></span><div><b>Taste</b><span class="m"></span></div></div>`;
    document.documentElement.appendChild(host);
  }
  const t = host.shadowRoot.querySelector(".t");
  t.className = "t " + kind;
  t.querySelector(".m").textContent = message;
  requestAnimationFrame(() => t.classList.add("on"));
  clearTimeout(window.__tasteToastTimer);
  if (kind !== "saving") window.__tasteToastTimer = setTimeout(() => { t.classList.remove("on"); setTimeout(() => host.remove(), 400); }, 3800);
}

async function toast(tab, message, kind) {
  try {
    await chrome.scripting.executeScript({ target: { tabId: tab.id }, func: pageToast, args: [message, kind] });
  } catch (e) {        // pages we can't draw on: fall back to a system notification
    if (kind !== "saving") chrome.notifications.create({ type: "basic", iconUrl: "icon.png", title: "Taste", message: message.slice(0, 200) });
  }
}

async function send(tab, extra) {
  const url = extra.url || tab.url || "";
  if (SKIP.test(url)) return;                      // never save browser or extension pages
  const { server, token } = await chrome.storage.sync.get(["server", "token"]);
  if (!server) { chrome.runtime.openOptionsPage(); return; }
  let picked = { text: "", image: "" };
  try {
    const [r] = await chrome.scripting.executeScript({
      target: { tabId: tab.id },
      func: () => ({ text: String(window.getSelection() || ""),
                     image: (document.querySelector('meta[property="og:image"]') || {}).content || "" })
    });
    picked = r.result;
  } catch (e) {}
  const body = { url, title: tab.title, text: extra.text || picked.text, image: extra.image || picked.image };
  toast(tab, "Saving…", "saving");
  try {
    const res = await fetch(server.replace(/\/$/, "") + "/save", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Taste-Token": token || "" },
      body: JSON.stringify(body)
    });
    const j = await res.json().catch(() => ({}));
    if (res.status === 401) toast(tab, "Taste doesn't recognise your token. Check the extension settings.", "err");
    else if (!j.ok) toast(tab, j.error || "Taste couldn't save that one.", "err");
    else if (j.ignored) toast(tab, "Taste skips browser pages.", "ok");
    else toast(tab, "Saved. Taste is studying it now.", "ok");
  } catch (e) { toast(tab, "Couldn't reach Taste. Is your Sprite running?", "err"); }
}

chrome.commands.onCommand.addListener(async (cmd) => {
  if (cmd !== "save-to-taste") return;
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  if (tab) send(tab, {});
});
chrome.contextMenus.onClicked.addListener((info, tab) =>
  send(tab, { text: info.selectionText, image: info.srcUrl, url: info.linkUrl ? info.linkUrl : undefined }));
chrome.action.onClicked.addListener((tab) => send(tab, {}));
