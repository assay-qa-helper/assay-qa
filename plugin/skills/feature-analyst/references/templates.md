# Analysis templates

## Grooming

```markdown
# QA Grooming: {KEY}

**Story:** {title} · **Status:** {status} · **Sprint:** {sprint or "not in a sprint"} · **Date:** {today}
**Snapshot source:** {source_id}

## Questions for the product owner
1. {question} — *Why it matters:* {what cannot be tested until answered} (question {id})

## Acceptance criteria
- **AC {n}:** {verbatim criterion}
  - Testable as written: Yes / No / Partially — {what is missing}

## Risks
- **{area}** — {why it is risky}

## Notes
{anything else useful for refinement}
```

## Analysis

```markdown
# Test analysis: {KEY}

**Story:** {title} · **Status:** {status} · **Date:** {today}
**Snapshot source:** {source_id} · **Knowledge used:** {item ids and titles}

## Rules to test
| # | Rule | Source | Notes |
|---|---|---|---|
| R1 | {testable rule in one sentence} | AC {n} / knowledge {item} / answer {source} | {boundaries, roles} |

## Roles and permissions
{who can do what; who must be refused}

## Risks
- **{area}** — {why}; {how a test could expose it}

## Test ideas
- {idea} → covers R{n}

## Open questions
1. {question} (question {id}) — blocks R{n}

## Out of scope
- {what this story does not change}
```
