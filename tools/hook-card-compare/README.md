# Opening hook card test: HyperFrames vs Remotion

Test-only. Nothing here is wired into the daily AniDoc pipeline, and nothing uploads to YouTube.

Both folders make the **same** card so the comparison is fair:

- Size: 1080x1300, 30 fps, 3 seconds (the daily convo Short size in `edit/convo.py`)
- Words: "Who is / GOJO? / Explained in 20 seconds"
- Look: dark background, big Montserrat ExtraBold words, red accent

## Run the test

On GitHub: Actions tab → "Hook Card Compare (TEST ONLY)" → Run workflow (choose branch `feat/hook-card-compare`).

The run saves both MP4s as artifacts, plus `compare-summary.txt` with each render time,
file size, duration, resolution and frame rate.

## Folders

- `hyperframes/index.html` — one web page. Render from that folder: `npx hyperframes render . --output ../out/hyperframes-hook-card.mp4`
- `remotion/` — a small React app. Render: `npm install && npm run render`

## After the test

Pick the winner, then delete the loser folder and the `if:` branch guard in the workflow
before any real integration. The winner would be added behind a switch, never replacing
the proven daily path in one jump.
