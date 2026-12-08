# Agent notes for JobPilot

- Architecture rule: `.cursor/rules/jobpilot.mdc`
- Skill for broken applies: `.cursor/skills/debug-apply-adapter/SKILL.md`
- Prefer FormEngine + adapters over multi-step LLM browser agents
- Secrets in `.env`; human-editable data in `config/`
- Default `DRY_RUN=true` — never live-submit unless the user asks
