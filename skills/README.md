# ArcReel skills

Connect an external Agent to [ArcReel](https://github.com/ArcReel/ArcReel). In the workspace where you want to use the Agent, run

```bash
npx skills add ArcReel/skills
```

Select the skills for your host. Run `setup-arcreel-skills` with your instance's `/mcp` URL and access token. Keep the token out of version control. A successful `list_projects` call verifies the connection, even if the list is empty.

ArcReel also includes these skills in the workbench.

| Skill | When to use it |
| --- | --- |
| `generate-script` | Start with an idea, split source text into episodes or revise a script. |
| `generate-assets` | Define characters, looks, locations, props and products, then review their reference images. |
| `generate-storyboard` | Plan grids, generate images or video and resume interrupted tasks. |
| `edit-video` | Review footage, edit a timeline and export a video or Jianying draft. |
| `skill-creator` | Create a reusable skill package or refine an existing one. |
| `adapt-custom-endpoint` | Validate and test a custom image or video endpoint. |

The [distribution mirror](https://github.com/ArcReel/skills) syncs on release. Contribute changes to the [setup skill and package metadata](https://github.com/ArcReel/ArcReel/tree/main/skills) or [shared skills](https://github.com/ArcReel/ArcReel/tree/main/agent_runtime_profile/.agents/skills) in ArcReel.

[MIT License](LICENSE)
