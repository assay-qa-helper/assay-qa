---
project: "ACME"
key: "ACME-D1"
version: 1
session: "ACME-W1"
author: "tester"
exported_at: "<ts>"
assay_version: "<v>"
---

# Login analysis

_analysis, version 1, draft_

# Login

The flow was tried.

## Findings

1. **f1** Login is rejected (severity: high) See evidence [run-<id8>], about [ACME-T1 v1].

## References

| Kind | Key | Version | Title | Excerpt |
| --- | --- | --- | --- | --- |
| run | run-<id8> |  | ACME-T1 run (step 2) | step 2 assertion_failed: error page shown |
| test | ACME-T1 | 1 | Login works | 1. Open the login page → The form shows; 2. Log in → Home is shown |
