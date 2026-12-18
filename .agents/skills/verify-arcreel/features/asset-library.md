# Global and project asset library

Asset library lets a creator browse, edit, and organize reusable characters, scenes, props, and products at `/app/assets`, and apply any global asset directly into a project's `/app/studio/:project/assets` workspace.

## Sub-features

- `asset-lib-inspect-edit` opens an asset in the right inspector drawer, edits its description, and persists across reload.
- `asset-lib-apply-project` applies a global asset (including its reference image) to a target project via the modal dialog.
- `project-asset-appearances` displays project-level assets independently of episodes and preserves return-to-episode bookmarks.

## How to get to it (user POV)

- Click `资产` in the global top bar (`[data-testid="lobby-topbar"]`) or visit `/app/assets`.
- Inside a project, click `项目资产` in the Studio sidebar to open `/app/studio/:project/assets`.

## Driving it with agent-browser

Preconditions:

- Isolated instance is running at `$BASE_URL` and `doctor.py` exits `0`.
- Onboarding is dismissed, a target project `verify-assets-target` exists, and a global character asset `沈砚` has been created **with a valid reference PNG** (via UI upload or `curl -sf -X POST "$BASE_URL/api/v1/assets" -F type=character -F name=沈砚 -F "description=旧书店掌柜" -F image=@frontend/public/android-chrome-192x192.png`).

- **Open global asset library.** Run `agent-browser --session "$SESSION" open "$BASE_URL/app/assets"` and `agent-browser --session "$SESSION" snapshot -i`. The card button named `沈砚` is visible.
- **Edit in inspector and persist.** Click `沈砚` (`agent-browser --session "$SESSION" find role button click --name "沈砚"`). The complementary drawer opens. Fill the `描述` field with an updated description, click `保存`, reload (`agent-browser --session "$SESSION" reload`), reopen `沈砚`, and confirm the updated description is shown. Press `Escape` to close the drawer.
- **Apply to target project.** Open `「沈砚」的更多操作` → `应用到项目…`. In dialog `把「沈砚」应用到项目`, open the `目标项目` combobox, select the target project title, and click `应用`. The dialog closes without errors.
- **Confirm project asset persistence.** Navigate to `/app/studio/verify-assets-target/assets`, confirm `沈砚` renders, reload, and verify `curl -sf "$BASE_URL/api/v1/projects/verify-assets-target"` contains the updated description and a non-empty `character_sheet` path.
- **Proof.** Save `agent-browser --session "$SESSION" screenshot "$EVIDENCE_DIR/asset-library-light.png"` and `agent-browser --session "$SESSION" snapshot -i > "$EVIDENCE_DIR/asset-library.aria.txt"`. Confirm `errors` is empty.

## Gotchas

- Global assets default to showing all asset types; do not assume a category filter is preselected.
- Clicking `项目资产` works even when a project has zero episodes (`source` / `assets` are project-level views).
- Applying an asset requires at least one non-deleted project; otherwise the dialog displays the empty-project hint instead of a target combobox.
