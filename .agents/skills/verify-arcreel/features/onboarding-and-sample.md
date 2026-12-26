# First-run onboarding and sample project

First-run onboarding guides a new creator through three live milestones via a non-blocking bottom-right checklist, lets them explore a zero-cost editable sample project with an interactive workbench tour, remembers dismissal across reloads, and can be replayed anytime from Settings → About.

## Sub-features

- `onboarding-checklist-auto` displays the non-blocking bottom-right checklist (`快速上手`, 3 milestones) automatically once per session on a fresh lobby when `seen` is `false`.
- `onboarding-sample-project` launches a real editable sample project (`雨夜站台（示例）`, project ID `arcreel-sample`) from the empty lobby and starts the interactive workbench tour.
- `onboarding-dismiss-and-replay` persists dismissal via `隐藏引导` (`POST /api/v1/onboarding/seen`) and re-opens the checklist from `/app/settings?section=about` (`重看引导`).

## How to get to it (user POV)

- Visit `/app/studio` on a fresh instance (without calling `POST /api/v1/onboarding/seen`) to see the bottom-right `快速上手` checklist and the empty-lobby `打开示例项目` button.
- Click `快速上手` in the Studio sidebar while onboarding is still active (before dismissing), or click `重看引导` under Settings → `关于` (`/app/settings?section=about`) to re-open the checklist at any time even after dismissal.

## Driving it with agent-browser

Preconditions:

- Isolated instance is running at `$BASE_URL` and `doctor.py` exits `0`.
- Do **not** call `POST /api/v1/onboarding/seen` before this flow (`GET "$BASE_URL/api/v1/onboarding/status"` returns `{"seen":false}`).

- **Verify auto-opened checklist on empty lobby.** Run `agent-browser --session "$SESSION" open "$BASE_URL/app/studio"` and `agent-browser --session "$SESSION" wait '[data-testid="lobby-topbar"]'`. Confirm `.sg-onboarding-checklist` renders with `快速上手 0/3`, the three milestone buttons, and `隐藏引导`, while `打开示例项目` and `新建项目` remain clickable (no full-screen blocking modal).
- **Open the editable sample project and tour.** Run `agent-browser --session "$SESSION" find role button click --name "打开示例项目"` and `agent-browser --session "$SESSION" wait '[data-onboarding="studio-stages"]'`. URL moves to `/app/studio/arcreel-sample/episodes/1/script`, the interactive tour popover (`.sg-onboarding-popover`, title `创作阶段`) appears, `GET "$BASE_URL/api/v1/onboarding/progress"` reports `sample_project: "arcreel-sample"` with `has_project: false`, and `GET "$BASE_URL/api/v1/projects"` includes `arcreel-sample`. Close the tour via `agent-browser --session "$SESSION" find role button click --name "关闭引导"`.
- **Dismiss checklist and confirm persistence.** Return to lobby (`agent-browser --session "$SESSION" find role link click --name "返回所有项目"`), open the collapsed launcher if needed (`find role button click --name "快速上手"`), click `隐藏引导`, and wait briefly (`wait 400`) for `POST /api/v1/onboarding/seen` to settle. Verify `curl -sf "$BASE_URL/api/v1/onboarding/status"` returns `{"seen":true}` and reloading `/app/studio` does not re-show the checklist.
- **Replay from Settings → About.** Open `$BASE_URL/app/settings?section=about`, click `重看引导`, confirm `.sg-onboarding-checklist` re-appears, then dismiss with `隐藏引导`.
- **Proof.** Capture 2× screenshots (`$EVIDENCE_DIR/onboarding-lobby-light.png`, `$EVIDENCE_DIR/onboarding-sample-light.png`) and ARIA snapshot (`$EVIDENCE_DIR/onboarding-lobby.aria.txt`). Confirm `agent-browser --session "$SESSION" errors` is empty.

## Gotchas

- The checklist auto-collapses to its bottom-right launcher (`快速上手 0/3`) when entering a project workbench; on returning to the lobby, click `快速上手` before clicking `隐藏引导`.
- The sample project does not count as a user-created project in `GET /api/v1/onboarding/progress` (`has_project` remains `false` until a non-sample project is created).
- On `--auth` instances, onboarding status is not fetched and the checklist does not mount until after sign-in.
