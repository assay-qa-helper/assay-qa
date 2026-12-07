---
subagent_type: assay:test-executor
model: sonnet
effort: medium
description: "Run tests for {key}"
required_params: [environment]
next_line: "Show the run summary to the user verbatim; offer a verdict review for any blocked or failed run."
---
Your first action, before anything else: run `assay dispatch bind {agent_run_id}` (Bash). Other tools are blocked until you do.

Invoke the assay:test-executor skill with the Skill tool first, then follow it exactly.

Context:
{params_block}

Official runs come with `execution`; trial runs come with `round`, `test_keys` and mode `trial` (every trial run passes `--round <round>`).

Run only approved test versions. Never decide a PASS when you recorded an observation.
