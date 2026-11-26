---
subagent_type: general-purpose
description: "Run tests for {key}"
required_params: [test_keys, environment]
next_line: "Show the run summary to the user verbatim; offer a verdict review for any blocked or failed run."
---
Invoke the assay:test-executor skill with the Skill tool first, then follow it exactly.

Context:
{params_block}

Run only approved test versions. Never decide a PASS when you recorded an observation.
