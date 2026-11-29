#!/usr/bin/env python3
"""
Taste - a personal agent that learns your taste.
Runs on a Fly.io Sprite. Python standard library only (nothing to install).

  python3 taste.py            -> starts the agent on port 8080
  python3 taste.py check      -> shows which Sprites connectors it can see

Endpoints
  GET  /                 live taste profile page
  POST /save             {url, title, text, image}  (sent by the Chrome extension)
  POST /build            {ask}  -> builds a web page in your taste, returns {link}
  GET  /p/<id>           pages Taste built for you
  GET  /api/profile      profile as JSON (for Claude / MCP)
"""
import json, os, re, sys, time, html, uuid, base64, shutil, subprocess, threading, urllib.request, urllib.error
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, "data")
os.makedirs(os.path.join(DATA, "pages"), exist_ok=True)
DB = os.path.join(DATA, "taste.json")
TOKEN = os.environ.get("TASTE_TOKEN", "")          # secret shared with the extension
GATEWAY = "https://api.sprites.dev/v1/gateway"
FAKE = os.environ.get("TASTE_FAKE") == "1"         # offline testing
LOCK = threading.Lock()                            # guards read-modify-write of taste.json

# ---------------------------------------------------------------- storage
def load():
    if os.path.exists(DB):
        with open(DB, encoding="utf-8") as f:
            return json.load(f)
    return {"items": [], "profile": "Nothing saved yet. Press Ctrl+Shift+S on something you love.",
            "palette": [], "keywords": [], "pages": []}

def save_db(d):
    tmp = DB + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(d, f, indent=2, ensure_ascii=False)
    os.replace(tmp, DB)

# ---------------------------------------------------------------- connectors
def http(url, body=None, headers=None, method=None, timeout=60):
    h = {"Content-Type": "application/json", "User-Agent": "taste-agent"}
    h.update(headers or {})
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, headers=h, method=method or ("POST" if data else "GET"))
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            t = r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"{e.code} from {url}: {e.read().decode('utf-8','replace')[:400]}")
    try:
        return json.loads(t)
    except ValueError:
        return t

_connectors = None
def connectors():
    """{provider_name: gateway_base_url} for every connector this Sprite can use."""
    global _connectors
    if _connectors is not None:
        return _connectors
    out = {}
    try:
        info = http(f"{GATEWAY}/list", timeout=10)
        # be lenient about the exact response shape
        stack = [info]
        while stack:
            x = stack.pop()
            if isinstance(x, dict):
                if x.get("gateway_base_url"):
                    name = str(x.get("provider") or x.get("name") or x.get("slug") or x["gateway_base_url"]).lower()
                    out[name] = x["gateway_base_url"].rstrip("/")
                stack.extend(x.values())
            elif isinstance(x, list):
                stack.extend(x)
    except Exception as e:
        print("could not list connectors:", e)
    _connectors = out
    return out

def find(*names):
    for key, url in connectors().items():
        if any(n in key or n in url for n in names):
            return url
    return None

# ---------------------------------------------------------------- the model
MAX_IMAGE = 7 * 1024 * 1024
IMAGE_TYPES = ("image/png", "image/jpeg", "image/gif", "image/webp")

def sniff_mime(b):
    if b.startswith(b"\x89PNG"): return "image/png"
    if b.startswith(b"\xff\xd8"): return "image/jpeg"
    if b[:6] in (b"GIF87a", b"GIF89a"): return "image/gif"
    if b[:4] == b"RIFF" and b[8:12] == b"WEBP": return "image/webp"
    return None

def fetch_image(url):
    """Downloads an image for the model. Returns (mime_type, base64) or None.
    Skips anything over 7 MB or that is not png/jpeg/gif/webp."""
    if not url:
        return None
    try:
        if url.startswith("data:"):
            head, _, data = url.partition(",")
            raw = base64.b64decode(data) if ";base64" in head else urllib.request.unquote(data).encode()
        elif url.startswith(("http://", "https://")):
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (compatible; taste-agent/1.0)"})
            with urllib.request.urlopen(req, timeout=20) as r:
                if int(r.headers.get("Content-Length") or 0) > MAX_IMAGE:
                    print("image skipped (over 7 MB):", url); return None
                raw = r.read(MAX_IMAGE + 1)
        else:
            return None
        if len(raw) > MAX_IMAGE:
            print("image skipped (over 7 MB):", url); return None
        mime = sniff_mime(raw)            # trust the bytes, not the header
        if mime not in IMAGE_TYPES:
            print("image skipped (not png/jpeg/gif/webp):", url); return None
        return mime, base64.b64encode(raw).decode()
    except Exception as e:
        print("image download failed:", url, e)
        return None

def ask_claude_code(prompt, image=None, timeout=300):
    """Claude Code CLI, using your own Claude login. The message goes in as stream-json on
    stdin, so the image is a real base64 image block and long prompts survive any shell."""
    exe = shutil.which("claude")
    if not exe:
        raise RuntimeError("claude CLI not found on PATH")
    content = [{"type": "text", "text": prompt}]
    if image:
        content.insert(0, {"type": "image", "source": {"type": "base64", "media_type": image[0], "data": image[1]}})
    msg = json.dumps({"type": "user", "message": {"role": "user", "content": content}}) + "\n"
    cmd = [exe, "-p", "--input-format", "stream-json", "--output-format", "stream-json", "--verbose"]
    if os.environ.get("TASTE_CLAUDE_MODEL"):
        cmd += ["--model", os.environ["TASTE_CLAUDE_MODEL"]]
    # allow running even when Taste itself was started from inside a Claude Code session
    env = {k: v for k, v in os.environ.items() if k not in ("CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT")}
    r = subprocess.run(cmd, input=msg, capture_output=True, text=True, encoding="utf-8",
                       errors="replace", timeout=timeout, env=env, cwd=DATA)
    for line in reversed(r.stdout.splitlines()):
        try:
            j = json.loads(line)
        except ValueError:
            continue
        if j.get("type") == "result":
            if j.get("is_error") or not str(j.get("result", "")).strip():
                raise RuntimeError(f"{j.get('subtype')}: {str(j.get('result'))[:300]}")
            return j["result"]
    raise RuntimeError(f"exit {r.returncode}: {(r.stderr or r.stdout)[-300:]}")

def ask_gemini(url, prompt, image=None):
    """Gemini through the Sprites gateway. The image goes inline (base64), because
    the gateway does not forward the Files API."""
    parts = [{"text": prompt}]
    if image:
        parts.insert(0, {"inline_data": {"mime_type": image[0], "data": image[1]}})
    models = [m for m in [os.environ.get("TASTE_GEMINI_MODEL"), "gemini-3.8-flash", "gemini-3.8-flash-lite",
              "gemini-flash-latest", "gemini-flash-lite-latest", "gemini-3-flash", "gemini-3-flash-lite"] if m]
    errors, dead = [], set()
    for attempt in range(3):              # retry busy (503/429) models with backoff
        for model in models:
            if model in dead:
                continue
            try:
                r = http(url + f"/v1beta/models/{model}:generateContent",
                         {"contents": [{"role": "user", "parts": parts}]}, timeout=120)
                return "".join(p.get("text", "") for p in r["candidates"][0]["content"]["parts"])
            except Exception as e:
                msg = str(e)
                if not (msg.startswith("503") or msg.startswith("429") or "timed out" in msg):
                    dead.add(model)       # 404 etc: don't retry this name
                errors.append(f"gemini {model}: {msg[:120]}")
        if len(dead) == len(models):
            break
        time.sleep(3 * (attempt + 1))
    raise RuntimeError(" | ".join(errors[-3:]))

def ask_model(prompt, image_url=None):
    """Claude Code (the CLI on this machine or Sprite) is the model.
    Falls back to the Gemini connector through the Sprites gateway.
    If image_url is given, the image itself is downloaded and shown to the model."""
    if FAKE:
        return fake_model(prompt)
    image = fetch_image(image_url) if image_url else None
    if image:
        prompt += "\n\n(The image they selected is attached. Look at it closely.)"
        print(f"image attached: {image[0]}, {len(image[1]) * 3 // 4 // 1024} KB")
    elif image_url:
        prompt += f"\n\n(Image the user selected, could not be attached: {image_url})"
    errors = []
    try:
        return ask_claude_code(prompt, image)
    except Exception as e:
        errors.append(f"claude code: {e}")
        print("claude code failed, trying gemini:", e)
    url = find("gemini", "google", "generativelanguage")
    if url:
        try:
            return ask_gemini(url, prompt, image)
        except Exception as e:
            errors.append(f"gemini: {e}")
    else:
        errors.append("gemini: no connector found")
    raise RuntimeError("No model worked. " + " | ".join(errors))

def fake_model(prompt):
    if "Return ONLY a complete HTML" in prompt:
        return "<!doctype html><html><body style='background:#f4ede4;font-family:Georgia'><h1>Fake page</h1></body></html>"
    return json.dumps({"summary": "A calm, earthy design with lots of space.",
                       "keywords": ["minimal", "earthy", "serif"], "palette": ["#f4ede4", "#2f3e46", "#c9a227"],
                       "profile": "You like calm, warm, minimal things with serif type and earthy colors."})

def parse_json(text):
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        raise ValueError("model did not return JSON: " + text[:200])
    return json.loads(m.group(0))

# ---------------------------------------------------------------- reading pages
def read_page(url):
    """Apify (if connected) reads the page like a browser; otherwise a plain fetch."""
    if not url or FAKE:
        return ""
    apify = find("apify")
    if apify:
        try:
            r = http(apify + "/v2/acts/apify~website-content-crawler/run-sync-get-dataset-items",
                     {"startUrls": [{"url": url}], "maxCrawlPages": 1, "maxCrawlDepth": 0}, timeout=180)
            if isinstance(r, list) and r:
                return (r[0].get("markdown") or r[0].get("text") or "")[:6000]
        except Exception as e:
            print("apify failed, using plain fetch:", e)
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 taste-agent"})
        with urllib.request.urlopen(req, timeout=20) as r:
            raw = r.read(400000).decode("utf-8", "replace")
        raw = re.sub(r"(?is)<(script|style|svg).*?</\1>", " ", raw)
        return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", raw))[:6000]
    except Exception as e:
        return f"(could not read page: {e})"

# ---------------------------------------------------------------- memory (Pinecone, optional)
def remember_in_pinecone(item):
    """If a Pinecone connector is added, also store the item there for similarity search.
    Uses Pinecone integrated inference: set PINECONE_INDEX_HOST to an index created with
    an embedding model (field_map text). Silently skipped otherwise."""
    pc, host = find("pinecone"), os.environ.get("PINECONE_INDEX_HOST")
    if not (pc and host):
        return
    try:
        http(f"{pc}/records/namespaces/taste/upsert?host={host}",
             {"_id": item["id"], "text": item["summary"] + " " + " ".join(item["keywords"]), "url": item["url"]})
    except Exception as e:
        print("pinecone skipped:", e)

# ---------------------------------------------------------------- agent actions
def queue_item(payload):
    """Records the save instantly (status 'pending') and learns from it in a background thread."""
    item = {"id": uuid.uuid4().hex[:10], "time": int(time.time()), "url": payload.get("url", ""),
            "status": "pending", "title": str(payload.get("title", ""))[:200],
            "text": str(payload.get("text", ""))[:500], "image": payload.get("image", "") or "",
            "summary": "studying\u2026", "keywords": [], "palette": []}
    with LOCK:
        d = load()
        d["items"].insert(0, item)
        save_db(d)
    threading.Thread(target=learn_item, args=(item["id"], payload), daemon=True).start()
    return item

def learn_item(item_id, payload):
    try:
        url = payload.get("url", "")
        page = read_page(url)
        profile = load()["profile"]
        prompt = f"""You are Taste, an agent that learns one person's personal taste.
They just saved something they like.

URL: {url}
Title: {payload.get('title','')}
Text they selected: {str(payload.get('text',''))[:2000]}
Image they selected: {payload.get('image','')}
Page content (trimmed): {page[:4000]}

Their current taste profile:
{profile}

Return ONLY JSON with these keys:
"summary": one sentence on what they liked about THIS item (style, mood, ideas),
"keywords": 3-6 short style words,
"palette": 3-5 hex colors that fit this item,
"profile": the UPDATED taste profile, max 150 words, second person ("You like..."), specific and a bit witty, merging the old profile with this new evidence."""
        out = parse_json(ask_model(prompt, payload.get("image") or None))
        with LOCK:
            d = load()
            item = next((it for it in d["items"] if it["id"] == item_id), None)
            if item is None:
                return
            item.update(status="done", summary=str(out.get("summary", "")),
                        keywords=[str(k) for k in out.get("keywords", [])][:6],
                        palette=[str(c) for c in out.get("palette", [])][:5])
            d["profile"] = out.get("profile", d["profile"])
            counts = {}
            for it in d["items"]:
                for k in it["keywords"]:
                    counts[k.lower()] = counts.get(k.lower(), 0) + 1
            d["keywords"] = sorted(counts, key=counts.get, reverse=True)[:12]
            d["palette"] = list(dict.fromkeys(c for it in d["items"][:8] for c in it["palette"]))[:8]
            save_db(d)
        print("learned:", item_id, item["summary"])
        remember_in_pinecone(item)
    except Exception as e:
        print("save failed:", item_id, e)
        with LOCK:
            d = load()
            for it in d["items"]:
                if it["id"] == item_id:
                    it.update(status="error", summary=f"Could not learn from this: {e}"[:300])
            save_db(d)

def page_path(pid):
    return os.path.join(DATA, "pages", pid + ".html")

def write_page(pid, content):
    with open(page_path(pid), "w", encoding="utf-8") as f:
        f.write(content)

def status_page(title, msg, refresh=True):
    meta = '<meta http-equiv="refresh" content="3">' if refresh else ""
    return (f'<!doctype html><html><head><meta charset="utf-8">{meta}<title>Taste</title></head>'
            f'<body style="font-family:Georgia,serif;background:#faf7f2;color:#222;padding:12vh 8vw">'
            f'<h1>{html.escape(title)}</h1><p>{html.escape(msg)}</p></body></html>')

def queue_build(ask):
    """Returns the page link right away; the page fills itself in when the model is done."""
    pid = uuid.uuid4().hex[:8]
    write_page(pid, status_page("Building in your taste...", f"\u201c{ask}\u201d. This page refreshes itself."))
    with LOCK:
        d = load()
        d["pages"].insert(0, {"id": pid, "ask": ask, "time": int(time.time()), "status": "building"})
        save_db(d)
    threading.Thread(target=build_page, args=(pid, ask), daemon=True).start()
    return pid

def build_page(pid, ask):
    status = "done"
    try:
        d = load()
        examples = "\n".join(f"- {i['title']} ({i['url']}): {i['summary']}" for i in d["items"][:12]
                             if i.get("status", "done") == "done")
        prompt = f"""You are Taste. Build a single web page for this person, in THEIR taste.

What they asked for: {ask}

Their taste profile: {d['profile']}
Their favorite style words: {', '.join(d['keywords'])}
Their palette: {', '.join(d['palette'])}
Things they saved:
{examples}

Return ONLY a complete HTML document (inline CSS, no external JS, Google Fonts allowed).
Make it beautiful and clearly shaped by their taste. No explanations, no markdown fences."""
        out = ask_model(prompt)
        m = re.search(r"(?is)<!doctype html.*</html>|<html.*</html>", out)
        write_page(pid, m.group(0) if m else out)
        print("built page:", pid)
    except Exception as e:
        status = "error"
        print("build failed:", pid, e)
        write_page(pid, status_page("Taste could not build this page", str(e)[:500], refresh=False))
    with LOCK:
        d = load()
        for p in d["pages"]:
            if p["id"] == pid:
                p["status"] = status
        save_db(d)

# ---------------------------------------------------------------- profile page
def state_version(d):
    """Changes whenever an item or page is added or finishes, so the live page knows to reload."""
    return (f"{len(d['items'])}:" + "".join(i.get("status", "done")[0] for i in d["items"][:30]) +
            ":" + "".join(p.get("status", "done")[0] for p in d["pages"][:10]))

def profile_html():
    d = load()
    esc = html.escape
    sw = "".join(f'<span class="sw" style="background:{esc(c)}" title="{esc(c)}"></span>' for c in d["palette"])
    kw = "".join(f"<span class='kw'>{esc(k)}</span>" for k in d["keywords"])
    items = ""
    for it in d["items"][:30]:
        img = f"<img src='{esc(it['image'])}'>" if it.get("image") else ""
        dots = "".join(f"<i style='background:{esc(c)}'></i>" for c in it["palette"])
        st = it.get("status", "done")
        items += f"""<div class="card {esc(st)}">{'<span class="badge">studying&hellip;</span>' if st == 'pending' else ''}{img}<a href="{esc(it['url'])}" target="_blank">{esc(it['title'] or it['url'])}</a>
        <p>{esc(it['summary'])}</p><div class="dots">{dots}</div></div>"""
    pages = "".join(f"<li><a href='/p/{p['id']}' target='_blank'>{esc(p['ask'])}</a>"
                    f"{' <i>(building...)</i>' if p.get('status') == 'building' else ''}</li>" for p in d["pages"][:10])
    return f"""<!doctype html><html><head><meta charset="utf-8"><title>Taste</title>
<meta name="viewport" content="width=device-width,initial-scale=1">
<link href="https://fonts.googleapis.com/css2?family=Fraunces:wght@400;700&family=Inter:wght@400;600&display=swap" rel="stylesheet">
<style>
body{{margin:0;font-family:Inter,sans-serif;background:#faf7f2;color:#222}}
header{{padding:40px 6vw 10px}} h1{{font-family:Fraunces,serif;font-size:56px;margin:0}}
.sub{{color:#777}} main{{padding:0 6vw 60px}}
.profile{{font-family:Fraunces,serif;font-size:24px;line-height:1.45;max-width:780px;margin:24px 0}}
.sw{{display:inline-block;width:44px;height:44px;border-radius:50%;margin-right:8px;border:1px solid #0001}}
.kw{{display:inline-block;padding:6px 12px;border:1px solid #ccc;border-radius:99px;margin:4px;font-size:14px}}
.grid{{display:grid;grid-template-columns:repeat(auto-fill,minmax(240px,1fr));gap:16px;margin-top:24px}}
.card{{background:#fff;border-radius:14px;padding:16px;box-shadow:0 2px 10px #0000000d}}
.card img{{width:100%;border-radius:8px;max-height:180px;object-fit:cover}}
.card a{{font-weight:600;color:#222;text-decoration:none}} .card p{{color:#555;font-size:14px}}
.dots i{{display:inline-block;width:14px;height:14px;border-radius:50%;margin-right:4px}}
form{{margin:28px 0}} input{{width:min(520px,70vw);padding:12px;border-radius:10px;border:1px solid #ccc;font-size:16px}}
button{{padding:12px 18px;border-radius:10px;border:0;background:#222;color:#fff;font-size:16px;cursor:pointer}}
#status{{color:#777;margin-left:10px}}
.card.pending{{animation:pulse 1.6s ease-in-out infinite;border:1px dashed #c9b99a}}
.card.pending p{{font-style:italic;color:#998}} .card.error p{{color:#a33}}
.badge{{display:inline-block;font-size:12px;letter-spacing:.04em;padding:3px 9px;border-radius:99px;background:#222;color:#fff;margin-bottom:8px}}
@keyframes pulse{{50%{{opacity:.55}}}}
</style></head><body>
<header><h1>Taste</h1><div class="sub">{len(d['items'])} things saved &middot; your taste, owned by you</div></header>
<main>
<div class="profile">{esc(d['profile'])}</div>
<div>{sw}</div><div style="margin-top:12px">{kw}</div>
<form id="f"><input id="ask" placeholder="Build me a page in my taste... (e.g. a portfolio for my study app)">
<button>Build</button><span id="status"></span></form>
<ul>{pages}</ul>
<div class="grid">{items}</div>
</main>
<script>
document.getElementById('f').onsubmit=async e=>{{e.preventDefault();
 const s=document.getElementById('status'); s.textContent='building in your taste...';
 const r=await fetch('/build',{{method:'POST',headers:{{'Content-Type':'application/json','X-Taste-Token':new URLSearchParams(location.search).get('token')||''}},
   body:JSON.stringify({{ask:document.getElementById('ask').value}})}});
 const j=await r.json(); if(j.link){{s.innerHTML='building in the background: <a target=_blank href="'+j.link+'">'+j.link+'</a>'}} else s.textContent=j.error||'failed';}};
let v='{state_version(d)}';
setInterval(async()=>{{const j=await (await fetch('/api/profile')).json();
 if(j.version!==v && document.activeElement.id!=='ask') location.reload();}},3000);
</script></body></html>"""

# ---------------------------------------------------------------- web server
IGNORED_SCHEMES = ("chrome://", "chrome-extension://", "edge://", "about:", "devtools://")

class H(BaseHTTPRequestHandler):
    def _send(self, code, body, ctype="application/json"):
        b = body.encode("utf-8") if isinstance(body, str) else json.dumps(body).encode("utf-8")
        try:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(b)))
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Allow-Headers", "Content-Type, X-Taste-Token")
            self.end_headers()
            self.wfile.write(b)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass                          # the browser went away; the work carries on regardless

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, X-Taste-Token")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.end_headers()

    def do_GET(self):
        p = self.path.split("?")[0]
        if p == "/":
            return self._send(200, profile_html(), "text/html; charset=utf-8")
        if p == "/api/profile":
            d = load()
            return self._send(200, {"count": len(d["items"]), "version": state_version(d),
                                    "profile": d["profile"], "keywords": d["keywords"],
                                    "palette": d["palette"], "recent": d["items"][:10]})
        m = re.fullmatch(r"/p/([0-9a-f]{8})", p)
        if m and os.path.exists(page_path(m.group(1))):
            with open(page_path(m.group(1)), encoding="utf-8") as f:
                return self._send(200, f.read(), "text/html; charset=utf-8")
        self._send(404, {"error": "not found"})

    def do_POST(self):
        if TOKEN and self.headers.get("X-Taste-Token") != TOKEN:
            return self._send(401, {"error": "wrong or missing token"})
        try:
            n = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(n) or b"{}"
            try:
                raw = raw.decode("utf-8")
            except UnicodeDecodeError:     # some Windows clients send cp1252
                raw = raw.decode("cp1252", "replace")
            body = json.loads(raw)
            if self.path == "/save" and str(body.get("url", "")).startswith(IGNORED_SCHEMES):
                return self._send(200, {"ok": True, "ignored": True, "reason": "browser page, not saved"})
            if self.path == "/save":      # answers at once; learning runs in a background thread
                return self._send(202, {"ok": True, "queued": True, "item": queue_item(body)})
            if self.path == "/build":     # answers at once with the link; the page fills in when ready
                pid = queue_build(body.get("ask") or "a personal homepage")
                return self._send(202, {"ok": True, "queued": True, "link": f"/p/{pid}"})
            self._send(404, {"error": "not found"})
        except Exception as e:
            print("error:", e)
            self._send(500, {"error": str(e)})

    def log_message(self, fmt, *a):
        print(self.address_string(), fmt % a)

if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "check":
        print("Connectors this Sprite can use:")
        for k, v in connectors().items():
            print(f"  {k:20s} {v}")
        if not connectors():
            print("  (none found - add connectors in the Fly.io dashboard and allow this Sprite)")
        sys.exit()
    with LOCK:                            # jobs cut off by a restart would otherwise spin forever
        d = load()
        for it in d["items"]:
            if it.get("status") == "pending":
                it.update(status="error", summary="Interrupted by a restart. Save it again.")
        for pg in d["pages"]:
            if pg.get("status") == "building":
                pg["status"] = "error"
                write_page(pg["id"], status_page("Interrupted", "Taste restarted while building this. Ask again.", False))
        save_db(d)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
    port = int(os.environ.get("PORT", 8080))
    print(f"Taste is running on port {port}")
    ThreadingHTTPServer(("0.0.0.0", port), H).serve_forever()
