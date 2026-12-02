<!-- agent-team:begin header -->
# Model escalation: Claude Code

Use after a specialist requests escalation or a result still falls short after feedback. An arrow means try the first override before the second. If the final step falls short, report it.

When escalation is warranted, set the subagent's `model` and `effort` to the listed values if the client exposes them. Verify the resolved model and report any effort you cannot observe. Use native `.claude/skills` copies. Static reviewers do not get Bash. If the client omits Grep or Glob, pass explicit paths rather than adding shell access.
<!-- agent-team:end header -->

<!-- agent-team:begin role-security -->
## `security`

- Default: `opus`, high
- Escalation: `fable`, high
- Typical trigger: Complex security architecture or threat models spanning several services
<!-- agent-team:end role-security -->

<!-- agent-team:begin role-auditor-advisor -->
## `auditor-advisor`

- Default: `opus`, high
- Escalation: `opus`, xhigh → `fable`, high
- Typical trigger: Comprehensive audits, as opposed to incremental reviews and routine consultations
<!-- agent-team:end role-auditor-advisor -->
