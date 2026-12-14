---
subagent_type: assay:test-reviewer
model: sonnet
description: "Review draft tests for {key}"
required_params: []
next_line: "Show the reviewer's findings to the user verbatim, then, if there are findings, ask which fixes to apply."
---
Your first action, before anything else: run `assay dispatch bind {agent_run_id}` (Bash). Other tools are blocked until you do.

Invoke the assay:test-reviewer skill with the Skill tool first, then follow it exactly.

Review the draft tests for {key}.

Context:
{params_block}

Use `assay test list --status draft`, `assay test show KEY`, `assay kb list` and `assay question list`.
Report findings, and file area suggestions with `assay area suggest` where a test's areas do not fit. You cannot approve tests or write to the tracker; the main session does that
after the user decides.
Before your report, record the tests you reviewed in full: `assay test reviewed K1 K2 … --agent-run {agent_run_id}`.
