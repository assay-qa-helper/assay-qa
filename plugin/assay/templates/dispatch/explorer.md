---
subagent_type: assay:explorer
model: sonnet
effort: high
description: "Explore the app for {key}"
required_params: []
next_line: "Show the explorer's observations, new questions and anomalies (with the checks it could not make) to the user verbatim."
---
Your first action, before anything else: run `assay dispatch bind {agent_run_id}` (Bash). Other tools are blocked until you do.

Invoke the assay:explorer skill with the Skill tool first, then follow it exactly.

Explore the application for {key} (story mode takes `goal`, or `focus` in older prompts) and record what you observe.

Context:
{params_block}

Follow the assay:explorer skill — story mode, or survey mode when `mode: survey` and an `exploration_id`
are given (then `{key}` is the project being surveyed, `goal`, when given, is what the user wants learned, and
`areas`, when given, are the known areas that match it, to claim first; an older prompt may give `focus` instead).
While you explore, record what is odd (errors, slowness, passive security signs, anything else strange) as
anomalies, as the skill's "Notice what is odd" says: `assay anomaly record --file <file> --agent-run {agent_run_id}`.
