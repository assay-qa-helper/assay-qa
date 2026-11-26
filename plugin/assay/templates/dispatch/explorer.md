---
subagent_type: assay:explorer
description: "Explore the app for {key}"
required_params: [focus]
next_line: "Show the explorer's observations and new questions to the user verbatim."
---
Explore the application for {key} and record what you observe.

Context:
{params_block}

Follow the assay:explorer skill. Only one browser agent runs at a time.
