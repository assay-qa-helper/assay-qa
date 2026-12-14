The PR check comment, the same layout on a laptop and in CI. It is exception-based: the reader sees the verdict,
one tally line and only what is wrong; everything else is folded into "Full review". Write the comment below the
line with every `{…}` replaced and every `{…}` note removed, and nothing above the line.

Rules:
- **No tables.** Every section is a short list, one finding per line.
- **Never write `#` followed by a number.** GitHub turns `#1` into a link to issue or pull request 1. Write
  `Defect 2`, `Question 1`, `**1.**` — never `Defect #2`, `#1`. A tracker item is the one exception, and only as
  a link `[display](url)` with both values from `assay story keys`: link text is never turned into another link.
- **Names, not codes.** Findings are shown by name and number: Criterion n, Defect n, Risk n, Security risk n, Performance risk n, Flag gap n,
  Test n, Root cause n, Question n — the number is the number of the finding's ID (`AC3` → Criterion 3,
  `D2` → Defect 2; see the skill's ID rules). Under a section heading a line starts with the bold number only:
  `**2.** …`. Write the number as bold text, never as a Markdown numbered list (`2. …`): GitHub renumbers those,
  and the numbers must stay the finding's own.
- **Links on words, never bare URLs.** Link the word that names the event: `[disputed](comment URL) by @login`,
  `[answered](comment URL) by @login`. Code locations stay as `file:line` in code spans, unlinked.
- One line per finding; cite `file:line` at the head SHA; no internal Assay labels.
- **A visible section appears only when it has something to report**; with nothing to report it is left out
  entirely (no heading, no placeholder text). Keep the visible sections in the order below.
- **Questions are not in this comment.** Assay posts them as a separate comment from `data.questions`: the open
  ones, then the answered ones ticked off with a link to the answer. When there are open questions, the review
  shows only the line `{N} open question(s) → see the questions comment below`.
- A finding that is `fixed`, `resolved by discussion` or `moved out of scope by discussion` is in no visible
  section except "Since the last review", and there only in the review where its status changed.
- **All clear** (Ready — no QA needed and nothing to report): the comment is the headline, the tally
  `all {N} criteria met · no findings`, the collapsed Full review and the footer, nothing else.

---

## {✅ Ready — no QA needed | ⚪ Ready with concerns | ❌ Needs QA or changes} — {the item as a link [display](url) from `assay story keys`, or "no linked item"}

{the tally, one line, only the non-zero parts joined by " · ", e.g. `3 of 7 criteria met · 5 defects (4 criteria not met, 1 other) · 7 tests missing · 1 regression risk · 1 flag gap`; every criterion met: `all {N} criteria met`; nothing at all to report: `all {N} criteria met · no findings`. A criterion is **met** when it is `implemented` or `pre-existing`, tested or not: a missing test counts under tests missing, never against the criterion. Every criterion that is not met is a defect. Assay recomputes this line from the saved findings when it posts, so the counts always match the sections}

{only when there are open questions: `{N} open question(s) → see the questions comment below`}

### Since the last review
{only on a re-review, and only when a status changed. One line per previous finding whose status now differs from
its last status in "Previous review" (`unknown` counts as `still open`, for a question `open`); findings new this
run are not listed here. Lines:
`- Defect 2 → [resolved](comment URL) by @login: "{short deciding quote}"`
`- Criterion 3 → fixed ({file:line or story text})`
`- Defect 2 → [disputed](comment URL) by @login: "{quote}", but {file:line or story text says otherwise}`
`- Criterion 3 → [moved out of scope](comment URL) by @login ({cited ticket or decision})`
`- Defect 2 → [answered](comment URL) by @login, kept open ({why: untrusted author, or on-reply keep})`
`- Question 1 → [answered](comment URL) by @login`}

### Defects
{two groups, each left out when it is empty. A criterion that is not met is listed once, under "Criteria not met",
and is never repeated under "Other"; behaviour the story leaves undecided is a question, never a defect.}
**Criteria not met**
{criteria whose verdict is `partial`, `differs` or `not found`, numbered by the criterion (`AC3` → `**3.**`);
assumed ones marked "(assumed)". One line each: the criterion, short, then what a user would see and how to
trigger it:}
**{n}.** {criterion, short} — {problem} (`{file:line}`)
**Other**
{defects no criterion covers: `certain` or `likely` ones, plus `possible` ones that no test catches. One line each:
what a user would see and how to trigger it:}
**{n}.** {problem} (`{file:line}`)

### Not verified
{only criteria whose verdict is `not code-visible` or `unclear (open question: …)`. One line each:}
**{n}.** {criterion, short} — {why it cannot be judged from the code, or "see Question n"}

### Regression risk
{only `medium` and `high` risks, highest first; `low` ones go into Full review. One line each:}
**{n}.** {risk} — noticed by {who} ({level})

### Security risks
{only `certain` and `likely` ones; `possible` ones go into Full review. One line each:}
**{n}.** {risk} (`{file:line}`) · {certain | likely} — try: {what a tester should try}

### Performance risks
{only `certain` and `likely` ones; `possible` ones go into Full review. One line each:}
**{n}.** {risk} (`{file:line}`) · {certain | likely} — measure: {what a tester should measure}

### Feature flag
{only when there are gaps: one sentence naming the flag and its default, then one line per ungated user-visible
change:}
**{n}.** {ungated change} (`{file:line}`)

### Root cause
{bug only, and only when there are concerns: a variant still going through the old mechanism, a symptom-only fix,
a missing regression test. One line each:}
**{n}.** {concern} ({evidence})

### Missing tests
{only the tests with a gap. Up to 5: one line of short names joined by " · ", e.g.
`**1.** unpin · **4.** pin limit · **5.** non-boolean values`. More than 5: one line each:}
**{n}.** {what should be tested, starting with what it covers, e.g. "Criterion 4: the 4th pin returns 400"}

<details><summary>Full review</summary>

**Item:** {the item as a link [display](url) — title (bug | feature), or "no linked item: judged against the PR description"}

{one or two sentences: why this verdict}

#### Acceptance criteria
{every criterion still in scope, met ones too. One line each; verdict: implemented | partial | not found | differs |
not code-visible | pre-existing | unclear (open question: …); test: the test that would fail if it broke, or
"no test":}
**{n}.** {criterion} — {verdict} (`{evidence file:line}`) · test: {test name or "no test"}

#### Tests
{one line per criterion or finding that needs a test, starting with what it covers; covered by the test (file and
name) or "—"; gap "**missing**", "partial: {what is not asserted}" or nothing:}
- {Criterion 2 | Defect 1 | …}: {what should be tested} — covered by {test or "—"}{ — gap}

#### Likely defects
{every defect no criterion covers (`D<n>`), `possible` ones too; criteria that are not met are already in
"Acceptance criteria" above. Leave this heading out when there are none. One line each:}
**{n}.** {what a user would see (how to trigger)} (`{file:line}`) · {certain | likely | possible} · caught by a test: {yes | no}

#### Regression risk
{every risk, low ones too; leave this heading out when there are none. One line each:}
**{n}.** {risk} — noticed by {who} ({level})

#### Security and performance risks
{every `S<n>` and `P<n>`, `possible` ones too. When none were found, one line: "None found in what was read:
{files and searches}". One line each:}
**{Security risk n | Performance risk n}.** {risk} (`{file:line}`) · {certain | likely | possible} — {what to try or measure}

#### Feature flag
{one sentence: "No flag: ships to everyone on merge." or "Flag `X` (default …) gates the change: every
user-visible change is gated."}

#### Root cause
{bug only: the mechanism in the base code → what the change does to it → is there a regression test}

</details>

<sub>Assay PR check · base {sha} · head {sha} · {date}</sub>
