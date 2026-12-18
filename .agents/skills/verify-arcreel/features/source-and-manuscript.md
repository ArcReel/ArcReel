# Source intake and episode manuscript

Source intake and episode manuscript let a creator either import a full novel/screenplay to slice into episodes or jump straight into Episode 1, author or edit shots in the Script stage, trace shots back to persistent Unicode source anchors, and inspect revision history.

## Sub-features

- `source-welcome` shows the two-path blank-project canvas (import full source vs. start Episode 1 directly) with inline Story Overview.
- `source-import-and-slice` imports source text (`book.txt`), displays remaining un-sliced word count, and slices Episode 1 with source attribution.
- `episode-manual-shot` creates Episode 1, authors a shot in Script, persists across reload, and records a revision entry.
- `manuscript-anchor-highlight` creates a shot from selected episode source text and jumps back to the shot card from Compare (`对照`) view.

## How to get to it (user POV)

- Open a blank project at `/app/studio/:project` (auto-redirects to `/app/studio/:project/source`).
- Click `原文与分集` in the Studio sidebar (`[data-testid="studio-sidebar"]`) from any project view.
- Click `直接新建第 1 集` on the blank welcome canvas or `新建一集` in the sidebar to enter `/app/studio/:project/episodes/1/script`.

## Driving it with agent-browser

Preconditions:

- Isolated instance is running at `$BASE_URL` and `doctor.py` exits `0`.
- Onboarding is dismissed (`curl -sf -X POST "$BASE_URL/api/v1/onboarding/seen" -H "Content-Type: application/json" -d '{}'`).
- A blank project `verify-src` exists (`curl -sf -X POST "$BASE_URL/api/v1/projects" -H "Content-Type: application/json" -d '{"name":"verify-src","title":"验证原文项目","content_mode":"narration","generation_mode":"storyboard"}'`).

- **Open blank project welcome canvas.** Run `agent-browser --session "$SESSION" open "$BASE_URL/app/studio/verify-src"`. URL redirects to `/app/studio/verify-src/source`. Both the import drop/paste area and `直接新建第 1 集` button are visible inside `[data-testid="studio-stage"]`, and the 3-stage top bar (`脚本 / 分镜 / 剪辑`) is absent while zero episodes exist.
- **Capture welcome proof.** Run `agent-browser --session "$SESSION" snapshot -i > "$EVIDENCE_DIR/source-welcome.aria.txt"` and `agent-browser --session "$SESSION" screenshot "$EVIDENCE_DIR/source-welcome-light.png"`.
- **Start Episode 1 directly.** Run `agent-browser --session "$SESSION" find role button click --name "直接新建第 1 集"` and `agent-browser --session "$SESSION" wait 800`. URL moves via SPA navigation to `/app/studio/verify-src/episodes/1/script`, the stage navigation (`阶段`) appears with `脚本` / `分镜` / `剪辑`, and `直接手写第一镜` is enabled.
- **Author and persist Shot 1.** Click `直接手写第一镜` (`agent-browser --session "$SESSION" find role button click --name "直接手写第一镜"`), fill the three textboxes (`agent-browser --session "$SESSION" find role textbox fill --name "旁白原文" "<text>"`, `"分镜图提示词"`, `"视频提示词"`), then click `保存`. Article `E1S01` appears and the revision history button increments to `修订历史 #2`.
- **Confirm persistence across reload and API.** Run `agent-browser --session "$SESSION" reload`, confirm `article "E1S01"` remains in `snapshot -i`, and verify `curl -sf "$BASE_URL/api/v1/projects/verify-src/scripts/episode_1.json"` returns `revision >= 2` with `script.segments[0]` (narration mode; drama/dialogue mode uses `script.scenes`) matching `segment_id: "E1S01"` and the saved prompt fields.
- **Proof.** Save `agent-browser --session "$SESSION" screenshot "$EVIDENCE_DIR/script-e1s01-light.png"` and verify `agent-browser --session "$SESSION" errors` is empty.

## Gotchas

- Once Episode 1 exists, returning to `原文与分集` hides `直接新建第 1 集`; use the sidebar's `新建一集` button to add more episodes.
- Source anchor offsets are persisted as Unicode codepoints (not UTF-16 code units); include non-BMP characters (such as `🌧`) and duplicate paragraphs when testing anchor selection.
- Saving a shot while another tab/request incremented `revision` returns HTTP `409` and preserves the local draft until the user rebases (`基于此版`).
- On `source` welcome canvas, clicking `直接新建第 1 集` while inline Story Overview has unsaved edits opens an `alertdialog` leave guard; save or confirm before asserting URL change.
