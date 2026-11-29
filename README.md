# Taste

Taste is an agent that keeps a **living portrait of your taste**, a deep picture of who you are across everything you like, and acts on it. It's yours, not locked inside Instagram or TikTok.

Press one shortcut on anything you love online: an image, an article, a passage of text, a video, a song, a product, a repo, a person. Taste studies what you like about it (colours, style, mood, ideas, tone, values, era, vibe) and keeps rewriting your portrait. Every claim it makes links to the saves behind it.

It runs on a [Fly.io Sprite](https://fly.io/sprites). Built for Fly.io Hacksgiving 2026.

## What it does
- **The portrait** (`/`): a one-paragraph "who you are", sections (Visual, Ideas, Sound, Words, Things, People), your palette, patterns it noticed ("you keep choosing calm over loud"), dislikes, and how your taste has moved over time. It updates live with server-sent events and gentle animations, and respects `prefers-reduced-motion`.
- **Its own agent loop**: every few hours (default 3, `TASTE_AGENT_HOURS`), Taste decides what is most worth doing, then works with tools until it's done. It can search the web, read pages, look at your saves again, note contradictions or gaps, ask you one question, add finds, and rewrite the portrait. Every decision and its reason goes on the **agent log** (`/log`).
- **"Taste found this for you"**: up to 5 finds a day across different kinds, each with why it fits. Your "Yes, more" or "Not me" feeds back into the portrait.
- **Talk to Taste**: a chat panel. On your first visit it asks a few questions. Correct it ("not minimal, just calm") and it remembers what you said and why. History is kept in `data/chat.json`.
- **Share card** (`/card`, `/card.svg`): your portrait as a link card, or download it as an image.
- **Robust**: it repairs sloppy model JSON, checks every write and keeps a backup, so the profile can't be corrupted. Errors are explained calmly. *Clear everything* keeps a backup in `data/`.

## The model
**Claude Code** (the `claude` CLI on the Sprite, your own login) is the model. Images are sent to it as real image blocks, and its WebSearch tool powers discovery. If it's unavailable, Taste falls back to the **Gemini connector** through the Sprites gateway: images go as `inline_data`, it retries busy models on 503/429, and web search uses Google Search grounding. No API keys live on the Sprite.

## How saving works
1. Chrome extension: press **Ctrl+Shift+S** (Mac: Cmd+Shift+S), or right-click and choose **Add to Taste**. Browser pages (`chrome://`, `chrome-extension://`) are skipped.
2. Taste replies instantly, then works in the background. It reads the page (oEmbed for YouTube, Vimeo, Spotify and SoundCloud, the GitHub API for repos, og:image and text for everything else) and looks at the image.
3. The portrait page shows a "studying…" card, then the portrait updates.

## Run on a Sprite
```bash
sprite create taste
sprite url update --auth public -s taste
sprite console -s taste
# inside the Sprite:
git clone https://github.com/Hassanbil999/taste && cd taste
claude                          # log in once (/login). Taste uses Claude Code as its model
python3 taste.py check          # shows whether Claude Code and the Gemini connector work
TASTE_TOKEN=pick-a-secret setsid nohup python3 taste.py > taste.log 2>&1 &
```
Open `https://<your-sprite>.sprites.app/?token=pick-a-secret` once. The page remembers the token.
Then load `extension/` in Chrome (chrome://extensions, turn on Developer mode, Load unpacked) and enter your Sprite URL and token in its settings.

Python standard library only. Nothing to install.

## API
Every POST needs the header `X-Taste-Token`.
- `POST /save` `{url, title, text, image}` returns `202` and Taste studies it in the background
- `GET /api/profile`: the portrait as JSON, for Claude or other agents
- `GET /api/state`, `GET /api/log`, `GET /api/chat` (token), `GET /events` (server-sent events)
- `POST /api/chat` `{text}`, `POST /api/chat/start`, `POST /api/feedback` `{id, verdict}`
- `POST /api/agent/run`, `POST /api/items/delete` `{id}`, `POST /api/clear` `{confirm: true}`
