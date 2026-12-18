# Effects mini edit test: HyperFrames vs Remotion

Test-only. Nothing here is wired into the daily AniDoc pipeline, and nothing uploads to YouTube.

Unlike the earlier title-card test, this one puts transitions and motion **on real footage**.
Both tools make the same 8-second edit (1080x1300, 30 fps), and FFmpeg makes a plain
hard-cut "before" version from the same three shots:

1. 0.0-2.2s: Shot A with a slow push-in. Hook words pop over the footage: WAIT / FOR THE / DROP.
2. 2.2-2.6s: whip-zoom transition into Shot B.
3. 2.6-4.8s: Shot B. Caption words pop in over the footage (THIS hits different);
   on the third word the shot punches in and shakes for a few frames.
4. 4.8-5.2s: slide-zoom transition into Shot C.
5. 5.2-8.0s: Shot C with a push-in, a big "GOJO?" name pop, and an end punch at 6.9s.

Footage: three pieces cut in CI from Big Buck Bunny (Wikimedia Commons, CC-BY 3.0),
cropped to portrait with FFmpeg. The film file itself is never committed.

## Run the test

Push to branch `feat/hook-card-compare` (the workflow starts on push), or use the
Actions tab when the workflow exists on the default branch.

The run saves `plain-before.mp4`, `hyperframes-effects-demo.mp4`,
`remotion-effects-demo.mp4`, and `compare-summary.txt` as artifacts.

## Folders

- `hyperframes/index.html` — one web page holding the three `<video>` shots.
  Render from that folder: `npx hyperframes render . --output ../out/hyperframes-effects-demo.mp4`
  (needs `footage/shot-*.mp4` inside the folder; CI copies them in)
- `remotion/` — a small React app using `OffthreadVideo`.
  Render: `npm install && npm run render`
  (needs the mp4s in `remotion/public/`; CI copies them in)
