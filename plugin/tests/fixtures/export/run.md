---
project: "ACME"
key: "run-<id8>"
version: null
session: null
author: "tester"
exported_at: "<ts>"
assay_version: "<v>"
---

# Run of ACME-T1: Login works

- Test: [ACME-T1 v1]
- Verdict: fail
- Environment: local
- Method: agent_browser
- Started: <ts>
- Finished: <ts>
- Execution: [ACME-E1]

## Result

Login failed with an error page

Failure summary: 1 of 2 steps failed: step 2 assertion failed

## Observations

- the error page has no message

## Steps

### Step 1: Open the login page

- Status: passed
- Expected: The form shows
- Actual: form shown
- Evidence: step 1 (screenshot)

### Step 2: Log in

- Status: assertion_failed
- Expected: Home is shown
- Actual: error page shown
- Reason: login rejected
- Evidence: step 2: error (screenshot)

## References

| Kind | Key | Version | Title | Excerpt |
| --- | --- | --- | --- | --- |
| test | ACME-T1 | 1 | Login works | 1. Open the login page → The form shows; 2. Log in → Home is shown |
| execution | ACME-E1 |  | Run of ACME-T1 | finished |
