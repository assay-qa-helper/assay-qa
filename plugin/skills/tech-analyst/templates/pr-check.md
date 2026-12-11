The PR check comment, the same layout on a laptop and in CI. Write the comment below the line with every
`{…}` replaced, and nothing above the line. A section whose note says "omit …" is left out entirely (heading and
table) when that holds. A section with nothing in it keeps its heading and says `none found` instead of a table.
Every row carries its finding ID (`AC<n>`, `D<n>`, `R<n>`, `Q<n>`, `F<n>`, `T<n>`, `C<n>`; see the skill's ID
rules); cite `file:line` at the head SHA; no internal Assay labels; one table row per finding, never a list in
a sentence. The Acceptance criteria table lists every criterion still in scope (met ones too); any other finding
that is `fixed`, `resolved by discussion` or `moved out of scope by discussion` is in none of the tables below
"Since the last review" (it is listed there only in the review where its status changed).

---

## Assay PR check: {Ready — no QA needed | Ready with concerns | Needs QA or changes}

{one or two sentences: why}

**Item:** {KEY — title (bug | feature), or "no linked item: judged against the PR description"}

### Since the last review
{omit on a first review (the discussion file's "Previous review" says "None"). One row per previous finding
whose status now differs from its last status in "Previous review" (`unknown` counts as `still open`, for a
question `open`); findings new this run are not listed here, and when no status changed the section says
`no status changed`. Was: the last status. Now: the new status. Why: the deciding quote (short, in quotes), its
author as @login and the comment link; for `fixed`, the `file:line` or story text that settles it; for
`disputed`, what in the code or story contradicts the answer.}

| ID | Was | Now | Why (quote, author, link) |
| --- | --- | --- | --- |

### Acceptance criteria
{assumed criteria marked "(assumed)"; Verdict: implemented | partial | not found | differs | not code-visible |
pre-existing | unclear (open question: …); Test: the test that would fail if it broke, or `no test`}

| ID | Criterion | Verdict | Evidence | Test |
| --- | --- | --- | --- | --- |

### Root cause
{omit unless the item is a bug. One short paragraph: the mechanism in the base code → what the change does to it
→ is there a regression test. Then one row per concern (a variant still going through the old mechanism, a
symptom-only fix, a missing regression test); "none found" when the cause is healed.}

| ID | Concern | Evidence |
| --- | --- | --- |

### Feature flag
{one sentence: "No flag: ships to everyone on merge." or "Flag `X` (default …) gates the change." Then, only
when there are ungated user-visible changes, one row each.}

| ID | Ungated change | Where |
| --- | --- | --- |

### Likely defects
{Confidence: certain | likely | possible. Caught by a test?: the test, or `no`.}

| ID | Where | What a user would see (how to trigger) | Confidence | Caught by a test? |
| --- | --- | --- | --- | --- |

### Tests
{one row per criterion or finding that needs a test. What should be tested starts with the ID it covers
(`AC2: …`, `D1: …`). Covered by: the test (file and name) or `—`. Gap: `**missing**`, `partial: {what is not
asserted}` or empty. A row with a gap is a finding with its own `T<n>` ID; a fully covered row uses the ID of the
criterion or finding it covers.}

| ID | What should be tested | Covered by | Gap |
| --- | --- | --- | --- |

### Regression risk
{highest first. Level: high | medium | low.}

| ID | Risk | Who would notice | Level |
| --- | --- | --- | --- |

### Questions for the author
{only what blocks the verdict, still `open` ones included}

| ID | Question |
| --- | --- |

<sub>Assay PR check · base {sha} · head {sha} · {date}</sub>
