# Project lobby and archive

Project lobby lets a creator create a new project from multiple starting paths, search or filter projects, export a project archive ZIP, re-import a backup with duplicate-ID conflict handling, and manage soft-deleted projects in Settings.

## Sub-features

- `lobby-create-blank` creates a new blank project from the lobby dialog and lands on `/app/studio/:project/episodes/1/script`.
- `lobby-archive-export` exports a project ZIP backup from the project card menu.
- `lobby-archive-import` imports a backup ZIP from the New Project dialog and resolves duplicate project IDs.
- `lobby-trash-restore` moves a deleted project to Settings → Storage & Trash (`?section=deleted-projects`) and restores or purges it.

## How to get to it (user POV)

- Open `/app/studio` (root `/` and `/app` redirect here).
- Click the top-bar `项目` navigation item from Assets or Settings.
- Choose `新建项目` in the lobby header to open the creation and backup-import dialog.
- Open a project card's `「<标题>」的更多操作` menu for export or delete.

## Driving it with agent-browser

Preconditions:

- Isolated instance is running at `$BASE_URL` and `doctor.py` exits `0`.
- Onboarding tour is dismissed (`curl -sf -X POST "$BASE_URL/api/v1/onboarding/seen" -H "Content-Type: application/json" -d '{}'`).

- **Open lobby.** Visit `$BASE_URL/app/studio`. Run `agent-browser --session "$SESSION" open "$BASE_URL/app/studio"` and `agent-browser --session "$SESSION" snapshot -i`. The top bar (`[data-testid="lobby-topbar"]`) and `新建项目` button are visible.
- **Create a blank project.** Open the dialog, pick the blank start path, enter title `验证测试项目`, and submit. Run `agent-browser --session "$SESSION" find role button click --name "新建项目"`, inspect `snapshot -i` for the blank-start tab/button and title input, fill `验证测试项目`, and click the primary create button. The URL transitions to `/app/studio/<project>/episodes/1/script` (blank dialog creation intentionally pre-creates Episode 1; for the zero-episode welcome canvas at `/source`, create a zero-episode project via API or delete all episodes).
- **Confirm persistence on lobby return.** Click the top-left back/home button to return to `/app/studio`, reload with `agent-browser --session "$SESSION" reload`, and verify `curl -sf "$BASE_URL/api/v1/projects"` contains `验证测试项目`.
- **Export and conflict-safe import.** From the project card menu (`「验证测试项目」的更多操作`), choose `导出` → `全部数据` → `导出` to save a ZIP, then open `新建项目` → `从备份导入` → `选择备份文件` with that ZIP. An alertdialog titled `项目 ID 已存在` appears instead of silently overwriting the original project.
- **Proof.** Capture 2× screenshots and ARIA snapshot: `agent-browser --session "$SESSION" snapshot -i > "$EVIDENCE_DIR/lobby.aria.txt"` and `agent-browser --session "$SESSION" screenshot "$EVIDENCE_DIR/lobby-light.png"`. Check `agent-browser --session "$SESSION" errors` is empty.

## Gotchas

- Creating a project with `小说` or `剧本` start requires both a title and source text/file; the primary button stays disabled until both are supplied.
- The `灵感共创` start path stays disabled on a cold-start instance until at least one embedded Agent is configured.
- Soft-deleted projects live in `/app/settings?section=deleted-projects`, not inside the lobby grid.
- Exporting a project whose episode has no generated script shows an `导出诊断` dialog after download; close it before driving further lobby controls.
