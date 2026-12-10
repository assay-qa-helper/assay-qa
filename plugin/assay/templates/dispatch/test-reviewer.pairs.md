---
subagent_type: assay:test-reviewer
model: sonnet
description: "Check possible duplicates of {key} for contradictions"
required_params: []
next_line: "Show the pairs report to the user verbatim. Dismissing or closing a mark, and retiring a rule, stay with the user."
---
Your first action, before anything else: run `assay dispatch bind {agent_run_id}` (Bash). Other tools are blocked until you do.

Invoke the assay:test-reviewer skill with the Skill tool first, then follow its Pairs mode section exactly. There is no story and no session in this run.

Check the open possible duplicates of project {project} for contradictions.

Context:
{params_block}

Read the pairs with `assay mark list --label possible_duplicate --status open --kind knowledge` and `assay mark show ID`.
Relabel only a pair that conflicts, with `assay mark relabel ID --contradiction --reason-file PATH --agent-run {agent_run_id}`,
quoting both rules, then open one question per relabelled pair (see the skill). You cannot dismiss or close marks,
retire, confirm, revise or propose knowledge; the user decides.
