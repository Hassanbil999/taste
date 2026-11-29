#!/usr/bin/env python3
"""
Taste - an agent that keeps a living portrait of your taste.
Runs on a Fly.io Sprite. Python standard library only (nothing to install).

  python3 taste.py            -> starts the agent (port 8080, or $PORT)
  python3 taste.py check      -> shows which models / connectors it can use

You save things you like from anywhere (Chrome extension, Ctrl+Shift+S). Taste studies
each one (images, articles, text, videos, music, products, repos, people), keeps a
profile of who you are, and runs its own agent loop every few hours: it searches the
web for things that fit you, looks for contradictions and gaps, asks you questions and
refines the portrait. You can talk to it and correct it; it remembers why.

Model: Claude Code (the CLI, your own login) first, the Gemini connector as fallback.

Endpoints (POSTs need the header X-Taste-Token: $TASTE_TOKEN)
  GET  /                  the portrait (live, server-sent events)
  GET  /log               what the agent decided and why
  GET  /card, /card.svg   shareable profile card
  GET  /events            server-sent events
  GET  /api/state         everything the portrait page shows
  GET  /api/profile       the profile as JSON (for Claude or other agents)
  GET  /api/log           agent runs
  GET  /api/chat          chat history (token)
  POST /save              {url, title, text, image}
  POST /api/chat          {text}
  POST /api/chat/start    asks the first questions if the chat is empty
  POST /api/feedback      {id, verdict: like|dislike|clear}
  POST /api/agent/run     run the agent now
  POST /api/items/delete  {id}
  POST /api/clear         {confirm: true}  wipes everything (a backup is kept in data/)
"""
import base64, hashlib, hmac, html, json, os, queue, re, shutil, subprocess, sys, threading, time, uuid
import urllib.error, urllib.parse, urllib.request
from html.parser import HTMLParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))

def load_env(path):
    """Reads KEY=value lines from .env (never committed) without overriding the real environment."""
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    v = re.split(r"\s+#", v, maxsplit=1)[0].strip().strip("\"'")     # allow trailing comments
                    if v:
                        os.environ.setdefault(k.strip(), v)
    except FileNotFoundError:
        pass

load_env(os.path.join(HERE, ".env"))
WEB = os.path.join(HERE, "web")
DATA = os.environ.get("TASTE_DATA") or os.path.join(HERE, "data")
os.makedirs(DATA, exist_ok=True)
DB, CHAT, LOG = (os.path.join(DATA, n) for n in ("taste.json", "chat.json", "agent_log.json"))
TOKEN = os.environ.get("TASTE_TOKEN", "")
GATEWAY = "https://api.sprites.dev/v1/gateway"
FAKE = os.environ.get("TASTE_FAKE") == "1"
AGENT_HOURS = float(os.environ.get("TASTE_AGENT_HOURS", "3"))
FINDS_PER_DAY = 5
SECTIONS = ["Visual", "Ideas", "Sound", "Words", "Things", "People"]
KINDS = ["image", "article", "text", "link", "video", "music", "product", "repo", "person"]
AREAS = ["design", "music", "writing", "ideas", "things", "people"]
AREA_LABEL = {"design": "Visual / Design", "music": "Music", "writing": "Writing", "ideas": "Ideas",
              "things": "Things", "people": "People"}
SECTION_AREA = {"Visual": "design", "Sound": "music", "Words": "writing", "Ideas": "ideas", "Things": "things", "People": "people"}
KIND_AREAS = {"image": ["design"], "video": ["design"], "music": ["music"], "article": ["writing", "ideas"],
              "text": ["writing"], "product": ["things", "design"], "repo": ["things", "ideas"], "person": ["people"]}
TAG_ALIAS = {"visual": "design", "visual / design": "design", "visual/design": "design", "sound": "music",
             "audio": "music", "words": "writing", "products": "things", "shopping": "things", "objects": "things"}
CONTEXTS = {"design": {"label": "Design", "areas": ["design"], "purpose": "visual design work: layouts, posters, interfaces, brand"},
            "music": {"label": "Music", "areas": ["music"], "purpose": "music: what to listen to, playlists, what to make"},
            "writing": {"label": "Writing", "areas": ["writing", "ideas"], "purpose": "writing in my voice and on topics I care about"},
            "shopping": {"label": "Shopping", "areas": ["things", "design"], "purpose": "choosing things to buy: objects, tools, gifts"}}

def clean_tags(x):
    out = []
    for v in x if isinstance(x, list) else ([x] if x else []):
        t = TAG_ALIAS.get(str(v).strip().lower(), str(v).strip().lower())
        if t in AREAS and t not in out:
            out.append(t)
    return out

def cid(text):
    return hashlib.sha1(str(text).strip().encode("utf-8")).hexdigest()[:10]

UA = "Mozilla/5.0 (compatible; TasteAgent/2.0; +https://github.com/Hassanbil999/taste)"
HEX = re.compile(r"^#(?:[0-9a-fA-F]{6}|[0-9a-fA-F]{3})$")
LOCK = threading.RLock()          # every read-modify-write of data/*.json
MODEL_SLOTS = threading.Semaphore(2)

def now():
    return int(time.time())

def new_id(prefix=""):
    return prefix + uuid.uuid4().hex[:10 - len(prefix)]

def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)

# ================================================================ storage (never corrupt)
def read_json(path, default):
    for p in (path, path + ".bak"):
        try:
            with open(p, encoding="utf-8") as f:
                return json.load(f)
        except FileNotFoundError:
            continue
        except Exception as e:
            log(f"could not read {os.path.basename(p)} ({e}); trying the backup")
    return default() if callable(default) else default

def write_json(path, data):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=1, ensure_ascii=False)
        f.flush()
        os.fsync(f.fileno())
    json.load(open(tmp, encoding="utf-8"))          # proves the new file parses before we swap it in
    if os.path.exists(path):
        shutil.copyfile(path, path + ".bak")
    os.replace(tmp, path)

def empty_profile():
    return {"summary": "", "sections": {s: [] for s in SECTIONS}, "palette": [], "patterns": [],
            "dislikes": [], "shifts": [], "updated": 0, "version": 0}

def empty_state():
    return {"items": [], "profile": empty_profile(), "history": [], "feed": [], "memory": [],
            "notes": [], "agent": {"last_run": 0}, "claim_tags": {}, "exports": []}

def load():
    d = read_json(DB, empty_state)
    if not isinstance(d, dict) or not isinstance(d.get("profile"), dict) or "sections" not in d.get("profile", {}):
        old = d if isinstance(d, dict) else {}
        d = empty_state()
        d["items"] = [i for i in old.get("items", []) if isinstance(i, dict) and i.get("id")]
    for k, v in empty_state().items():
        d.setdefault(k, v)
    for k, v in empty_profile().items():
        d["profile"].setdefault(k, v)
    for s in SECTIONS:
        d["profile"]["sections"].setdefault(s, [])
    return d

def save_db(d):
    write_json(DB, d)

def load_chat():
    c = read_json(CHAT, lambda: {"messages": []})
    return c if isinstance(c, dict) and isinstance(c.get("messages"), list) else {"messages": []}

def load_log():
    l = read_json(LOG, lambda: {"runs": []})
    return l if isinstance(l, dict) and isinstance(l.get("runs"), list) else {"runs": []}

# ================================================================ live updates (server-sent events)
CLIENTS, CLIENTS_LOCK = set(), threading.Lock()
STATUS = {"rebuilding": False, "agent": False, "chatting": False, "model": "", "problem": ""}

def broadcast(event, data=None):
    msg = f"event: {event}\ndata: {json.dumps(data or {})}\n\n"
    with CLIENTS_LOCK:
        for q in list(CLIENTS):
            q.put(msg)

def set_status(**kw):
    STATUS.update(kw)
    broadcast("status", STATUS)

# ================================================================ http helpers
def http(url, body=None, headers=None, method=None, timeout=60):
    h = {"Content-Type": "application/json", "User-Agent": UA}
    h.update(headers or {})
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, headers=h, method=method or ("POST" if data else "GET"))
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            t = r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"{e.code} from {url.split('?')[0]}: {e.read().decode('utf-8', 'replace')[:300]}")
    try:
        return json.loads(t)
    except ValueError:
        return t

def fetch(url, limit=800_000, timeout=20):
    """GET a URL like a browser. Returns (final_url, content_type, bytes)."""
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "*/*", "Accept-Language": "en"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.geturl(), r.headers.get("Content-Type", ""), r.read(limit + 1)

_connectors = None
def connectors():
    """{provider: gateway_base_url} for every Sprites connector this machine may use."""
    global _connectors
    if _connectors is not None:
        return _connectors
    out = {}
    try:
        stack = [http(f"{GATEWAY}/list", timeout=10)]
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
        log("no Sprites connectors here:", str(e)[:120])
    _connectors = out
    return out

def find(*names):
    for key, url in connectors().items():
        if any(n in key or n in url for n in names):
            return url
    return None

# ================================================================ images
MAX_IMAGE = 7 * 1024 * 1024
def sniff_mime(b):
    if b.startswith(b"\x89PNG"): return "image/png"
    if b.startswith(b"\xff\xd8"): return "image/jpeg"
    if b[:6] in (b"GIF87a", b"GIF89a"): return "image/gif"
    if b[:4] == b"RIFF" and b[8:12] == b"WEBP": return "image/webp"
    return None

def fetch_image(url):
    """(mime_type, base64) for png/jpeg/gif/webp up to 7 MB, else None."""
    if not url:
        return None
    try:
        if url.startswith("data:"):
            head, _, data = url.partition(",")
            raw = base64.b64decode(data) if ";base64" in head else urllib.parse.unquote_to_bytes(data)
        elif url.startswith(("http://", "https://")):
            _, _, raw = fetch(url, limit=MAX_IMAGE, timeout=25)
        else:
            return None
        if len(raw) > MAX_IMAGE:
            log("image skipped (over 7 MB):", url[:100]); return None
        mime = sniff_mime(raw)
        if not mime:
            log("image skipped (not png/jpeg/gif/webp):", url[:100]); return None
        return mime, base64.b64encode(raw).decode()
    except Exception as e:
        log("image download failed:", url[:100], str(e)[:100])
        return None

# ================================================================ the model: Claude Code, then Gemini
class ModelUnavailable(RuntimeError):
    pass

CLAUDE = {"off_until": 0, "why": ""}
SYSTEM = ("You are Taste, an agent that keeps a deep, honest portrait of one person's taste. "
          "Answer exactly in the format asked. Never use tools unless told to.")

def claude_cli(prompt, image=None, tools="", timeout=300):
    exe = shutil.which("claude")
    if not exe:
        raise RuntimeError("claude CLI not installed")
    content = [{"type": "text", "text": prompt}]
    if image:
        content.insert(0, {"type": "image", "source": {"type": "base64", "media_type": image[0], "data": image[1]}})
    msg = json.dumps({"type": "user", "message": {"role": "user", "content": content}}) + "\n"
    cmd = [exe, "-p", "--input-format", "stream-json", "--output-format", "stream-json", "--verbose",
           "--system-prompt", SYSTEM, "--tools", tools]
    if tools:
        cmd += ["--allowedTools", tools]
    if os.environ.get("TASTE_CLAUDE_MODEL"):
        cmd += ["--model", os.environ["TASTE_CLAUDE_MODEL"]]
    env = {k: v for k, v in os.environ.items() if k not in ("CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT")}
    r = subprocess.run(cmd, input=msg, capture_output=True, text=True, encoding="utf-8", errors="replace",
                       timeout=timeout, env=env, cwd=DATA)
    for line in reversed(r.stdout.splitlines()):
        try:
            j = json.loads(line)
        except ValueError:
            continue
        if j.get("type") == "result":
            res = str(j.get("result") or "")
            if j.get("is_error") or not res.strip() or "Not logged in" in res:
                raise RuntimeError(res[:300] or str(j.get("subtype")))
            return res
    raise RuntimeError(f"exit {r.returncode}: {(r.stderr or r.stdout)[-300:]}")

def ask_claude(prompt, image=None, tools="", timeout=300):
    if time.time() < CLAUDE["off_until"]:
        raise RuntimeError("resting: " + CLAUDE["why"])
    try:
        return claude_cli(prompt, image, tools, timeout)
    except Exception as e:
        msg = str(e)
        if "logged in" in msg.lower() or "login" in msg.lower() or "not installed" in msg:
            CLAUDE.update(off_until=time.time() + 300, why=msg[:120])   # don't retry every call
        raise

GEMINI = {"models": [m for m in [os.environ.get("TASTE_GEMINI_MODEL"), "gemini-3.8-flash", "gemini-flash-latest",
                                 "gemini-3.8-flash-lite", "gemini-flash-lite-latest", "gemini-2.5-flash"] if m],
          "good": None, "dead": set()}

def gemini(body, timeout=120):
    """POST generateContent, trying models in order. Retries busy (503/429 rate) models with backoff."""
    url = find("gemini", "google", "generativelanguage")
    if not url:
        raise RuntimeError("no Gemini connector")
    order = ([GEMINI["good"]] if GEMINI["good"] else []) + [m for m in GEMINI["models"] if m != GEMINI["good"]]
    order = [m for m in order if m not in GEMINI["dead"]]
    errors, skip = [], set()
    for attempt in range(3):
        for model in order:
            if model in skip:
                continue
            try:
                r = http(url + f"/v1beta/models/{model}:generateContent", body, timeout=timeout)
                GEMINI["good"] = model
                return r["candidates"][0]
            except Exception as e:
                msg = str(e)
                if msg.startswith("404"):
                    GEMINI["dead"].add(model); skip.add(model)
                elif "quota" in msg.lower() or not (msg.startswith(("503", "429", "500")) or "timed out" in msg):
                    skip.add(model)
                errors.append(f"{model}: {msg[:90]}")
        if len(skip) >= len(order):
            break
        time.sleep(3 * (attempt + 1))
    raise RuntimeError("; ".join(errors[-3:]) or "no Gemini model left")

def ask_gemini(prompt, image=None, json_mode=False):
    parts = [{"text": prompt}]
    if image:
        parts.insert(0, {"inline_data": {"mime_type": image[0], "data": image[1]}})
    body = {"systemInstruction": {"parts": [{"text": SYSTEM}]}, "contents": [{"role": "user", "parts": parts}]}
    if json_mode:
        body["generationConfig"] = {"responseMimeType": "application/json"}
    c = gemini(body)
    return "".join(p.get("text", "") for p in c.get("content", {}).get("parts", []))

def ask_model(prompt, image_url=None, json_mode=False):
    """Claude Code first, Gemini connector second. Raises ModelUnavailable with a calm message."""
    if FAKE:
        return fake_model(prompt)
    image = fetch_image(image_url) if image_url else None
    if image:
        prompt += "\n\n(The image is attached. Look at it closely.)"
    elif image_url:
        prompt += f"\n\n(There was an image here that could not be attached: {image_url})"
    errors = []
    with MODEL_SLOTS:
        try:
            out = ask_claude(prompt, image)
            STATUS.update(model="Claude Code", problem="")
            return out
        except Exception as e:
            errors.append(f"Claude Code: {str(e)[:160]}")
        try:
            out = ask_gemini(prompt, image, json_mode)
            STATUS.update(model="Gemini", problem="")
            return out
        except Exception as e:
            errors.append(f"Gemini: {str(e)[:160]}")
    STATUS["problem"] = "Taste can't reach a model right now. It will pick things up again on its own."
    log("model unavailable:", " | ".join(errors))
    raise ModelUnavailable(" | ".join(errors))

def fake_model(prompt):
    if '"reply"' in prompt:
        return json.dumps({"reply": "Got it. Calm, not minimal.", "remember": [{"text": "Calm, not minimal", "why": "said so"}]})
    if '"action"' in prompt:
        return json.dumps({"thought": "nothing to do offline", "action": "done", "args": {"summary": "offline test run"}})
    if '"questions"' in prompt:
        return json.dumps({"questions": ["What do you return to most?", "What do you dislike that others love?"]})
    if '"kind"' in prompt:
        return json.dumps({"kind": "article", "summary": "A calm, earthy piece.", "keywords": ["calm", "earthy"],
                           "visual": {"colors": ["#f4ede4", "#2f3e46"], "style": "minimal", "mood": "calm"},
                           "ideas": ["slowness"], "tone": "quiet", "values": ["care"], "era": "now", "vibe": "warm",
                           "section": "Ideas"})
    return json.dumps({"summary": "You like calm, warm things.", "sections": {}, "palette": [], "patterns": []})

# ---------------------------------------------------------------- JSON that survives sloppy models
def _balanced(text, start):
    open_c = text[start]; close_c = "}" if open_c == "{" else "]"
    depth, in_str, esc_ = 0, False, False
    for i in range(start, len(text)):
        ch = text[i]
        if in_str:
            if esc_: esc_ = False
            elif ch == "\\": esc_ = True
            elif ch == '"': in_str = False
        elif ch == '"': in_str = True
        elif ch == open_c: depth += 1
        elif ch == close_c:
            depth -= 1
            if depth == 0:
                return text[start:i + 1]
    return text[start:]

def _repair(s):
    s = s.replace("“", '"').replace("”", '"').replace("‘", "'").replace("’", "'")
    s = re.sub(r"(?m)^\s*//.*$", "", s)
    s = re.sub(r",\s*([}\]])", r"\1", s)
    s = re.sub(r"\bTrue\b", "true", re.sub(r"\bFalse\b", "false", re.sub(r"\bNone\b", "null", s)))
    opens = s.count("{") - s.count("}"); s += "}" * max(0, opens)
    opens = s.count("[") - s.count("]"); s += "]" * max(0, opens)
    return s

def parse_json(text):
    t = re.sub(r"```(?:json)?", "", str(text or ""))
    starts = [i for i in (t.find("{"), t.find("[")) if i >= 0]
    if not starts:
        raise ValueError("no JSON in reply: " + t[:120])
    chunk = _balanced(t, min(starts))
    for candidate in (chunk, _repair(chunk)):
        try:
            return json.loads(candidate)
        except ValueError:
            pass
    raise ValueError("unrepairable JSON: " + chunk[:120])

def ask_json(prompt, image_url=None):
    text = ask_model(prompt, image_url, json_mode=True)
    try:
        return parse_json(text)
    except ValueError:
        fixed = ask_model("Turn this into valid JSON with the same content. Output only the JSON.\n\n" + text[:8000],
                          json_mode=True)
        return parse_json(fixed)

# ================================================================ reading anything you save
class PageParser(HTMLParser):
    """Linear-time page reader: <title>, <meta> tags and visible text (no regex backtracking,
    which can hold the interpreter lock for seconds on big pages and stall every request)."""
    SKIP = {"script", "style", "svg", "noscript", "template", "iframe"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.meta, self.title, self.text, self.skip, self.in_title, self.size = {}, "", [], 0, False, 0

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self.skip += 1
        elif tag == "title":
            self.in_title = True
        elif tag == "meta":
            a = dict(attrs)
            key = (a.get("property") or a.get("name") or "").lower()
            if key and a.get("content") and key not in self.meta:
                self.meta[key] = a["content"].strip()

    def handle_endtag(self, tag):
        if tag in self.SKIP and self.skip:
            self.skip -= 1
        elif tag == "title":
            self.in_title = False

    def handle_data(self, data):
        if self.in_title and not self.title:
            self.title = data.strip()
        elif not self.skip and self.size < 20000 and data.strip():
            self.text.append(data.strip())
            self.size += len(data)

def parse_page(raw):
    pp = PageParser()
    try:
        pp.feed(raw)
        pp.close()
    except Exception:
        pass
    return pp

def read_page(url, limit=6000):
    """{title, description, image, text, site} for a web page. Apify if connected, else a plain fetch."""
    info = {"title": "", "description": "", "image": "", "text": "", "site": urllib.parse.urlparse(url).netloc}
    apify = find("apify")
    if apify:
        try:
            r = http(apify + "/v2/acts/apify~website-content-crawler/run-sync-get-dataset-items",
                     {"startUrls": [{"url": url}], "maxCrawlPages": 1, "maxCrawlDepth": 0}, timeout=180)
            if isinstance(r, list) and r:
                info["text"] = (r[0].get("markdown") or r[0].get("text") or "")[:limit]
        except Exception as e:
            log("apify failed, plain fetch:", str(e)[:100])
    try:
        final, ctype, raw = fetch(url)
        if ctype.startswith("image/"):
            info["image"] = final
            return info
        pp = parse_page(raw[:800_000].decode("utf-8", "replace"))
        m = lambda *keys: next((pp.meta[k] for k in keys if pp.meta.get(k)), "")
        info["title"] = m("og:title", "twitter:title") or pp.title
        info["description"] = m("og:description", "description", "twitter:description")
        img = m("og:image", "og:image:url", "og:image:secure_url", "twitter:image")
        info["image"] = urllib.parse.urljoin(final, img) if img else ""
        info["site"] = m("og:site_name") or info["site"]
        if not info["text"]:
            info["text"] = " ".join(pp.text)[:limit]
    except Exception as e:
        info["text"] = info["text"] or f"(could not read the page: {str(e)[:80]})"
    return info

OEMBED = [("youtube.com", "https://www.youtube.com/oembed?format=json&url="), ("youtu.be", "https://www.youtube.com/oembed?format=json&url="),
          ("vimeo.com", "https://vimeo.com/api/oembed.json?url="), ("spotify.com", "https://open.spotify.com/oembed?url="),
          ("soundcloud.com", "https://soundcloud.com/oembed?format=json&url=")]

def guess_kind(url, payload):
    host = urllib.parse.urlparse(url).netloc.lower()
    if any(h in host for h in ("youtube.", "youtu.be", "vimeo.", "tiktok.", "twitch.")): return "video"
    if any(h in host for h in ("spotify.", "soundcloud.", "bandcamp.", "music.apple.", "deezer.", "tidal.")): return "music"
    if host == "github.com" and re.match(r"https?://github\.com/[^/]+/[^/#?]+", url): return "repo"
    if re.search(r"\.(png|jpe?g|gif|webp|avif)(\?|$)", url, re.I): return "image"
    if not url and payload.get("text"): return "text"
    return ""

def enrich(url, payload):
    """Everything we can learn about a save before asking the model."""
    info = {"title": "", "description": "", "image": "", "text": "", "site": "", "kind": guess_kind(url, payload)}
    if not url.startswith(("http://", "https://")):
        return info
    host = urllib.parse.urlparse(url).netloc.lower()
    try:
        for h, endpoint in OEMBED:
            if h in host:
                j = http(endpoint + urllib.parse.quote(url, safe=""), timeout=15)
                if isinstance(j, dict):
                    info.update(title=j.get("title", ""), image=j.get("thumbnail_url", ""), site=j.get("provider_name", h),
                                text=f"{j.get('title', '')} by {j.get('author_name', '')} ({j.get('provider_name', '')})")
                    return info
        m = re.match(r"https?://github\.com/([^/]+)/([^/#?]+)", url)
        if m and host == "github.com":
            j = http(f"https://api.github.com/repos/{m.group(1)}/{m.group(2)}", timeout=15)
            if isinstance(j, dict) and j.get("full_name"):
                info.update(title=j["full_name"], site="GitHub", image=f"https://opengraph.githubassets.com/1/{j['full_name']}",
                            text=f"{j.get('description') or ''}. Language: {j.get('language')}. Topics: "
                                 f"{', '.join(j.get('topics') or [])}. Stars: {j.get('stargazers_count')}.")
                return info
    except Exception as e:
        log("enrich (oembed/github) failed:", str(e)[:100])
    page = read_page(url)
    info.update({k: v for k, v in page.items() if v})
    return info

# ================================================================ studying one save
def clean_list(x, n=6, size=60):
    if isinstance(x, str):
        x = [p.strip() for p in x.split(",")]
    return [str(v).strip()[:size] for v in (x or []) if str(v).strip()][:n]

def clean_hex(x, n=6):
    out = []
    for c in clean_list(x, 12, 9):
        c = c if c.startswith("#") else "#" + c
        if HEX.match(c):
            out.append(("#" + "".join(ch * 2 for ch in c[1:]) if len(c) == 4 else c).lower())
    return list(dict.fromkeys(out))[:n]

IGNORED = ("chrome://", "chrome-extension://", "edge://", "about:", "devtools://", "view-source:")

def queue_save(payload):
    url = str(payload.get("url") or "").strip()
    item = {"id": new_id(), "time": now(), "url": url, "status": "pending", "kind": guess_kind(url, payload) or "link",
            "title": str(payload.get("title") or "")[:200], "text": str(payload.get("text") or "")[:1500],
            "image": str(payload.get("image") or "")[:2000], "summary": "", "keywords": []}
    with LOCK:
        d = load()
        d["items"].insert(0, item)
        save_db(d)
    broadcast("item", {"id": item["id"]})
    threading.Thread(target=study, args=(item["id"],), daemon=True).start()
    return item

def study(item_id):
    """Reads one save and extracts what the person likes about it."""
    d = load()
    it = next((i for i in d["items"] if i["id"] == item_id), None)
    if not it:
        return
    try:
        info = enrich(it["url"], it)
        image = it.get("image") or info.get("image") or ""
        prompt = f"""Someone saved this because they like it. Study it and work out what, specifically, they like.

URL: {it['url'] or '(none)'}
Site: {info.get('site', '')}
Title: {it['title'] or info.get('title', '')}
Their selected text: {it['text'][:1500] or '(none)'}
Description: {info.get('description', '')[:500]}
Content (trimmed): {info.get('text', '')[:3500]}
Kind hint: {info.get('kind') or it.get('kind') or 'unknown'}

Return ONLY JSON:
{{"kind": one of {KINDS},
 "title": short human title for it,
 "summary": one vivid sentence on what they probably like about THIS (style, mood, idea), second person,
 "visual": {{"colors": 2-5 hex colors that belong to it (from the image if there is one), "style": "...", "mood": "..."}},
 "ideas": 1-4 ideas or topics,
 "tone": the tone / writing or speaking style in a few words,
 "values": 1-3 values it expresses,
 "era": the era or decade it evokes,
 "vibe": 2-4 words,
 "keywords": 3-6 short style words,
 "section": the best fit of {SECTIONS},
 "areas": 1-3 areas it belongs to, from {AREAS}}}"""
        out = ask_json(prompt, image or None)
        if not isinstance(out, dict):
            raise ValueError("model did not return an object")
        vis = out.get("visual") if isinstance(out.get("visual"), dict) else {}
        fields = dict(status="done", kind=out.get("kind") if out.get("kind") in KINDS else (info.get("kind") or "link"),
                      title=(it["title"] or str(out.get("title") or info.get("title") or it["url"]))[:200],
                      summary=str(out.get("summary") or "")[:400], image=image,
                      colors=clean_hex(vis.get("colors")), style=str(vis.get("style") or "")[:80],
                      mood=str(vis.get("mood") or "")[:80], ideas=clean_list(out.get("ideas"), 4, 80),
                      tone=str(out.get("tone") or "")[:80], values=clean_list(out.get("values"), 3),
                      era=str(out.get("era") or "")[:40], vibe=str(out.get("vibe") or "")[:60],
                      keywords=clean_list(out.get("keywords"), 6, 30),
                      section=out.get("section") if out.get("section") in SECTIONS else "Things",
                      tags=clean_tags(out.get("areas")))
        log("studied:", item_id, fields["kind"], "-", fields["summary"][:120])
    except ModelUnavailable:
        fields = dict(status="waiting", summary="Taste couldn't reach its model just now. It will study this one on its next run.")
    except Exception as e:
        log("study failed:", item_id, str(e)[:200])
        fields = dict(status="waiting", summary="Taste got muddled reading this one. It will try again on its next run.")
    with LOCK:
        d = load()
        for i in d["items"]:
            if i["id"] == item_id:
                if i.get("tags_by") == "you":
                    fields.pop("tags", None)        # your own tags always win
                i.update(fields)
        save_db(d)
    broadcast("item", {"id": item_id})
    if fields["status"] == "done":
        request_rebuild()

# ================================================================ the portrait
REBUILD = threading.Event()

def request_rebuild():
    REBUILD.set()

def brief(it):
    return {k: v for k, v in {"id": it["id"], "kind": it.get("kind"), "title": it.get("title", "")[:80],
            "saved": time.strftime("%Y-%m-%d", time.localtime(it.get("time", 0))), "liked": it.get("summary", "")[:220],
            "colors": it.get("colors"), "style": it.get("style"), "mood": it.get("mood"), "ideas": it.get("ideas"),
            "tone": it.get("tone"), "values": it.get("values"), "era": it.get("era"), "vibe": it.get("vibe"),
            "their_note": it.get("text", "")[:160]}.items() if v}

def taste_words(d, n=12):
    counts = {}
    for it in d["items"]:
        if it.get("status") == "done":
            for k in it.get("keywords", []):
                counts[k.lower()] = counts.get(k.lower(), 0) + 1
    return sorted(counts, key=lambda k: (-counts[k], k))[:n]

def resolve_ids(evidence, valid, titles):
    """Models sometimes cite a save by title instead of id; map those back to ids."""
    out = []
    for e in evidence if isinstance(evidence, list) else [evidence]:
        e = str(e).strip()
        if e in valid:
            out.append(e)
            continue
        low = e.lower().strip("\"' ")
        hit = next((i for t, i in titles.items() if len(low) >= 4 and (low == t or low in t or t in low)), None)
        if hit:
            out.append(hit)
    return out

STOP = set("about after again their there these those which while where would could should other being every "
           "things thing your yours with from that this into over than them they what when like love loves".split())

def words_of(s):
    return {w for w in re.findall(r"[a-z][a-z'-]{3,}", str(s).lower()) if w not in STOP}

def infer_evidence(text, index):
    """For a claim the model gave without ids: the saves it actually names (title words) or echoes (style words)."""
    tw = words_of(text)
    scored = []
    for item_id, title_words, style_words in index:
        score = 3 * len(tw & title_words) + len(tw & style_words)
        if score:
            scored.append((score, item_id))
    return [i for _, i in sorted(scored, reverse=True)[:4]]

def clean_claims(lst, valid, n, titles=None, index=None):
    out, dropped = [], []
    for c in lst if isinstance(lst, list) else []:
        if isinstance(c, str):
            c = {"text": c, "evidence": []}
        if not isinstance(c, dict):
            continue
        text = str(c.get("text") or c.get("claim") or c.get("pattern") or "").strip()[:320]
        ev = resolve_ids(c.get("evidence") or c.get("ids") or [], valid, titles or {}) or infer_evidence(text, index or [])
        if text and ev:
            out.append({"text": text, "evidence": list(dict.fromkeys(ev))[:8], "tags": clean_tags(c.get("tags"))})
        elif text:
            dropped.append(text[:60])
    if dropped:
        log(f"dropped {len(dropped)} claim(s) with no evidence:", dropped[:2])
    return out[:n]

def rebuild_profile():
    d = load()
    done = [i for i in d["items"] if i.get("status") == "done"]
    if not done and not d["memory"]:
        return
    set_status(rebuilding=True)
    try:
        feed_fb = [{"id": f["id"], "type": f.get("type"), "title": f.get("title"), "verdict": f["status"]}
                   for f in d["feed"] if f.get("status") in ("liked", "disliked")][:30]
        prompt = f"""Rewrite this person's living taste profile from the evidence. Be specific, perceptive and warm,
like a friend who has paid close attention: name concrete things, not generic adjectives.

SAVES (newest first):
{json.dumps([brief(i) for i in done[:60]], ensure_ascii=False)}

THINGS THEY TOLD YOU DIRECTLY (these override your guesses; use their exact meaning):
{json.dumps([{"id": m["id"], "said": m["text"], "why": m.get("why", "")} for m in d["memory"][-30:]], ensure_ascii=False)}

THEIR REACTIONS TO THINGS YOU FOUND FOR THEM:
{json.dumps(feed_fb, ensure_ascii=False)}

AGENT NOTES (contradictions, gaps):
{json.dumps([{"id": n["id"], "note": n["text"]} for n in d["notes"][-12:]], ensure_ascii=False)}

EARLIER VERSIONS OF THE PROFILE (for how their taste has moved):
{json.dumps([{"date": time.strftime("%Y-%m-%d %H:%M", time.localtime(h["time"])), "summary": h["summary"][:240], "words": h.get("words", [])} for h in d["history"][-8:]], ensure_ascii=False)}

Return ONLY JSON:
{{"summary": "one paragraph, 70-120 words, second person: who this person is, through what they love",
 "sections": {{{", ".join(f'"{s}": [claims]' for s in SECTIONS)}}},
 "palette": [{{"hex": "#rrggbb", "name": "evocative colour name", "evidence": [ids]}}] (4-8 colours),
 "patterns": [claims] (2-5, short and pointed, e.g. "You keep choosing calm over loud."),
 "dislikes": [claims] (what they push away, only with evidence; may be empty),
 "shifts": [claims] (how their taste has moved over time, if the dates or earlier versions show it; may be empty),
 "words": 8-12 short style words for them (respect what they told you: drop words they rejected)}}
A claim is {{"text": "...", "evidence": [ids of the saves / told-you / reactions / notes behind it], "tags": [areas from {AREAS}]}}.
Sections: Visual (look, colour, form), Ideas (topics, beliefs), Sound (music, audio), Words (tone, writing),
Things (objects, products, tools), People (who they admire). 0-4 claims per section; leave a section empty
rather than invent. Every claim MUST cite at least one real id from above, written exactly (e.g. "{done[0]['id'] if done else 'abc123'}"),
not a title. Patterns are the most important part: always give 2-5."""
        out = ask_json(prompt)
        valid = {i["id"] for i in done} | {m["id"] for m in d["memory"]} | {f["id"] for f in d["feed"]} | {n["id"] for n in d["notes"]}
        titles = {str(i.get("title") or "").lower(): i["id"] for i in done if len(str(i.get("title") or "")) > 3}
        titles.update({str(f.get("title") or "").lower(): f["id"] for f in d["feed"] if len(str(f.get("title") or "")) > 3})
        summary = str(out.get("summary") or "").strip() if isinstance(out, dict) else ""
        if len(summary) < 40:
            raise ValueError("profile came back without a summary")
        secs = out.get("sections") if isinstance(out.get("sections"), dict) else {}
        palette = []
        for p in out.get("palette") if isinstance(out.get("palette"), list) else []:
            if isinstance(p, dict) and clean_hex([p.get("hex", "")]):
                palette.append({"hex": clean_hex([p["hex"]])[0], "name": str(p.get("name") or "")[:40],
                                "evidence": resolve_ids(p.get("evidence") or [], valid, titles)[:6]})
        index = [(i["id"], words_of(i.get("title")), words_of(" ".join(i.get("keywords", []) + i.get("ideas", []) +
                  [i.get("mood", ""), i.get("vibe", ""), i.get("style", ""), i.get("tone", "")]))) for i in done]
        index += [(f["id"], words_of(f.get("title")), words_of(f.get("why"))) for f in d["feed"] if f.get("status") != "new"]
        index += [(m["id"], set(), words_of(m["text"] + " " + m.get("why", ""))) for m in d["memory"]]
        cc = lambda x, n: clean_claims(x, valid, n, titles, index)
        new = {"summary": summary[:1200], "sections": {s: cc(secs.get(s), 4) for s in SECTIONS},
               "palette": palette[:8], "patterns": cc(out.get("patterns"), 5),
               "dislikes": cc(out.get("dislikes"), 5), "shifts": cc(out.get("shifts"), 5),
               "words": clean_list(out.get("words"), 12, 30)}
        if not any(new["sections"].values()) and not new["patterns"]:
            raise ValueError("profile came back with no evidence-backed claims")
        with LOCK:
            d = load()
            old = d["profile"]
            new.update(updated=now(), version=old.get("version", 0) + 1)
            if old.get("summary"):
                d["history"].append({"time": old.get("updated") or now(), "summary": old["summary"],
                                     "words": taste_words(d, 6)})
                d["history"] = d["history"][-40:]
            d["profile"] = new
            save_db(d)
        log(f"profile v{new['version']}:", summary[:140])
        broadcast("profile", {"version": new["version"]})
    except ModelUnavailable:
        pass
    except Exception as e:
        log("profile kept as it was:", str(e)[:200])
    finally:
        set_status(rebuilding=False)

def rebuild_loop():
    while True:
        REBUILD.wait()
        time.sleep(4)                 # let a burst of saves land, then rebuild once
        REBUILD.clear()
        try:
            rebuild_profile()
        except Exception as e:
            log("rebuild error:", e)

# ================================================================ talking to Taste
DEFAULT_QUESTIONS = [
    "When something instantly feels like *you*, what is usually doing it: the colours, the idea, or the way it was made?",
    "What's something everyone seems to love that leaves you cold?",
    "Do you go back more often to things that calm you down, or things that wake you up?"]

def add_message(role, text, kind="reply"):
    with LOCK:
        c = load_chat()
        msg = {"id": new_id("c"), "role": role, "text": text, "kind": kind, "time": now()}
        c["messages"].append(msg)
        c["messages"] = c["messages"][-400:]
        write_json(CHAT, c)
    broadcast("chat", {"id": msg["id"]})
    return msg

def pending_question():
    msgs = load_chat()["messages"]
    return bool(msgs) and msgs[-1]["role"] == "taste" and msgs[-1].get("kind") == "question"

def start_chat():
    if load_chat()["messages"]:
        return
    d = load()
    questions = DEFAULT_QUESTIONS
    if d["items"]:
        try:
            out = ask_json(f"""You're meeting this person. You know them only through their saves and current profile.
Profile: {d['profile'].get('summary') or '(none yet)'}
Saves: {json.dumps([brief(i) for i in d['items'][:20]], ensure_ascii=False)}
Ask 2-3 short, genuinely interesting questions that would sharpen your picture of their taste
(not yes/no, not generic). Return ONLY JSON: {{"questions": ["...", "..."]}}""")
            qs = [str(q).strip() for q in (out.get("questions") or []) if str(q).strip()][:3]
            questions = qs or questions
        except Exception as e:
            log("first questions fell back to defaults:", str(e)[:120])
    if load_chat()["messages"]:
        return
    add_message("taste", "Hi, I'm Taste. I keep a portrait of what you love, and I'd like to get it right. A few questions to start:", "note")
    for q in questions:
        add_message("taste", q, "question")

def reply_to(text):
    set_status(chatting=True)
    try:
        d = load()
        history = load_chat()["messages"][-16:]
        out = ask_json(f"""You are Taste, talking with the person whose taste you study. Be warm, brief (1-3 sentences),
perceptive, never sycophantic. If they correct you or tell you something about their taste, accept it, say what you'll
change, and record it. If they answer one of your questions, record what it reveals.

Current profile: {d['profile'].get('summary') or '(none yet)'}
Patterns: {json.dumps([p['text'] for p in d['profile'].get('patterns', [])], ensure_ascii=False)}
What they've told you before: {json.dumps([m['text'] for m in d['memory'][-20:]], ensure_ascii=False)}
Recent saves: {json.dumps([{"title": i.get('title'), "liked": i.get('summary')} for i in d['items'][:15]], ensure_ascii=False)}
Conversation so far: {json.dumps([{"who": m['role'], "text": m['text']} for m in history], ensure_ascii=False)}

Return ONLY JSON:
{{"reply": "what you say back",
 "remember": [{{"text": "the fact or correction in their terms, e.g. 'Not minimal, just calm'", "why": "why they said it / what it means for the profile"}}]}}
("remember" is empty if nothing new about their taste was said.)""")
        reply = str(out.get("reply") or "").strip() or "Noted."
        remember = [m for m in (out.get("remember") or []) if isinstance(m, dict) and str(m.get("text") or "").strip()]
    except ModelUnavailable:
        reply = "I can't think clearly right now, but I've kept what you said and will fold it into your portrait soon."
        remember = [{"text": text[:300], "why": "told to Taste directly (not yet interpreted)"}]
    except Exception as e:
        log("chat reply failed:", str(e)[:200])
        reply = "Sorry, I lost my thread there. I've kept what you said."
        remember = [{"text": text[:300], "why": "told to Taste directly"}]
    finally:
        set_status(chatting=False)
    if remember:
        with LOCK:
            d = load()
            for m in remember[:4]:
                d["memory"].append({"id": new_id("m"), "text": str(m["text"])[:300], "why": str(m.get("why") or "")[:300],
                                    "time": now(), "source": "chat"})
            d["memory"] = d["memory"][-200:]
            save_db(d)
        request_rebuild()
    add_message("taste", reply)

# ================================================================ the agent loop
AGENT_LOCK = threading.Lock()

def web_search(query):
    """Claude Code's WebSearch if Claude is logged in, else Gemini + Google Search, else DuckDuckGo."""
    q = query[:200]
    try:
        out = parse_json(ask_claude(f"Search the web for: {q}\nReturn ONLY JSON: "
                                    '{"results": [{"title": "...", "url": "https://...", "snippet": "..."}]} with up to 6 real results.',
                                    tools="WebSearch", timeout=180))
        res = [r for r in out.get("results", []) if isinstance(r, dict) and str(r.get("url", "")).startswith("http")]
        if res:
            return res[:6], "Claude Code WebSearch"
    except Exception as e:
        log("claude websearch unavailable:", str(e)[:100])
    try:
        c = gemini({"contents": [{"role": "user", "parts": [{"text": f"Search the web for: {q}. List the best results, one line each: title - why."}]}],
                    "tools": [{"google_search": {}}]})
        res = []
        for ch in c.get("groundingMetadata", {}).get("groundingChunks", [])[:6]:
            w = ch.get("web", {})
            link = w.get("uri", "")
            try:
                link = fetch(link, limit=1, timeout=10)[0]       # follow Google's redirect to the real page
            except Exception:
                pass
            res.append({"title": w.get("title", ""), "url": link, "snippet": ""})
        if res:
            return res, "Gemini + Google Search"
    except Exception as e:
        log("gemini search unavailable:", str(e)[:100])
    try:
        _, _, raw = fetch("https://html.duckduckgo.com/html/?q=" + urllib.parse.quote(q), limit=400_000)
        raw = raw.decode("utf-8", "replace")
        res = []
        for m in re.finditer(r'class="result__a"[^>]*href="([^"]+)"[^>]*>(.*?)</a>', raw, re.S):
            link = html.unescape(m.group(1))
            if "uddg=" in link:
                link = urllib.parse.unquote(re.search(r"uddg=([^&]+)", link).group(1))
            res.append({"title": re.sub(r"<[^>]+>", "", html.unescape(m.group(2))).strip(), "url": link, "snippet": ""})
        if res:
            return res[:6], "DuckDuckGo"
    except Exception as e:
        log("duckduckgo unavailable:", str(e)[:80])
    try:                                                  # last resort: Wikipedia + Hacker News
        res = catalog_search("wikipedia", q)[:3] + catalog_search("articles", q)[:3]
        return res, "Wikipedia + Hacker News"
    except Exception as e:
        return [], f"search failed: {str(e)[:80]}"

def catalog_search(where, query):
    """Keyless catalogs that work from any server: real URLs and cover images, no API keys."""
    q = urllib.parse.quote(query[:150])
    out = []
    if where == "music":
        for r in http(f"https://itunes.apple.com/search?entity=album&limit=6&term={q}", timeout=20).get("results", []):
            out.append({"title": f"{r.get('collectionName')} - {r.get('artistName')} ({str(r.get('releaseDate', ''))[:4]})",
                        "url": r.get("collectionViewUrl", "").split("?")[0], "type": "music",
                        "image": str(r.get("artworkUrl100", "")).replace("100x100", "600x600"), "snippet": r.get("primaryGenreName", "")})
    elif where == "books":
        for r in http(f"https://openlibrary.org/search.json?limit=6&q={q}", timeout=25).get("docs", []):
            out.append({"title": f"{r.get('title')} - {', '.join(r.get('author_name', [])[:2])} ({r.get('first_publish_year', '')})",
                        "url": "https://openlibrary.org" + r.get("key", ""), "type": "article",
                        "image": f"https://covers.openlibrary.org/b/id/{r['cover_i']}-L.jpg" if r.get("cover_i") else "", "snippet": ""})
    elif where == "repos":
        for r in http(f"https://api.github.com/search/repositories?per_page=6&q={q}", timeout=20).get("items", []):
            out.append({"title": r["full_name"], "url": r["html_url"], "type": "repo", "snippet": (r.get("description") or "")[:160],
                        "image": f"https://opengraph.githubassets.com/1/{r['full_name']}"})
    elif where == "wikipedia":
        for r in http(f"https://en.wikipedia.org/w/api.php?action=query&list=search&format=json&srlimit=6&srsearch={q}",
                      timeout=20).get("query", {}).get("search", []):
            out.append({"title": r["title"], "url": "https://en.wikipedia.org/wiki/" + urllib.parse.quote(r["title"].replace(" ", "_")),
                        "type": "link", "snippet": re.sub(r"<[^>]+>", "", html.unescape(r.get("snippet", "")))[:160]})
    elif where == "articles":
        for r in http(f"https://hn.algolia.com/api/v1/search?tags=story&hitsPerPage=8&query={q}", timeout=20).get("hits", []):
            if r.get("url"):
                out.append({"title": r.get("title", ""), "url": r["url"], "type": "article", "snippet": f"{r.get('points', 0)} points on Hacker News"})
    else:
        raise ValueError("where must be music, books, repos, wikipedia or articles")
    return out[:6]

AGENT_TOOLS = """Tools (call exactly one per step):
- search_catalog {"where": "music" | "books" | "repos" | "wikipedia" | "articles", "query": "..."}: reliable catalogs
  (albums, books, GitHub repos, Wikipedia for people / art / design / films / places, articles from Hacker News).
  Use this first for finds: short, specific queries (an artist, a title, a movement).
- web_search {"query": "..."}: general web search (may be unavailable).
- fetch_page {"url": "..."}: read a page (from a search result) to check it really fits.
- look_at_save {"id": "...", "question": "optional: what to look for (you will see the image if there is one)"}
- add_find {"type": one of KINDS, "title": "...", "url": "...", "why": "one sentence: why it fits THEM, citing their taste"}:
  add something to today's "Taste found this for you" feed. Only URLs you saw in this run's results. Vary the types.
- ask_question {"question": "..."}: ask them ONE question that would resolve a gap or contradiction.
- note {"kind": "contradiction" | "gap" | "observation", "text": "...", "evidence": [ids]}
- update_profile {"why": "..."}: rewrite the portrait now (do this if notes or new evidence change it).
- restudy_save {"id": "..."}: study a save again that failed or looks thin.
- done {"summary": "what this run achieved"}"""

def agent_context(d, run_finds):
    today = time.strftime("%Y-%m-%d")
    finds_today = [f for f in d["feed"] if time.strftime("%Y-%m-%d", time.localtime(f["time"])) == today]
    return f"""Today: {today}
Profile: {d['profile'].get('summary') or '(not written yet)'}
Patterns: {json.dumps([p['text'] for p in d['profile'].get('patterns', [])], ensure_ascii=False)}
Section claims: {json.dumps({s: [c['text'] for c in v] for s, v in d['profile']['sections'].items() if v}, ensure_ascii=False)}
Saves: {json.dumps([dict(brief(i), status=i.get('status')) for i in d['items'][:40]], ensure_ascii=False)}
Told you directly: {json.dumps([m['text'] for m in d['memory'][-15:]], ensure_ascii=False)}
Reactions to finds: {json.dumps([{"title": f['title'], "type": f.get('type'), "verdict": f['status']} for f in d['feed'][:20] if f['status'] != 'new'], ensure_ascii=False)}
Notes so far: {json.dumps([n['text'] for n in d['notes'][-8:]], ensure_ascii=False)}
Finds today: {len(finds_today)}/{FINDS_PER_DAY} ({run_finds} added this run) (types: {sorted({f.get('type') for f in finds_today})})
Waiting for their answer to a question: {pending_question()}
(If true, don't ask another question yet, but keep working: finding things, notes and the portrait don't need their answer.
While finds today are under {FINDS_PER_DAY}, finding varied things that fit them is usually the most valuable work.)"""

def agent_tool(name, args, run):
    a = args if isinstance(args, dict) else {}
    if name == "search_catalog":
        res = catalog_search(str(a.get("where") or ""), str(a.get("query") or ""))
        for r in res:
            run["seen"][r["url"]] = r
        return {"results": res} if res else {"results": [], "hint": "nothing found; try a shorter or different query"}
    if name == "web_search":
        res, via = web_search(str(a.get("query") or ""))
        for r in res:
            run["seen"][r["url"]] = r
        return {"via": via, "results": res}
    if name == "fetch_page":
        url = str(a.get("url") or "")
        if not url.startswith("http"):
            return {"error": "give a full http(s) URL"}
        p = read_page(url, limit=2500)
        run["seen"][url] = {"title": p["title"], "url": url, "image": p["image"]}
        return {"title": p["title"], "description": p["description"][:300], "text": p["text"][:2500]}
    if name == "look_at_save":
        it = next((i for i in load()["items"] if i["id"] == a.get("id")), None)
        if not it:
            return {"error": "no save with that id"}
        out = brief(it)
        if a.get("question") and it.get("image"):
            out["looked_again"] = ask_model(f"Look at this image saved by the person. {a['question']} Answer in 2-3 sentences.", it["image"])
        return out
    if name == "add_find":
        url = str(a.get("url") or "")
        if url not in run["seen"]:
            return {"error": "only add things whose URL appeared in this run's search results or pages"}
        d = load()
        today = time.strftime("%Y-%m-%d")
        if sum(1 for f in d["feed"] if time.strftime("%Y-%m-%d", time.localtime(f["time"])) == today) >= FINDS_PER_DAY:
            return {"error": f"already {FINDS_PER_DAY} finds today"}
        if any(f["url"] == url for f in d["feed"]) or any(i["url"] == url for i in d["items"]):
            return {"error": "they already have this one"}
        image = run["seen"][url].get("image") or ""
        if not image:
            try:
                image = read_page(url, limit=200)["image"]
            except Exception:
                pass
        f = {"id": new_id("f"), "time": now(), "type": a.get("type") if a.get("type") in KINDS else "link",
             "title": str(a.get("title") or run["seen"][url].get("title") or url)[:160], "url": url,
             "why": str(a.get("why") or "")[:300], "image": image, "status": "new"}
        with LOCK:
            d = load()
            d["feed"].insert(0, f)
            d["feed"] = d["feed"][:150]
            save_db(d)
        run["finds"] += 1
        broadcast("feed", {"id": f["id"]})
        return {"added": f["id"]}
    if name == "ask_question":
        if pending_question():
            return {"error": "they haven't answered your last question yet"}
        add_message("taste", str(a.get("question") or "")[:400], "question")
        return {"asked": True}
    if name == "note":
        with LOCK:
            d = load()
            n = {"id": new_id("n"), "time": now(), "kind": str(a.get("kind") or "observation"),
                 "text": str(a.get("text") or "")[:400], "evidence": [str(e) for e in (a.get("evidence") or [])][:6]}
            d["notes"].append(n)
            d["notes"] = d["notes"][-40:]
            save_db(d)
        return {"noted": n["id"]}
    if name == "update_profile":
        rebuild_profile()
        return {"profile_version": load()["profile"].get("version")}
    if name == "restudy_save":
        if not any(i["id"] == a.get("id") for i in load()["items"]):
            return {"error": "no save with that id"}
        study(str(a["id"]))
        return {"status": next((i.get("status") for i in load()["items"] if i["id"] == a.get("id")), "?")}
    return {"error": f"unknown tool {name}"}

def agent_run(reason="schedule", max_steps=10):
    if not AGENT_LOCK.acquire(blocking=False):
        return None
    run = {"id": new_id("r"), "time": now(), "reason": reason, "focus": "", "steps": [], "summary": "", "seen": {}, "finds": 0}
    set_status(agent=True)
    try:
        d = load()
        for it in [i for i in d["items"] if i.get("status") in ("waiting", "pending")][:5]:
            study(it["id"])                                   # retry saves that failed earlier
        transcript = []
        for step in range(max_steps):
            d = load()
            act = ask_json(f"""You are Taste's agent. You run on your own every few hours to deepen your portrait of one
person's taste and to find them things they'll love. Decide what is most worth doing NOW, then do it step by step.
Good runs: look for contradictions or gaps in the profile, find a few varied things that fit (each with a sharp
reason), ask one question when a real gap appears, refresh the profile when you learned something. Stop when done.

{agent_context(d, run['finds'])}

{AGENT_TOOLS.replace('KINDS', str(KINDS))}

Steps so far this run: {json.dumps(transcript, ensure_ascii=False)[-6000:]}
{"This is the first step: also say in 'focus' what this run is for and why." if step == 0 else ""}
Return ONLY JSON: {{{'"focus": "...", ' if step == 0 else ''}"thought": "short reasoning", "action": "tool name", "args": {{...}}}}""")
            if not isinstance(act, dict):
                break
            if step == 0:
                run["focus"] = str(act.get("focus") or act.get("thought") or "")[:400]
            name = str(act.get("action") or "done")
            try:
                result = {"summary": "done"} if name == "done" else agent_tool(name, act.get("args"), run)
            except ModelUnavailable:
                raise
            except Exception as e:
                result = {"error": str(e)[:200]}
            short = json.dumps(result, ensure_ascii=False)[:1500]
            transcript.append({"action": name, "args": act.get("args"), "result": short})
            run["steps"].append({"action": name, "why": str(act.get("thought") or "")[:400],
                                 "args": json.dumps(act.get("args") or {}, ensure_ascii=False)[:300], "result": short[:400]})
            save_run(run)
            if name == "done":
                run["summary"] = str((act.get("args") or {}).get("summary") or "")[:500]
                break
        else:
            run["summary"] = "Stopped after the step limit."
        if run["finds"] or any(s["action"] == "note" for s in run["steps"]):
            request_rebuild()
    except ModelUnavailable:
        run["summary"] = "Taste couldn't reach a model this time, so it rested. It will try again next run."
    except Exception as e:
        log("agent run error:", str(e)[:200])
        run["summary"] = "This run ended early after a hiccup. Nothing was lost."
    finally:
        with LOCK:
            d = load()
            d["agent"]["last_run"] = now()
            save_db(d)
        save_run(run)
        set_status(agent=False)
        AGENT_LOCK.release()
    log("agent run:", run["focus"][:100], "->", run["summary"][:120])
    return run

def save_run(run):
    with LOCK:
        l = load_log()
        public = {k: v for k, v in run.items() if k != "seen"}
        l["runs"] = [r for r in l["runs"] if r["id"] != run["id"]]
        l["runs"].insert(0, public)
        l["runs"] = l["runs"][:100]
        write_json(LOG, l)
    broadcast("log", {"id": run["id"]})

def agent_scheduler():
    time.sleep(20)
    while True:
        try:
            d = load()
            due = d["agent"].get("last_run", 0) + AGENT_HOURS * 3600
            if time.time() >= due and sum(1 for i in d["items"] if i.get("status") == "done") >= 3:
                agent_run("schedule")
        except Exception as e:
            log("scheduler:", e)
        time.sleep(60)

# ================================================================ tags + export for AI
def item_tags(it):
    """Your tags if you set them, else the agent's, else a guess from the kind and section."""
    t = clean_tags(it.get("tags"))
    if t:
        return t
    guess = ([SECTION_AREA[it["section"]]] if it.get("section") in SECTION_AREA else []) + KIND_AREAS.get(it.get("kind"), [])
    return clean_tags(guess) or ["ideas"]

def traits(d):
    """Every claim in the portrait with its id and effective tags (your override > section > model > evidence)."""
    itags = {i["id"]: item_tags(i) for i in d["items"]}
    p, out = d["profile"], []
    groups = [(c, "like", s) for s, cs in p["sections"].items() for c in cs] + \
             [(c, "pattern", None) for c in p.get("patterns", [])] + [(c, "shift", None) for c in p.get("shifts", [])] + \
             [(c, "dislike", None) for c in p.get("dislikes", [])]
    for c, kind, section in groups:
        k = cid(c["text"])
        tags = d.get("claim_tags", {}).get(k)
        if tags is None:
            tags = clean_tags(([SECTION_AREA[section]] if section else []) + clean_tags(c.get("tags")))
            if not tags:
                tags = clean_tags([t for e in c.get("evidence", []) for t in itags.get(e, [])])
        out.append({"cid": k, "kind": kind, "text": c["text"], "evidence": c.get("evidence", []), "tags": tags or ["ideas"],
                    "edited": k in d.get("claim_tags", {})})
    return out, itags

def build_export(d, areas, purpose, picks=None, examples=None, note=""):
    """A short, focused brief: only the traits that matter for these areas (or the ones picked for a task)."""
    tr, itags = traits(d)
    want = set(areas)
    rel = lambda tags: bool(set(tags) & want)
    chosen = [t for t in tr if t["cid"] in picks] if picks else [t for t in tr if rel(t["tags"])]
    done = [i for i in d["items"] if i.get("status") == "done"]
    items = [i for i in done if rel(itags[i["id"]])]
    uniq = lambda xs, n: list(dict.fromkeys(x.strip() for x in xs if x and x.strip()))[:n]
    counts = {}
    for i in items:
        for w in i.get("keywords", []) + [i.get("vibe", "")]:
            if w:
                counts[w.lower()] = counts.get(w.lower(), 0) + 1
    words = [w for w in (d["profile"].get("words") or []) if w in counts] + sorted(counts, key=lambda w: -counts[w])
    details = []
    if "design" in want:
        details.append(("Layout & mood", uniq([i.get("style", "") for i in items] + [i.get("mood", "") for i in items], 6)))
    if "music" in want:
        details.append(("Moods & eras", uniq([i.get("mood", "") for i in items] + [i.get("era", "") for i in items], 6)))
    if "writing" in want:
        details.append(("Tone", uniq([i.get("tone", "") for i in items], 5)))
    if "things" in want:
        details.append(("Values", uniq([v for i in items for v in i.get("values", [])], 6)))
    by_id = {i["id"]: i for i in done}
    ex = [by_id[e] for e in (examples or []) if e in by_id] or [i for i in items if i.get("url")]
    feed_area = lambda f: KIND_AREAS.get(f.get("type"), ["ideas"])
    return {
        "purpose": purpose, "areas": [a for a in AREAS if a in want],
        "palette": [{"hex": c["hex"], "name": c.get("name", "")} for c in d["profile"].get("palette", [])]
                   if want & {"design", "things"} else [],
        "words": uniq(words, 10),
        "details": [(k, v) for k, v in details if v],
        "likes": uniq([t["text"] for t in chosen if t["kind"] == "pattern"][:3] +
                      [t["text"] for t in chosen if t["kind"] in ("like", "shift")][:5], 7),
        "avoid": uniq([t["text"] for t in chosen if t["kind"] == "dislike"][:4] +
                      [f"Not for me: {f['title']}" for f in d["feed"] if f["status"] == "disliked" and rel(feed_area(f))][:2], 5),
        "told": [m["text"] for m in d["memory"][-3:]],
        "examples": [{"title": i.get("title") or i["url"], "url": i["url"]} for i in ex if i.get("url")][:3],
        "note": note}

FIRST_PERSON = [(r"\byou're\b", "I'm"), (r"\byou've\b", "I've"), (r"\byou'll\b", "I'll"), (r"\byou'd\b", "I'd"),
                (r"\byou are\b", "I am"), (r"\byou were\b", "I was"), (r"\byourself\b", "myself"), (r"\byours\b", "mine"),
                (r"\byour\b", "my"), (r"\byou(?=\s*(?:[.,;:!?)]|$))", "me")]
OBJECT_YOU = re.compile(r"\b(to|for|with|at|of|by|from|about|move|moves|suit|suits|give|gives|let|lets|make|makes|"
                        r"pull|pulls|draw|draws|grab|grabs|help|helps|keep|keeps|tell|tells)\s+you\b", re.I)

def first_person(t):
    """The portrait says 'You keep choosing…'; a prompt written by me should say 'I keep choosing…'."""
    for pat, rep_ in FIRST_PERSON:
        t = re.sub(pat, lambda m, r=rep_: r[0].upper() + r[1:] if m.group(0)[0].isupper() else r, t, flags=re.I)
    t = OBJECT_YOU.sub(lambda m: m.group(1) + " me", t)
    return re.sub(r"\byou\b", lambda m: "I", t, flags=re.I)

def short(t, n=70):
    t = str(t).strip()
    return t if len(t) <= n else t[:n].rsplit(" ", 1)[0].rstrip(",;:") + "…"

def render_prompt(x):
    L = [f"I want help with {x['purpose']}. Work from my taste below; it's specific, so use it.", ""]
    if x["palette"]:
        L.append("Palette: " + ", ".join(f"{c['hex']}" + (f" ({c['name']})" if c["name"] else "") for c in x["palette"]))
    if x["words"]:
        L.append("Style words: " + ", ".join(x["words"]))
    for k, v in x["details"]:
        L.append(f"{k}: " + "; ".join(short(t) for t in v))
    if x["likes"]:
        L += ["", "What I like:"] + [f"- {first_person(t)}" for t in x["likes"]]
    if x["avoid"]:
        L += ["", "What I avoid:"] + [f"- {first_person(t)}" for t in x["avoid"]]
    if x["told"]:
        L += ["", "Things I've said about my taste (these override everything):"] + [f"- {t}" for t in x["told"]]
    if x["examples"]:
        L += ["", "Examples of things I love:"] + [f"- {e['title']}: {e['url']}" for e in x["examples"]]
    if not any(x[k] for k in ("palette", "words", "details", "likes", "avoid", "told", "examples")):
        L += ["(Taste hasn't learned enough about this side of me yet. Ask me a few questions first.)"]
    if x.get("note"):
        L += ["", x["note"].rstrip(".") + "."]
    L += ["", "Keep to this taste. If something you suggest goes against it, say so and explain why."]
    return "\n".join(L)

TASK_HINTS = [("design", r"poster|logo|brand|design|layout|ui\b|ux|website|landing|room|interior|colou?r|font|type|flyer|deck|slide|illustrat|photo|visual|cover|card"),
              ("music", r"playlist|song|music|album|track|dj|band|listen|soundtrack|mix"),
              ("writing", r"write|essay|email|post|caption|bio|newsletter|story|blog|copy|tagline|speech|letter|tweet"),
              ("things", r"buy|gift|shop|outfit|furniture|gear|product|present|wardrobe|desk|setup"),
              ("ideas", r"book|read|topic|talk|learn|course|podcast|idea"),
              ("people", r"who |people|mentor|follow|hero|inspir")]

def guess_areas(task):
    t = task.lower()
    return [a for a, pat in TASK_HINTS if re.search(pat, t)] or ["design", "ideas"]

def export_task(xid, task):
    """For a free-form task, the model picks which traits and saves matter. Falls back to keyword matching."""
    d = load()
    tr, itags = traits(d)
    done = [i for i in d["items"] if i.get("status") == "done"]
    areas, picks, examples, note = guess_areas(task), None, None, ""
    try:
        if not tr and not done:
            raise ValueError("nothing learned yet")       # don't let the model invent a taste
        out = ask_json(f"""Someone wants help with this task: "{task}".
From their taste profile, pick ONLY what matters for this task. Fewer, sharper traits beat everything.

Traits (id, areas, text): {json.dumps([[t['cid'], t['tags'], t['kind'], t['text']] for t in tr], ensure_ascii=False)}
Saves (id, areas, title): {json.dumps([[i['id'], itags[i['id']], i.get('title', '')[:60]] for i in done[:40]], ensure_ascii=False)}

Return ONLY JSON: {{"areas": 1-3 of {AREAS}, "traits": [3-8 trait ids], "examples": [up to 3 save ids that are the best
reference for this task], "note": "one sentence on how their taste should shape THIS task"}}""")
        areas = clean_tags(out.get("areas")) or areas
        valid = {t["cid"] for t in tr}
        picks = [c for c in out.get("traits", []) if c in valid] or None
        examples = [e for e in out.get("examples", []) if e in itags][:3] or None
        note = str(out.get("note") or "")[:240]
    except Exception as e:
        log("export: model unavailable, matching by keywords:", str(e)[:120])
    x = build_export(load(), areas, task, picks, examples, note)
    with LOCK:
        d = load()
        for e in d["exports"]:
            if e["id"] == xid:
                e.update(status="done", data=x, prompt=render_prompt(x))
        save_db(d)
    broadcast("export", {"id": xid})

def queue_export(task):
    xid = new_id("x")
    with LOCK:
        d = load()
        d["exports"].insert(0, {"id": xid, "task": task[:300], "time": now(), "status": "building"})
        d["exports"] = d["exports"][:60]
        save_db(d)
    threading.Thread(target=export_task, args=(xid, task), daemon=True).start()
    return xid

def find_export(name):
    """('design', data) for a context, or the saved export for a custom task. None if unknown."""
    d = load()
    if name in CONTEXTS:
        c = CONTEXTS[name]
        x = build_export(d, c["areas"], c["purpose"])
        return {"id": name, "title": c["label"], "live": True, "data": x, "prompt": render_prompt(x), "status": "done"}
    e = next((e for e in d["exports"] if e["id"] == name), None)
    if e:
        return {"id": e["id"], "title": e["task"], "live": False, "data": e.get("data"), "prompt": e.get("prompt", ""),
                "status": e["status"], "time": e["time"]}
    return None

def share_html(x):
    e = html.escape
    data = x.get("data") or {}
    sw = "".join(f'<span class="sw"><span style="background:{e(c["hex"])}"></span><b>{e(c["name"] or c["hex"])}</b>{e(c["hex"])}</span>'
                 for c in data.get("palette", []))
    ex = "".join(f'<li><a href="{e(i["url"])}" target="_blank" rel="noopener">{e(i["title"])}</a></li>' for i in data.get("examples", []))
    sub = ("A living brief: it updates as my taste changes." if x["live"] else
           f"Made {time.strftime('%d %b %Y', time.localtime(x.get('time', now())))} for this task.")
    title = f"My taste, for {x['title'].lower()}" if x["live"] else f"My taste, for: {x['title']}"
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{e(title)}</title><meta name="description" content="{e(x['prompt'][:200])}">
<meta property="og:title" content="{e(title)}"><meta property="og:description" content="A taste brief to paste into any AI.">
<link rel="preconnect" href="https://fonts.googleapis.com"><link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link href="https://fonts.googleapis.com/css2?family=Fraunces:ital,opsz,wght@0,9..144,300..650;1,9..144,300..500&family=Inter:wght@400;500;600&display=swap" rel="stylesheet">
<link rel="stylesheet" href="/static/style.css"></head><body>
<header class="bar"><a class="mark" href="/">Taste</a><span class="status live"><i></i><span>read-only brief</span></span>
<nav><a href="/">Full portrait</a><a href="/share/{e(x['id'])}.txt">Plain text</a></nav></header>
<main><section class="hero"><p class="eyebrow">{e(sub)}</p><h1 class="summary" style="font-size:clamp(28px,4vw,44px)">{e(title)}</h1>
{f'<div class="palette">{sw}</div>' if sw else ''}</section>
<section class="block"><div class="head"><h2>Paste this into any AI</h2><button class="pill" id="copy">Copy prompt</button></div>
<pre class="brief" id="brief">{e(x['prompt'])}</pre></section>
{f'<section class="block"><h2>Examples</h2><ul class="exlist">{ex}</ul></section>' if ex else ''}
</main><div id="toast" class="toast" role="status" aria-live="polite"></div>
<script>document.getElementById('copy').onclick=async()=>{{const t=document.getElementById('toast');
try{{await navigator.clipboard.writeText(document.getElementById('brief').textContent);t.textContent='Copied. Paste it into any AI.'}}
catch(e){{t.textContent='Select the text and copy it.'}}t.classList.add('show');setTimeout(()=>t.classList.remove('show'),2600)}};</script>
</body></html>"""

# ================================================================ share card
def wrap(text, width):
    lines, line = [], ""
    for w in text.split():
        if len(line) + len(w) + 1 > width:
            lines.append(line); line = w
        else:
            line = (line + " " + w).strip()
    return lines + ([line] if line else [])

def card_svg(d):
    e = lambda s: html.escape(str(s), quote=True)
    p = d["profile"]
    summary = p.get("summary") or "A portrait in progress. Save things you love and Taste will draw it."
    sentences = re.split(r"(?<=[.!?])\s+", summary)
    short = ""
    for s in sentences:
        if len(short) + len(s) > 230:
            break
        short = (short + " " + s).strip()
    lines = wrap(short or summary[:230], 46)[:6]
    pal = [c["hex"] for c in p.get("palette", [])][:6] or ["#d9cbb6", "#3b4a45", "#b5763a"]
    pats = [c["text"] for c in p.get("patterns", [])][:2]
    words = (p.get("words") or taste_words(d, 6))[:6]
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" width="1200" height="630" viewBox="0 0 1200 630">',
           '<rect width="1200" height="630" fill="#f6f1ea"/>',
           f'<rect width="18" height="630" fill="{pal[0]}"/>',
           '<text x="80" y="104" font-family="Georgia, serif" font-size="30" fill="#8a7f72" letter-spacing="3">MY TASTE</text>']
    for i, ln in enumerate(lines):
        out.append(f'<text x="80" y="{172 + i * 46}" font-family="Georgia, serif" font-size="34" fill="#1f1d1a">{e(ln)}</text>')
    y = 172 + len(lines) * 46 + 30
    for i, t in enumerate(pats):
        first = wrap(t, 74)[0] if t else ""
        t = first if first == t else first.rstrip(",;: ") + "…"
        out.append(f'<text x="80" y="{y + i * 36}" font-family="Georgia, serif" font-style="italic" font-size="24" fill="#5c544b">{e(t)}</text>')
    for i, c in enumerate(pal):
        out.append(f'<circle cx="{110 + i * 74}" cy="548" r="28" fill="{c}" stroke="#00000014"/>')
    out.append(f'<text x="1120" y="556" text-anchor="end" font-family="Helvetica, Arial, sans-serif" font-size="22" fill="#5c544b">{e(" · ".join(words[:5]))}</text>')
    out.append('<text x="1120" y="104" text-anchor="end" font-family="Helvetica, Arial, sans-serif" font-size="20" fill="#8a7f72">made by Taste</text>')
    out.append("</svg>")
    return "\n".join(out)

def card_html(d, base):
    e = html.escape
    summary = d["profile"].get("summary") or "A living portrait of my taste."
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>My taste</title>
<meta property="og:title" content="My taste, by Taste"><meta property="og:description" content="{e(summary[:200])}">
<meta property="og:image" content="{e(base)}/card.svg"><meta name="twitter:card" content="summary_large_image">
<style>
:root{{--bg:#efe8de;--ink:#1f1d1a;--muted:#6f665c;--btn:#1f1d1a;--btn-ink:#fff}}
@media (prefers-color-scheme:dark){{:root:not([data-theme="light"]){{--bg:#171513;--ink:#efe8de;--muted:#a59a8d;--btn:#efe8de;--btn-ink:#171513}}}}
body{{margin:0;background:var(--bg);color:var(--ink);font-family:Inter,system-ui,sans-serif;display:grid;place-items:center;min-height:100vh;padding:24px 16px;box-sizing:border-box}}
img{{width:min(960px,100%);border-radius:18px;box-shadow:0 20px 60px #0000002a}}
.row{{display:flex;gap:10px;justify-content:center;margin-top:20px;flex-wrap:wrap}}
button,a.b{{font:inherit;padding:10px 16px;border-radius:99px;border:0;background:var(--btn);color:var(--btn-ink);cursor:pointer;text-decoration:none}}
p{{color:var(--muted);text-align:center}}
</style></head><body><div><img id="card" src="/card.svg?v={d['profile'].get('version', 0)}" alt="{e(summary[:200])}">
<div class="row"><button id="png">Download image</button><button id="copy">Copy link</button><a class="b" href="/">Open the full portrait</a></div>
<p id="msg"></p></div>
<script>
const msg=t=>document.getElementById('msg').textContent=t;
document.getElementById('copy').onclick=async()=>{{try{{await navigator.clipboard.writeText(location.href);msg('Link copied.')}}catch(e){{msg(location.href)}}}};
document.getElementById('png').onclick=()=>{{const i=new Image();i.onload=()=>{{const c=document.createElement('canvas');c.width=2400;c.height=1260;
const x=c.getContext('2d');x.drawImage(i,0,0,2400,1260);c.toBlob(b=>{{const a=document.createElement('a');a.href=URL.createObjectURL(b);a.download='my-taste.png';a.click();}});}};
i.src='/card.svg?dl='+Date.now();}};
</script></body></html>"""

# ================================================================ web server
STATIC = {".html": "text/html; charset=utf-8", ".css": "text/css; charset=utf-8", ".js": "text/javascript; charset=utf-8",
          ".svg": "image/svg+xml", ".png": "image/png", ".ico": "image/x-icon"}

def public_state():
    d = load()
    d.pop("history", None)
    d["words"] = d["profile"].get("words") or taste_words(d)
    d["status"] = dict(STATUS, studying=sum(1 for i in d["items"] if i.get("status") == "pending"))
    d["agent"]["next_run"] = d["agent"].get("last_run", 0) + AGENT_HOURS * 3600
    d["feed"] = d["feed"][:20]
    tr, itags = traits(d)
    eff = {t["cid"]: t for t in tr}
    p = d["profile"]
    for c in [c for cs in p["sections"].values() for c in cs] + p["patterns"] + p["dislikes"] + p["shifts"]:
        t = eff.get(cid(c["text"]), {})
        c.update(cid=cid(c["text"]), tags=t.get("tags", []), edited=t.get("edited", False))
    d["items"] = [dict(i, tags=itags[i["id"]]) for i in d["items"][:120]]
    d["areas"] = [{"key": a, "label": AREA_LABEL[a]} for a in AREAS]
    d["contexts"] = [{"key": k, "label": c["label"]} for k, c in CONTEXTS.items()]
    d["exports"] = [{k: e.get(k) for k in ("id", "task", "time", "status")} for e in d["exports"][:8]]
    d.pop("claim_tags", None)
    return d

class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"

    def _send(self, code, body, ctype="application/json; charset=utf-8", extra=None):
        b = body if isinstance(body, bytes) else (body.encode("utf-8") if isinstance(body, str) else
                                                    json.dumps(body, ensure_ascii=False).encode("utf-8"))
        try:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(b)))
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Allow-Headers", "Content-Type, X-Taste-Token")
            self.send_header("Cache-Control", "no-store")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(b)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass

    def authed(self):
        return not TOKEN or hmac.compare_digest(self.headers.get("X-Taste-Token", ""), TOKEN)

    def do_OPTIONS(self):
        self._send(204, b"", extra={"Access-Control-Allow-Methods": "GET, POST, OPTIONS"})

    def events(self):
        q = queue.Queue()
        with CLIENTS_LOCK:
            CLIENTS.add(q)
        try:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("X-Accel-Buffering", "no")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            self.wfile.write(b"retry: 3000\nevent: hello\ndata: {}\n\n")
            self.wfile.flush()
            while True:
                try:
                    msg = q.get(timeout=15)
                except queue.Empty:
                    msg = ": ping\n\n"
                self.wfile.write(msg.encode("utf-8"))
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            pass
        finally:
            with CLIENTS_LOCK:
                CLIENTS.discard(q)

    def do_GET(self):
        p = self.path.split("?")[0]
        if p in ("/", "/log"):
            with open(os.path.join(WEB, "index.html" if p == "/" else "log.html"), "rb") as f:
                return self._send(200, f.read(), STATIC[".html"])
        m = re.fullmatch(r"/static/([a-z0-9_.-]+)", p)
        if m and os.path.isfile(os.path.join(WEB, m.group(1))):
            with open(os.path.join(WEB, m.group(1)), "rb") as f:
                return self._send(200, f.read(), STATIC.get(os.path.splitext(p)[1], "application/octet-stream"))
        if p == "/events":
            return self.events()
        if p == "/api/state":
            return self._send(200, public_state())
        if p == "/api/profile":
            d = load()
            return self._send(200, {"profile": d["profile"], "words": taste_words(d), "count": len(d["items"]),
                                    "memory": [m["text"] for m in d["memory"]],
                                    "recent": [brief(i) for i in d["items"][:15] if i.get("status") == "done"]})
        if p == "/api/log":
            return self._send(200, load_log())
        if p == "/api/chat":
            if not self.authed():
                return self._send(401, {"error": "Taste needs your token to show the chat."})
            return self._send(200, load_chat())
        m = re.fullmatch(r"/share/([a-z0-9]{2,12})(\.txt|\.json)?", p)
        if m:
            x = find_export(m.group(1))
            if not x or x["status"] != "done":
                return self._send(404, {"error": "No brief here (yet)."})
            if m.group(2) == ".txt":
                return self._send(200, x["prompt"], "text/plain; charset=utf-8")
            if m.group(2) == ".json":
                return self._send(200, {"id": x["id"], "title": x["title"], "live": x["live"], "prompt": x["prompt"],
                                        "link": f"/share/{x['id']}", "data": x["data"]})
            return self._send(200, share_html(x), STATIC[".html"])
        m = re.fullmatch(r"/api/export/([a-z0-9]{2,12})", p)
        if m:
            x = find_export(m.group(1))
            if not x:
                return self._send(404, {"error": "That export is gone."})
            return self._send(200, {"id": x["id"], "status": x["status"], "prompt": x["prompt"], "link": f"/share/{x['id']}",
                                    "title": x["title"], "live": x["live"]})
        if p == "/card.svg":
            return self._send(200, card_svg(load()), "image/svg+xml; charset=utf-8")
        if p == "/card":
            host = self.headers.get("X-Forwarded-Host") or self.headers.get("Host", "")
            proto = "https" if "sprites.app" in host or self.headers.get("X-Forwarded-Proto") == "https" else "http"
            return self._send(200, card_html(load(), f"{proto}://{host}"), STATIC[".html"])
        self._send(404, {"error": "Nothing here."})

    def do_POST(self):
        if not self.authed():
            return self._send(401, {"error": "Taste doesn't recognise that token."})
        try:
            n = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(n) if n else b"{}"
            try:
                raw = raw.decode("utf-8")
            except UnicodeDecodeError:
                raw = raw.decode("cp1252", "replace")
            body = json.loads(raw or "{}")
            if not isinstance(body, dict):
                raise ValueError("expected a JSON object")
        except Exception:
            return self._send(400, {"error": "Taste couldn't read that request."})
        p = self.path.split("?")[0]
        try:
            if p == "/save":
                url = str(body.get("url") or "")
                if url.startswith(IGNORED):
                    return self._send(200, {"ok": True, "ignored": True, "reason": "browser pages aren't saved"})
                if not (url or body.get("text") or body.get("image")):
                    return self._send(400, {"error": "Nothing to save."})
                return self._send(202, {"ok": True, "queued": True, "item": queue_save(body)})
            if p == "/api/chat":
                text = str(body.get("text") or "").strip()[:2000]
                if not text:
                    return self._send(400, {"error": "Say something first."})
                msg = add_message("you", text)
                threading.Thread(target=reply_to, args=(text,), daemon=True).start()
                return self._send(202, {"ok": True, "message": msg})
            if p == "/api/chat/start":
                threading.Thread(target=start_chat, daemon=True).start()
                return self._send(202, {"ok": True})
            if p == "/api/export":
                task = str(body.get("task") or "").strip()[:300]
                if not task:
                    return self._send(400, {"error": "Describe what it's for first."})
                xid = queue_export(task)
                return self._send(202, {"ok": True, "id": xid, "link": f"/share/{xid}"})
            if p == "/api/tags":
                tags = clean_tags(body.get("tags"))
                with LOCK:
                    d = load()
                    if body.get("item"):
                        it = next((i for i in d["items"] if i["id"] == body["item"]), None)
                        if not it:
                            return self._send(404, {"error": "That save is gone."})
                        it.update(tags=tags or item_tags(dict(it, tags=[])), tags_by="you")
                    elif body.get("claim"):
                        d.setdefault("claim_tags", {})[str(body["claim"])[:12]] = tags
                    else:
                        return self._send(400, {"error": "Say which save or trait to tag."})
                    save_db(d)
                broadcast("profile", {})
                return self._send(200, {"ok": True, "tags": tags})
            if p == "/api/feedback":
                verdict = {"like": "liked", "dislike": "disliked", "clear": "new"}.get(body.get("verdict"))
                if not verdict:
                    return self._send(400, {"error": "verdict must be like, dislike or clear"})
                with LOCK:
                    d = load()
                    f = next((f for f in d["feed"] if f["id"] == body.get("id")), None)
                    if not f:
                        return self._send(404, {"error": "That find is gone."})
                    f["status"] = verdict
                    save_db(d)
                broadcast("feed", {"id": f["id"]})
                request_rebuild()
                return self._send(200, {"ok": True})
            if p == "/api/agent/run":
                if AGENT_LOCK.locked():
                    return self._send(200, {"ok": True, "already": True})
                threading.Thread(target=agent_run, args=("asked by you",), daemon=True).start()
                return self._send(202, {"ok": True})
            if p == "/api/items/delete":
                with LOCK:
                    d = load()
                    d["items"] = [i for i in d["items"] if i["id"] != body.get("id")]
                    save_db(d)
                broadcast("item", {})
                request_rebuild()
                return self._send(200, {"ok": True})
            if p == "/api/clear":
                if body.get("confirm") is not True:
                    return self._send(400, {"error": "Send {\"confirm\": true} to wipe everything."})
                with LOCK:
                    backup = os.path.join(DATA, "backup-" + time.strftime("%Y%m%d-%H%M%S"))
                    os.makedirs(backup, exist_ok=True)
                    for f in (DB, CHAT, LOG):
                        if os.path.exists(f):
                            shutil.copy(f, backup)
                    save_db(empty_state())
                    write_json(CHAT, {"messages": []})
                    write_json(LOG, {"runs": []})
                log("cleared everything; backup in", backup)
                broadcast("reset")
                return self._send(200, {"ok": True, "backup": os.path.basename(backup)})
            self._send(404, {"error": "Nothing here."})
        except Exception as e:
            log("request error:", p, e)
            self._send(500, {"error": "Taste hit a snag. Your data is safe; try again in a moment."})

    def log_message(self, fmt, *a):
        if "/events" not in (a[0] if a else "") and "/api/state" not in (a[0] if a else ""):
            log(self.address_string(), fmt % a)

def check():
    print("Claude Code:", shutil.which("claude") or "not installed")
    try:
        print("  ->", claude_cli("Reply with the single word: ready", timeout=90).strip()[:60])
    except Exception as e:
        print("  -> not usable:", str(e)[:120])
    print("Sprites connectors:")
    for k, v in connectors().items():
        print(f"  {k:16s} {v}")
    if not connectors():
        print("  (none - add them in the Fly.io dashboard and allow this Sprite)")

def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
    if len(sys.argv) > 1 and sys.argv[1] == "check":
        return check()
    with LOCK:                                   # saves cut off by a restart get studied again
        d = load()
        save_db(d)
        l = load_log()
        for r in l["runs"]:
            if not r.get("summary"):
                r["summary"] = "Interrupted by a restart. Nothing was lost; the next run picks up from here."
        write_json(LOG, l)
    for it in [i for i in d["items"] if i.get("status") == "pending"]:
        threading.Thread(target=study, args=(it["id"],), daemon=True).start()
    for target in (rebuild_loop, agent_scheduler):
        threading.Thread(target=target, daemon=True).start()
    port = int(os.environ.get("PORT", 8080))
    srv = ThreadingHTTPServer(("0.0.0.0", port), H)
    srv.daemon_threads = True
    log(f"Taste is running on port {port} (agent every {AGENT_HOURS:g}h, data in {DATA})")
    if not TOKEN:
        log("warning: TASTE_TOKEN is not set, so anyone can save or chat. Copy .env.example to .env and set it.")
    srv.serve_forever()

if __name__ == "__main__":
    main()
