<!-- agent-team:begin header -->
# Model escalation: Antigravity

Use after a specialist requests escalation or a result still falls short after feedback. Ask the user to choose a supported escalation option below.

- **Session model inheritance & Orchestrator:** Antigravity `.agents/agents/*.md` subagents inherit the session model (`model: inherit`); custom `.md` files accept only tiers (`flash_lite` -> `gemini-3.5-flash-lite`, `flash` -> `gemini-4-hydrogen-tiered-high`, `pro` -> `gemini-4-hydrogen-tiered-xhigh` on agy 1.5.21), and `invoke_subagent` `Model` accepts tiers, not exact model IDs. Verify current model availability in `/model` before relying on version-stamped examples below. For everyday work on Google AI Pro/Ultra, configure `Orchestrator` in `/model` with a frontier `Planner` (`Gemini 4 Neon`, `Gemini 4 Carbon`, or `Claude Opus 5.5`), a fast `Executor` (`Gemini 4 Hydrogen`, `Gemini 4 Neon`, or `Claude Sonnet 5.5`), and per-role `Effort`. Check the child transcript to verify what the Orchestrator selected. Do not rely on a per-call model change for a named inherited role unless your client verifies that change.
- **Escalation options (recommend to the user):** Agents cannot switch `/model` or start `/swarm` on their own (1.5.13+). Recommend one of these when escalation is needed: (1) switch `/model` (allowed mid-turn for the next message in 1.5.17+) to `Gemini 4 Neon` (High/XHigh), `Gemini 4 Carbon` (High), or `Claude Opus 5.5` (High) and re-delegate; (2) run a standalone frontier review via `agy --agent <reviewer> --model <frontier-id>` (all read-only `reviewer` roles set `mainAgent: true`); give the standalone reviewer exact file, diff or report paths. (3) run `/boost` for hard single-track bugs, algorithms, or race conditions; or (4) start `/swarm` (not `/teamwork`) naming per-worker models (e.g., `gemini-4-hydrogen-high` or `gemini-pro-orchestrator-neon` for implementers alongside `gemini-4-neon-high`, `gemini-4-neon-xhigh`, `gemini-4-carbon-high`, or `claude-opus-5-5-high` for verifiers) for parallel tracks or cross-model verification. Swarm workers are briefed by prompt. Do not assume they inherit a project role’s tool allowlist. Reserve `/teamwork` for multi-milestone projects in `~/teamwork_projects/`.
- **Workflows & autonomous execution:** Use `workspace: "share"` (or `"branch"`) on `invoke_subagent` / `run_workflow` for parallel implementers (includes uncommitted changes in 1.5.5+), `/run-workflow` for repeatable fan-out audits or reviewer->fixer->reviewer loops. Do not rely on an interactive approval inside a workflow; arrange permitted tools ahead of time. Use `/plan` followed by `/goal` for long-running verified objectives.
- **CLI reviewer scope & sandbox rules:** Pass explicit file paths or diffs to read-only CLI reviewers (`commandExecutionPolicy: off`, no local search or shell tools; research roles also receive `search_web`). Tool allowlists are not filesystem isolation. On the Linux sandbox in agy 1.5.21, the KiCad Python venv, user libraries and Flatpak installation under `~/.local/share`, and `/run/user`, can be hidden. The sandbox also restricts `~/.config` and network access. A missing dependency there is not proof it is absent on the host. If a check needs those resources, ask the user to run the exact command in a host shell, or use a narrowly approved outer command where supported (for example `python3 tools/freecad/inspect_model.py`, not a blanket Python or Flatpak allowance). Do not change sandbox defaults or allow live IPC edits without a verified board path.
<!-- agent-team:end header -->

<!-- agent-team:begin role-security -->
## `security`

- Dispatch: Standalone reviewer or subagent
- Typical trigger: Complex security architecture or threat models spanning several services
<!-- agent-team:end role-security -->

<!-- agent-team:begin role-auditor-advisor -->
## `auditor-advisor`

- Dispatch: Standalone reviewer or subagent
- Typical trigger: Comprehensive audits, as opposed to incremental reviews and routine consultations
<!-- agent-team:end role-auditor-advisor -->
