# Taste

**An autonomous agent that builds a living portrait of your taste from anything you like online.**

![Taste: the living portrait of your taste](docs/portrait.gif)

Press one shortcut on anything you love: an image, an essay, a passage of text, a video, an album, a product, a repo, a person. Taste studies what you like about it and keeps rewriting a portrait of who you are. That portrait is yours, not locked inside Instagram or TikTok, and Taste keeps acting on it while you're away.

Built on a [Fly.io Sprite](https://fly.io/sprites) for Fly.io Hacksgiving 2026.

---

## What it does

**Save from anywhere.** Press **Ctrl+Shift+S** (Mac: Cmd+Shift+S) or right-click and choose **Add to Taste**. The page answers instantly; the studying happens in the background.

![Saving a page with the Taste extension](docs/save.gif)

**Watch the portrait update live.** Each save gets a "studying…" card. Then Taste extracts what you like about it (colours as hex, style, mood, ideas, tone, values, era, vibe) and rewrites:
- a one-paragraph **who you are**
- **Visual · Ideas · Sound · Words · Things · People**
- your **palette** and style words
- **patterns** ("you keep choosing calm over loud")
- what you **push away**
- how your taste has **moved** over time

Every claim carries small chips that link to the saves behind it.

![The portrait updating live after a save](docs/live.gif)

**Talk to it, correct it.** Taste asks a few good questions on your first visit. Tell it "not minimal, just calm" and it remembers what you said *and why*. It rewrites the portrait around your correction.

![A chat correction rewriting the portrait](docs/chat.gif)

**"Taste found this for you."** Up to five finds a day across different kinds (albums, books, people, articles, repos), each with a reason it fits *you*. Your "Yes, more" or "Not me" feeds straight back into the portrait.

![The discovery feed](docs/feed.gif)

**Export for AI, by context.** Every save and every trait is tagged by area: Visual / Design, Music, Writing, Ideas, Things, People. The agent tags them automatically, and you can change any tag (the small **#** next to it); your edits always win. Press **Export for AI** and it asks *what's this for?*: **Design, Music, Writing, Shopping**, or **Custom**. It then builds a short, focused prompt with only the relevant traits. For Design that means palette hex codes, style words, layout and mood, likes and dislikes, plus 3 example saves as links. Type a task ("a poster for my club") and the agent picks the traits that matter for that task itself.

Each context has its own read-only link that opens without the token, so you can paste it into any AI or tool:
- `/share/design`, `/share/music`, `/share/writing`, `/share/shopping`: living briefs that update as your taste changes
- `/share/<id>`: a snapshot for a custom task
- `.txt` or `.json` added to any of these: the same brief for agents and scripts

**Share it.** `/card` turns your portrait into a link card, or an image you can download.

## Why it's an agent

- **It acts on its own.** Every 3 hours (`TASTE_AGENT_HOURS`), with nobody pressing anything.
- **It decides, then loops with tools until it's done.** Each run starts by choosing what's most worth doing and why. It then works through its tools: catalog and web search, reading pages, looking at a save again, noting a contradiction or gap, asking you one question, adding a find, rewriting the portrait.
- **Its claims come with evidence.** Every claim must cite real saves, finds or things you said, or it's dropped. A find must be a URL the agent actually saw in that run.
- **It learns from corrections.** What you say in chat, and your likes and dislikes, override its guesses on the next rewrite.
- **Everything is logged.** `/log` shows every run: the focus it chose, each step, why it took it, and what came back.

![The agent log: what Taste decided and why](docs/log.gif)

## How it works

```mermaid
flowchart LR
  A["Chrome extension<br/>Ctrl+Shift+S"] -- "POST /save (202, instant)" --> B["Taste on a Fly.io Sprite<br/>taste.py"]
  B -- "study each save<br/>(image, text, page)" --> C{"Model"}
  C -- "first" --> D["Claude Code CLI<br/>(your own login)"]
  C -- "fallback" --> E["Sprites Gemini connector<br/>(inline images)"]
  B -- "every 3h: agent loop<br/>search · read · look · note · ask" --> C
  B --> F["Living portrait<br/>(live via SSE)"]
  B --> G["Taste found this for you"]
  B --> H["/log · /card · /api/profile"]
```

- **Studying a save:** Taste reads the page using oEmbed (YouTube, Vimeo, Spotify, SoundCloud), the GitHub API for repos, and og:image plus text for everything else. It sends the image itself to the model.
- **The model:** Claude Code first, with images as base64 blocks and its WebSearch tool for discovery. If that fails, it falls back to the Gemini connector through the Sprites gateway, with images as `inline_data` and retries on 503/429. No API keys live on the Sprite.
- **Discovery:** keyless catalogs (iTunes, Open Library, GitHub, Wikipedia, Hacker News), so finds are real links with real cover art.
- **Robust:** it repairs sloppy JSON from the model, verifies every write, keeps a `.bak`, and never overwrites the portrait with a worse one. Errors are explained calmly, and work cut off by a restart is resumed.

## Setup in 5 steps

1. **Create a Sprite** and make its URL public:
   ```bash
   sprite create taste
   sprite url update --auth public -s taste
   sprite console -s taste
   ```
2. **Clone and set your secret** (inside the Sprite):
   ```bash
   git clone https://github.com/Hassanbil999/taste && cd taste
   cp .env.example .env      # then set TASTE_TOKEN to a long random secret
   ```
3. **Give it a model.** Log in to Claude Code once (`claude`, then `/login`), and/or allow the Gemini connector for this Sprite in the Fly.io dashboard. Check what it can use:
   ```bash
   python3 taste.py check
   ```
4. **Start it in the background:**
   ```bash
   setsid nohup python3 taste.py > taste.log 2>&1 &
   ```
   Open `https://<your-sprite>.sprites.app/?token=<your token>` once; the page remembers the token and removes it from the address bar.
5. **Load the extension.** Go to `chrome://extensions`, turn on Developer mode, choose **Load unpacked**, and pick the `extension/` folder. In its settings, enter your Sprite URL and token.

Running locally works the same way: `python taste.py`, then open `http://localhost:8080`.

## Tech

- **Python standard library only.** One file, `taste.py`; nothing to install. The page is plain HTML, CSS and JS in `web/`.
- **Fly.io Sprite** for hosting: always-on, persistent disk, public URL.
- **Sprites Gemini connector** as the fallback model; the gateway attaches the credentials.
- **Claude Code** as the main model, using your own subscription.
- **Server-sent events** for live updates, with `prefers-reduced-motion` respected.

## Privacy: your taste stays yours

- Your saves, portrait, chat and agent log live in `data/` on **your** Sprite. It's git-ignored and never sent anywhere except to the model you chose.
- No API keys are stored. Your token lives in `.env`, which is git-ignored.
- **Clear everything** (at the bottom of the portrait) wipes it all and keeps a backup on your Sprite. You can also remove single saves.
- The portrait and share card are public pages, so anyone with your Sprite URL can read them. Only someone with the token can save, chat or change anything.

## API

Every POST needs the header `X-Taste-Token`.

| | |
|---|---|
| `POST /save` `{url, title, text, image}` | saves something (returns 202; studied in the background) |
| `GET /api/profile` | the portrait as JSON, for Claude or other agents |
| `GET /api/state` · `GET /api/log` · `GET /events` | page state, agent runs, server-sent events |
| `GET /api/chat` · `POST /api/chat` `{text}` · `POST /api/chat/start` | talk to Taste (token) |
| `POST /api/feedback` `{id, verdict: like\|dislike\|clear}` | react to a find |
| `GET /share/{design,music,writing,shopping}` (+ `.txt`, `.json`) | read-only taste brief for a context (no token) |
| `POST /api/export` `{task}` → `{id, link}` · `GET /api/export/<id>` | brief for a custom task; the agent picks the traits |
| `POST /api/tags` `{item \| claim, tags}` | change the area tags on a save or a trait |
| `POST /api/agent/run` | run the agent now |
| `POST /api/items/delete` `{id}` · `POST /api/clear` `{confirm: true}` | remove one save / wipe everything |

## License

[MIT](LICENSE)
