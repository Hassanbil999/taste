chrome.storage.sync.get(["server", "token"], (v) => {
  document.getElementById("server").value = v.server || "";
  document.getElementById("token").value = v.token || "";
});
document.getElementById("save").onclick = () => {
  chrome.storage.sync.set({ server: document.getElementById("server").value.trim(),
                            token: document.getElementById("token").value.trim() },
    () => { document.getElementById("ok").textContent = "Saved ✓"; });
};
