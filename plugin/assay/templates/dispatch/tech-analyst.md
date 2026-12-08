---
subagent_type: assay:tech-analyst
model: opus
description: "Technical analysis for {key}"
required_params: []
next_line: "Show the analyst's summary, open questions and proposed knowledge to the user; the user decides what to confirm."
---
Your first action, before anything else: run `assay dispatch bind {agent_run_id}` (Bash). Other tools are blocked until you do.

Invoke the assay:tech-analyst skill with the Skill tool first, then follow it exactly.

Establish code truth for {key}: how the affected area works today, and what the change under review does.
With mode `pr`, judge only the pull request named by `change` and draft the verdict as a PR comment.

Context:
{params_block}

Follow the assay:tech-analyst skill in the mode given above (`impact` when none is given). Repositories come from `assay project show`
(`settings.code.repos`). Read them through refs only and never change them. Save the analysis with
`assay source add --kind code` (in `pr` mode also `assay artifact save --kind pr_check` for the comment draft) and return the summary. In `impact` mode also propose knowledge citing
it; in `pr` mode propose none and return the PR comment draft in full with its path.
