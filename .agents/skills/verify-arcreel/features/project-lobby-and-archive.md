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
- Choose `新建项目` (centered in the empty lobby alongside `打开示例项目` when zero projects exist, or in the lobby header once at least one project exists) to open the creation and backup-import dialog.
- Open a project card's `「<标题>」的更多操作` menu for export or delete.

## Driving it with agent-browser

Preconditions:

- Isolated instance is running at `$BASE_URL` and `doctor.py` exits `0`.
- Onboarding tour is dismissed (`curl -sf -X POST "$BASE_URL/api/v1/onboarding/seen" -H "Content-Type: application/json" -d '{}'`).

- **Open lobby.** Visit `$BASE_URL/app/studio`. Run `agent-browser --session "$SESSION" open "$BASE_URL/app/studio"` and `agent-browser --session "$SESSION" snapshot -i`. The top bar (`[data-testid="lobby-topbar"]`) and `新建项目` button are visible.
- **Create a blank project.** Open the dialog, pick the blank start radio, enter title `验证测试项目`, and submit. Run `agent-browser --session "$SESSION" find role button click --name "新建项目"`, select `agent-browser --session "$SESSION" find role radio click --name "空白项目"`, fill `agent-browser --session "$SESSION" find role textbox fill --name "项目标题" "验证测试项目"`, and click `agent-browser --session "$SESSION" find role button click --name "创建空白项目"`. The URL transitions to `/app/studio/<project>/episodes/1/script` (blank dialog creation intentionally pre-creates Episode 1; for the zero-episode welcome canvas at `/source`, create a zero-episode project via API or delete all episodes).
- **Confirm persistence on lobby return.** Click the top-left back link (`agent-browser --session "$SESSION" find role link click --name "返回所有项目"`) to return to `/app/studio`, reload with `agent-browser --session "$SESSION" reload`, and verify `curl -sf "$BASE_URL/api/v1/projects"` contains `验证测试项目`.
- **Export and conflict-safe import.** From the project card menu (`「验证测试项目」的更多操作`), choose `导出`, select `全部数据` (click its `<label>` or focus + `Space`), and click `导出` to trigger the ZIP download. Dismiss the expected `导出诊断` modal (`关闭`) if Episode 1 has no script yet. Then open `新建项目` → `find role radio click --name "从备份导入"` and upload the exported ZIP via `agent-browser --session "$SESSION" upload 'input[aria-label="导入项目 ZIP 文件"]' "<path-to-zip>"`. An alertdialog titled `项目 ID 已存在` appears with `取消`, `自动重命名导入`, and `覆盖现有项目` instead of silently overwriting the original project; click `取消` (or `自动重命名导入`) to close it before driving further lobby controls.
- **Soft-delete and restore/purge from Trash.** From the card menu, click `删除` → confirm `删除项目` in the alertdialog, and verify the project leaves `/app/studio` and appears in `GET "$BASE_URL/api/v1/deleted-projects"`. Open `$BASE_URL/app/settings?section=deleted-projects` (heading `已删除项目`), click `恢复「验证测试项目」` and confirm it reappears in `GET "$BASE_URL/api/v1/projects"` (to verify permanent deletion instead, click `彻底删除「验证测试项目」` → confirm `彻底删除项目` and verify removal from `GET "$BASE_URL/api/v1/deleted-projects"`).
- **Proof.** Capture 2× screenshots and ARIA snapshot: `agent-browser --session "$SESSION" snapshot -i > "$EVIDENCE_DIR/lobby.aria.txt"` and `agent-browser --session "$SESSION" screenshot "$EVIDENCE_DIR/lobby-light.png"`. Check `agent-browser --session "$SESSION" errors` is empty.

## Gotchas

- Creating a project with `小说` or `已有剧本` start requires both a title and source text/file; the primary button stays disabled until both are supplied.
- The `一句灵感` start radio is selectable on a cold-start instance, but its primary submit button (`创建并开始构思`) stays disabled and shows an inline `配置 Agent` link (`/app/settings?section=arcreel-agent`) until at least one embedded Agent is configured.
- In `选择导出范围`, the `全部数据` custom radio input is covered by a `::after` pseudo-element, so direct `find role radio click` fails in `agent-browser`; click its label/text or focus and press `Space`.
- When two projects share the same title (for example after `自动重命名导入`), the card menu trigger disambiguates them as `「<标题>（<project-id>）」的更多操作`.
- Soft-deleted projects live in `/app/settings?section=deleted-projects`, not inside the lobby grid.
- Exporting a project whose episode has no generated script shows an `导出诊断` dialog after download; close it before driving further lobby controls.
