# Global and project asset library

Asset library lets a creator browse, edit, and organize reusable characters, scenes, and props under the `资产` view of `/app/assets` (`/app/assets?library=assets`, alongside the default `素材` Material Library), and apply any global asset directly into a project's `/app/studio/:project/assets` workspace (where `ad` projects also support project-scoped `products`).

## Sub-features

- `asset-lib-inspect-edit` opens an asset in the right inspector drawer, edits its description, and persists across reload.
- `asset-lib-apply-project` applies a global asset (including its reference image) to a target project via the modal dialog.
- `project-asset-appearances` displays project-level assets independently of episodes and preserves return-to-episode bookmarks.

## How to get to it (user POV)

- Click `素材库` in the global top bar (`[data-testid="lobby-topbar"]`) to open `/app/assets`, then switch the segmented control from `素材` to `资产` (or visit `/app/assets?library=assets` directly).
- Inside a project, click `项目资产` in the Studio sidebar to open `/app/studio/:project/assets`.

## Driving it with agent-browser

Preconditions:

- Isolated instance is running at `$BASE_URL` and `doctor.py` exits `0`.
- Onboarding is dismissed, a target project `verify-assets-target` exists, and a global character asset `沈砚` has been created **with a valid reference PNG** (via UI upload or `curl -sf -X POST "$BASE_URL/api/v1/assets" -F type=character -F name=沈砚 -F "description=旧书店掌柜" -F image=@frontend/public/android-chrome-192x192.png`).

- **Open global asset library.** Run `agent-browser --session "$SESSION" open "$BASE_URL/app/assets"` (lands on `素材` Material Library by default), click `agent-browser --session "$SESSION" find role button click --name "资产" --exact` (or open `$BASE_URL/app/assets?library=assets` directly), and run `agent-browser --session "$SESSION" snapshot -i`. The card button named `沈砚` is visible.
- **Edit in inspector and persist.** Open `沈砚` via keyboard activation (`agent-browser --session "$SESSION" focus 'button[aria-label="沈砚"]'` then `agent-browser --session "$SESSION" press Enter`) or via `「沈砚」的更多操作` → `编辑`. Wait for `aside[aria-label="沈砚"]`, fill the `描述` field with an updated description, click `保存` (`--exact`), reload (`agent-browser --session "$SESSION" reload`), reopen `沈砚`, and confirm the updated description is shown. Press `Escape` to close the drawer.
- **Apply to target project.** Open `「沈砚」的更多操作` → `应用到项目…`. In dialog `把「沈砚」应用到项目`, open the `目标项目` combobox, select the target project title, and click `应用` (`--exact`). The dialog closes without errors.
- **Confirm project asset persistence.** Navigate to `/app/studio/verify-assets-target/assets`, wait for `[data-asset="character/沈砚"]`, reload, and verify `curl -sf "$BASE_URL/api/v1/projects/verify-assets-target"` contains `project.characters["沈砚"]` with the updated `description` and a non-empty `character_sheet` path.
- **Proof.** Save `agent-browser --session "$SESSION" screenshot "$EVIDENCE_DIR/asset-library-light.png"` and `agent-browser --session "$SESSION" snapshot -i > "$EVIDENCE_DIR/asset-library.aria.txt"`. Confirm `errors` is empty.

## Gotchas

- Bare `/app/assets` opens the Material Library (`素材`) by default; use `/app/assets?library=assets` or click the `资产` segmented button (`--exact`) to view the global asset library.
- Global asset cards use a stretched `::after` pseudo-element on the title button, causing `agent-browser find role button click --name "<name>"` to fail with a covering-element error; use `focus 'button[aria-label="<name>"]'` + `press Enter` (or open `编辑` from the card's `更多操作` menu).
- Global assets support `character`, `scene`, and `prop` (defaulting to all types without a preselected category filter); `product` assets exist only at project scope.
- Clicking `项目资产` works even when a project has zero episodes (`source` / `assets` are project-level views). The return-to-episode bookmark (`[data-testid="studio-return"]`, `返回原处`) is pushed when jumping to an asset via in-shot focus or the legacy `/episodes/:n/assets` redirect, not when clicking `项目资产` directly from the sidebar.
- Applying an asset requires at least one non-deleted project; otherwise the dialog displays the empty-project hint instead of a target combobox.
