# Taste

Taste learns your taste from one keyboard shortcut on anything you like anywhere online (designs, posts, articles, code) and builds a taste profile that you own, instead of one locked inside Instagram or TikTok.

It runs on a [Fly.io Sprite](https://fly.io/sprites) and uses Sprites connectors (the model connector, plus Apify to read pages and Pinecone to remember, when added). It can build you a web page in your own style on request.

Built for Fly.io Hacksgiving 2026.

## How it works
1. Chrome extension: press **Ctrl+Shift+S** (Mac: Cmd+Shift+S), or right-click → **Add to Taste**.
2. The page URL, your selected text and image go to the Taste agent on your Sprite. It answers instantly; the learning happens in the background.
3. The agent reads the page (Apify connector, or a plain fetch), asks the model (Claude Code on the Sprite, falling back to the Gemini connector) what you liked about it, and updates your taste profile, palette and style words.
4. Open your Sprite URL to see the profile update live. Type "build me a page..." and Taste builds one in your style, with a live link.

No API keys live on the Sprite: the Sprites gateway attaches the credentials.

## Run on a Sprite
```bash
sprite create taste
sprite url update --auth public -s taste
sprite console -s taste
# inside the Sprite:
git clone https://github.com/Hassanbil999/taste && cd taste
claude                          # log in to Claude Code once (Taste uses it as the model)
python3 taste.py check          # lists the connectors it can see (Gemini is the fallback)
TASTE_TOKEN=pick-a-secret python3 taste.py
```
Then load `extension/` in Chrome (chrome://extensions → Developer mode → Load unpacked) and paste your Sprite URL and token in its settings.

## API
All POSTs need the header `X-Taste-Token: <TASTE_TOKEN>` and return `202` right away; the work runs in the background.
- `POST /save` `{url, title, text, image}` → `{ok, queued, item}` (item status: `pending` → `done` / `error`)
- `POST /build` `{ask}` → `{ok, queued, link}` (the page shows "building..." and fills itself in)
- `GET /api/profile` (for Claude or other agents)
