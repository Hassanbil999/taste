// Taste portrait page: renders /api/state and stays live via server-sent events.
const $ = (s) => document.querySelector(s);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const reduceMotion = matchMedia("(prefers-reduced-motion: reduce)");
const SECTIONS = { Visual: "Look, colour, form", Ideas: "Topics and beliefs", Sound: "Music and audio",
  Words: "Tone and writing", Things: "Objects, tools, products", People: "Who you admire" };
const HINTS = { Visual: "Save an image or a design you love.", Ideas: "Save an essay or an article.", Sound: "Save a song or an album.",
  Words: "Select a passage you love and save it.", Things: "Save a product or a tool.", People: "Save someone you admire." };

// ---- token: remembered after the first visit (?token=...)
let TOKEN = "";
try {
  const u = new URL(location.href);
  const t = u.searchParams.get("token");
  if (t) { localStorage.setItem("taste-token", t); u.searchParams.delete("token"); history.replaceState(null, "", u.pathname + u.search + u.hash); }
  TOKEN = localStorage.getItem("taste-token") || "";
} catch (e) { TOKEN = new URLSearchParams(location.search).get("token") || ""; }
function setToken(t) { TOKEN = t; try { localStorage.setItem("taste-token", t); } catch (e) {} }

async function api(path, body) {
  const r = await fetch(path, { method: body === undefined ? "GET" : "POST",
    headers: { "Content-Type": "application/json", "X-Taste-Token": TOKEN },
    body: body === undefined ? undefined : JSON.stringify(body) });
  let j = {};
  try { j = await r.json(); } catch (e) {}
  if (r.status === 401) { showLock(); throw new Error(j.error || "Taste needs your token."); }
  if (!r.ok) throw new Error(j.error || "Taste hit a snag. Try again in a moment.");
  return j;
}

function toast(t) {
  const el = $("#toast"); el.textContent = t; el.classList.add("show");
  clearTimeout(toast.t); toast.t = setTimeout(() => el.classList.remove("show"), 3200);
}
function ago(ts) {
  if (!ts) return "";
  const s = Math.max(1, Date.now() / 1000 - ts);
  if (s < 60) return "just now";
  if (s < 3600) return Math.round(s / 60) + " min ago";
  if (s < 86400) return Math.round(s / 3600) + " h ago";
  return Math.round(s / 86400) + " days ago";
}
function hashKey(s) { let h = 0; for (const c of String(s)) h = (h * 31 + c.charCodeAt(0)) | 0; return "k" + (h >>> 0).toString(36); }

let state = null, first = true, seen = new Set(), numbers = {}, lookup = {};

function chips(evidence) {
  return (evidence || []).map((id) => {
    const it = lookup[id];
    if (!it) return "";
    if (it._type === "save") return `<a class="ev" href="#s-${esc(id)}" data-jump="${esc(id)}" title="${esc(it.title || it.url)}">${numbers[id]}</a>`;
    if (it._type === "memory") return `<span class="ev mem" title="You told Taste: ${esc(it.text)}${it.why ? " (" + esc(it.why) + ")" : ""}">you said</span>`;
    if (it._type === "feed") return `<a class="ev mem" href="${esc(it.url)}" target="_blank" rel="noopener" title="${esc(it.title)}">${it.status === "disliked" ? "passed on" : "liked"}</a>`;
    if (it._type === "note") return `<span class="ev mem" title="${esc(it.text)}">noticed</span>`;
    return "";
  }).join("");
}
const claim = (c, tag = "p", cls = "claim") => `<${tag} class="${cls}" data-k="${hashKey(c.text)}">${esc(c.text)}${chips(c.evidence)}</${tag}>`;

function render() {
  const d = state, p = d.profile;
  lookup = {}; numbers = {};
  const items = d.items || [];
  [...items].reverse().forEach((it, i) => { numbers[it.id] = i + 1; lookup[it.id] = { ...it, _type: "save" }; });
  (d.memory || []).forEach((m) => (lookup[m.id] = { ...m, _type: "memory" }));
  (d.feed || []).forEach((f) => (lookup[f.id] = { ...f, _type: "feed" }));
  (d.notes || []).forEach((n) => (lookup[n.id] = { ...n, _type: "note" }));

  // summary (cross-fades when it changes)
  const sum = $("#summary");
  const text = p.summary || (items.length ? "Taste is studying your first saves. Your portrait appears here in a moment."
    : "Nothing saved yet. Press Ctrl+Shift+S on anything you love, anywhere online, and Taste starts drawing your portrait.");
  if (sum.textContent !== text) {
    if (first || reduceMotion.matches) sum.textContent = text;
    else { sum.classList.add("fade"); setTimeout(() => { sum.textContent = text; sum.classList.remove("fade"); }, 350); }
  }
  sum.classList.toggle("empty", !p.summary);
  $("#updated").textContent = p.updated ? `A portrait of your taste · version ${p.version} · updated ${ago(p.updated)}` : "A portrait of your taste";

  $("#palette").innerHTML = (p.palette || []).map((c) =>
    `<a class="sw" data-k="${hashKey(c.hex)}" href="${c.evidence && c.evidence[0] ? "#s-" + esc(c.evidence[0]) : "#"}" title="${esc(c.hex)}">
      <span style="background:${esc(c.hex)}"></span><b>${esc(c.name || c.hex)}</b>${esc(c.hex)}</a>`).join("");
  $("#words").innerHTML = (d.words || []).map((w) => `<span class="word" data-k="${hashKey("w" + w)}">${esc(w)}</span>`).join("");

  $("#portrait").hidden = !p.summary;
  $("#patterns").innerHTML = (p.patterns || []).map((c) => claim(c, "p", "pattern")).join("") || `<p class="none">Patterns show up after a few saves.</p>`;
  $("#sections").innerHTML = Object.entries(SECTIONS).map(([name, sub]) => {
    const cs = (p.sections || {})[name] || [];
    return cs.length
      ? `<div class="sec"><h3>${name}</h3>${cs.map((c) => claim(c)).join("")}</div>`
      : `<div class="sec empty"><h3>${name}</h3><p>${esc(sub)}. ${esc(HINTS[name])}</p></div>`;
  }).join("");
  $("#dislikes").innerHTML = (p.dislikes || []).map((c) => claim(c)).join("") || `<p class="none">Nothing yet. Pass on a find, or tell Taste what you can't stand.</p>`;
  $("#shifts").innerHTML = (p.shifts || []).map((c) => claim(c, "li", "")).join("") || `<li class="none">Your taste's story over time appears as you keep saving.</li>`;

  // discovery feed
  const feed = d.feed || [];
  $("#feed").innerHTML = feed.length ? feed.map((f) => `
    <article class="find ${esc(f.status)}" data-k="${esc(f.id)}">
      ${f.image ? `<img src="${esc(f.image)}" alt="" loading="lazy" onerror="this.remove()">` : ""}
      <div class="body"><span class="tag">${esc(f.type)} · ${ago(f.time)}</span>
        <a class="t" href="${esc(f.url)}" target="_blank" rel="noopener">${esc(f.title)}</a>
        <p>${esc(f.why)}</p>
        <div class="acts"><button class="like" data-fb="like" data-id="${esc(f.id)}" aria-pressed="${f.status === "liked"}">Yes, more</button>
        <button class="dislike" data-fb="dislike" data-id="${esc(f.id)}" aria-pressed="${f.status === "disliked"}">Not me</button></div>
      </div></article>`).join("")
    : `<p class="none">Every few hours Taste goes looking for things that fit you: five a day, across different kinds. They'll appear here.</p>`;

  // saves
  $("#count").textContent = items.length ? `(${items.length})` : "";
  $("#saves").innerHTML = items.map((it) => {
    const st = it.status || "done";
    const img = it.image ? `<img src="${esc(it.image)}" alt="" loading="lazy" onerror="this.remove()">` : "";
    const dots = (it.colors || []).map((c) => `<i style="background:${esc(c)}"></i>`).join("");
    return `<article class="save ${st === "pending" ? "studying" : st}" id="s-${esc(it.id)}" data-k="${esc(it.id)}-${esc(st)}">
      ${st === "pending" ? `<span class="badge">studying…</span>` : `<span class="n">${numbers[it.id]}</span>`}
      ${img}<a class="t" href="${esc(it.url || "#")}" target="_blank" rel="noopener">${esc(it.title || it.url || "A passage you saved")}</a>
      <p>${esc(st === "pending" ? (it.text ? "“" + it.text.slice(0, 120) + "”" : "Reading it now…") : it.summary)}</p>
      ${dots ? `<div class="dots">${dots}</div>` : ""}
      ${st !== "pending" ? `<button class="rm" data-rm="${esc(it.id)}">remove</button>` : ""}</article>`;
  }).join("") || `<p class="none">Your saves will collect here.</p>`;

  // agent info + status
  const a = d.agent || {};
  $("#agentInfo").textContent = a.last_run ? `Taste's agent last ran ${ago(a.last_run)}; next run in about ${Math.max(0, Math.round((a.next_run - Date.now() / 1000) / 3600))} h.` : "Taste's agent starts on its own once you've saved a few things.";
  renderStatus(d.status);

  // animate only what's new since the last render
  const now = new Set();
  document.querySelectorAll("[data-k]").forEach((el) => {
    now.add(el.dataset.k);
    if (!first && !seen.has(el.dataset.k)) el.classList.add("enter");
  });
  seen = now; first = false;
}

let live = false;
function renderStatus(s) {
  s = s || {};
  const el = $("#status"), label = el.querySelector("span");
  let t = live ? "live" : "reconnecting…", busy = false;
  if (s.studying) { t = `studying ${s.studying} save${s.studying > 1 ? "s" : ""}…`; busy = true; }
  else if (s.rebuilding) { t = "updating your portrait…"; busy = true; }
  else if (s.agent) { t = "out looking for you…"; busy = true; }
  else if (s.problem) t = s.problem;
  label.textContent = t;
  el.classList.toggle("busy", busy); el.classList.toggle("live", live && !busy);
  $("#runAgent").disabled = !!s.agent;
  const typing = $("#typing");
  if (typing) typing.hidden = !s.chatting;
}

async function refresh() {
  try { state = await api("/api/state"); render(); } catch (e) { console.warn(e); }
}
let refreshT;
const soon = () => { clearTimeout(refreshT); refreshT = setTimeout(refresh, 250); };

// ---- live updates
function connect() {
  const es = new EventSource("/events");
  es.addEventListener("hello", () => { live = true; refresh(); });
  ["profile", "item", "feed", "reset"].forEach((ev) => es.addEventListener(ev, soon));
  es.addEventListener("status", (e) => { try { if (state) { state.status = { ...state.status, ...JSON.parse(e.data) }; renderStatus(state.status); } } catch (x) {} soon(); });
  es.addEventListener("chat", () => { if (chatLoaded) loadChat(); });
  es.onerror = () => { live = false; renderStatus(state && state.status); };
}

// ---- interactions
document.addEventListener("click", async (e) => {
  const fb = e.target.closest("[data-fb]");
  if (fb) {
    const f = (state.feed || []).find((x) => x.id === fb.dataset.id);
    const verdict = f && f.status === (fb.dataset.fb === "like" ? "liked" : "disliked") ? "clear" : fb.dataset.fb;
    try { await api("/api/feedback", { id: fb.dataset.id, verdict }); toast(verdict === "like" ? "Noted. More like this." : verdict === "dislike" ? "Noted. Taste will steer away." : "Cleared."); }
    catch (x) { toast(x.message); }
    return;
  }
  const jump = e.target.closest("[data-jump]");
  if (jump) {
    const el = document.getElementById("s-" + jump.dataset.jump);
    if (el) { el.classList.add("flash"); setTimeout(() => el.classList.remove("flash"), 1600); }
  }
  const rm = e.target.closest("[data-rm]");
  if (rm) {
    if (rm.dataset.armed) { try { await api("/api/items/delete", { id: rm.dataset.rm }); toast("Removed."); } catch (x) { toast(x.message); } }
    else { rm.dataset.armed = "1"; rm.textContent = "remove? click again"; setTimeout(() => { delete rm.dataset.armed; rm.textContent = "remove"; }, 3000); }
  }
});
$("#runAgent").onclick = async () => { try { const j = await api("/api/agent/run", {}); toast(j.already ? "Taste is already out looking." : "Taste is going out to look for you."); } catch (x) { toast(x.message); } };
$("#clearBtn").onclick = async (e) => {
  const b = e.currentTarget;
  if (!b.classList.contains("armed")) {
    b.classList.add("armed"); b.textContent = "Click again to wipe everything";
    setTimeout(() => { b.classList.remove("armed"); b.textContent = "Clear everything"; }, 4000); return;
  }
  try { await api("/api/clear", { confirm: true }); toast("Wiped. A backup was kept on the server."); } catch (x) { toast(x.message); }
  b.classList.remove("armed"); b.textContent = "Clear everything";
};
function showLock() { $("#lock").hidden = false; }
$("#tokenForm").onsubmit = (e) => { e.preventDefault(); setToken($("#tokenIn").value.trim()); $("#lock").hidden = true; toast("Unlocked. Taste will remember you here."); if (chatOpen) loadChat(); };
if (!TOKEN) showLock();

// ---- chat
let chatOpen = false, chatLoaded = false, chatStarted = false;
function openChat(open) {
  chatOpen = open; $("#chat").classList.toggle("open", open); $("#chat").setAttribute("aria-hidden", String(!open));
  if (open) { loadChat(); setTimeout(() => $("#chatIn").focus(), 300); }
}
$("#chatBtn").onclick = () => openChat(!chatOpen);
$("#chatClose").onclick = () => openChat(false);
document.addEventListener("keydown", (e) => { if (e.key === "Escape" && chatOpen) openChat(false); });
async function loadChat() {
  try {
    const c = await api("/api/chat");
    chatLoaded = true;
    const box = $("#msgs");
    const known = new Set([...box.querySelectorAll(".msg")].map((m) => m.dataset.id));
    box.innerHTML = c.messages.map((m) => `<div class="msg ${m.role === "you" ? "you" : "taste"} ${esc(m.kind)}" data-id="${esc(m.id)}" style="${known.has(m.id) ? "animation:none" : ""}">${esc(m.text)}</div>`).join("")
      + `<div id="typing" class="typing" ${state && state.status && state.status.chatting ? "" : "hidden"}>Taste is thinking…</div>`;
    box.scrollTop = box.scrollHeight;
    if (!c.messages.length && !chatStarted) { chatStarted = true; await api("/api/chat/start", {}); box.innerHTML = `<div class="typing">Taste is thinking of a few questions…</div>`; }
  } catch (x) { $("#msgs").innerHTML = `<div class="typing">${esc(x.message)}</div>`; }
}
$("#chatForm").onsubmit = async (e) => {
  e.preventDefault();
  const t = $("#chatIn").value.trim(); if (!t) return;
  $("#chatIn").value = "";
  try { await api("/api/chat", { text: t }); } catch (x) { toast(x.message); $("#chatIn").value = t; }
};

// ---- start
connect();
refresh().then(() => {
  let greeted = false;
  try { greeted = localStorage.getItem("taste-greeted") === "1"; localStorage.setItem("taste-greeted", "1"); } catch (e) {}
  if (!greeted && TOKEN) setTimeout(() => openChat(true), 1200);   // first visit: Taste asks its questions
});
setInterval(() => { if (!live) refresh(); }, 15000);               // fallback if events are blocked
setInterval(() => { if (state) $("#updated").textContent = state.profile.updated ? `A portrait of your taste · version ${state.profile.version} · updated ${ago(state.profile.updated)}` : "A portrait of your taste"; }, 60000);
