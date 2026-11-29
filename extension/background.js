// Taste extension: sends what you like to your Taste agent on a Fly.io Sprite.
chrome.runtime.onInstalled.addListener(() => {
  chrome.contextMenus.create({ id: "taste", title: "Add to Taste", contexts: ["page", "selection", "image", "link"] });
  chrome.runtime.openOptionsPage();
});

async function send(tab, extra) {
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
  const url = extra.url || tab.url || "";
  if (/^(chrome|chrome-extension|edge|about|devtools):/.test(url)) { toast("Taste skips browser pages."); return; }
  const body = { url, title: tab.title,
                 text: extra.text || picked.text, image: extra.image || picked.image };
  toast("Saving to Taste...");
  try {
    const res = await fetch(server.replace(/\/$/, "") + "/save", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Taste-Token": token || "" },
      body: JSON.stringify(body)
    });
    const j = await res.json();
    toast(!j.ok ? "Error: " + j.error : j.ignored ? "Taste skips browser pages."
                                   : "Saved. Taste is studying it in the background.");
  } catch (e) { toast("Could not reach Taste: " + e); }
}

function toast(msg) {
  chrome.notifications.create({ type: "basic", iconUrl: "icon.png", title: "Taste", message: msg.slice(0, 200) });
}

chrome.commands.onCommand.addListener(async (cmd) => {
  if (cmd !== "save-to-taste") return;
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  send(tab, {});
});
chrome.contextMenus.onClicked.addListener((info, tab) =>
  send(tab, { text: info.selectionText, image: info.srcUrl, url: info.linkUrl ? info.linkUrl : undefined }));
chrome.action.onClicked.addListener((tab) => send(tab, {}));
