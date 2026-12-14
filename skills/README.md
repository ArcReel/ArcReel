# ArcReel skills

ArcReel publishes its public Agent skills to [ArcReel/skills](https://github.com/ArcReel/skills) for lightweight installation:

```bash
npx skills add ArcReel/skills
```

- This directory is the source of truth for external-host-only `setup-arcreel-skills` and the [MIT License](LICENSE).
- All shared creative skills (`generate-script`, `generate-assets`, `generate-storyboard`, `edit-video`, `manage-project`, and `adapt-custom-endpoint`) along with their workflow references and visual review rubrics live as a single source of truth in `agent_runtime_profile/.agents/skills/`. `.github/workflows/sync-public-skills.yml` mirrors them directly into `ArcReel/skills` — they are deliberately not duplicated here.
