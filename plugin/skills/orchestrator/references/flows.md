# Flow details

## Analysis vs grooming

- **Grooming**: the story is still being refined. The analyst produces questions for the product
  owner and the risks it sees. It repeats after answers come in. End with: "Say 'groom KEY' again
  after the product owner answers, or 'analyse KEY' when the story is ready."
- **Analysis**: the story is ready. The analyst produces the testable rules, risks, test ideas
  and open questions that test design will use.
- **Re-analysis**: the story changed. Fetch it again (a new snapshot source), compare it with
  the last analysis, and save a new analysis. The earlier analysis stays available.

## Posting questions to the story

1. `assay question list` → the open questions for the project; keep those linked to this story's
   snapshot source.
2. Write the comment as a numbered list, one question per line, each with the source quote it
   is about.
3. Show the full text and ask: "Post this comment to KEY? (Y/N)".
4. Y → `assay gate approve KEY tracker_write --note "questions"`, then post it: tracker access
   `api` → `assay story comment KEY --body-file <file>`; `mcp` → the tracker's MCP comment tool with
   exactly the approved text. Report the comment id.

## Test design checkpoints

1. The designer drafts tests and lists which rules each one covers.
2. The reviewer reports gaps and problems.
3. The user picks fixes; you apply them with `assay test revise TEST --base-version N --file F`.
4. The user approves tests one by one or all at once; record each with
   `assay test approve TEST --version N`.

## Execution

- Only approved test versions run. A newer draft of the same test does not change what was
  approved; run the approved version or approve the draft first.
- A run with any observation cannot pass. The runner records `fail` or `blocked` with
  observations. For each one, ask the user whether it is a product bug, a test problem or a
  knowledge gap. A knowledge gap becomes `assay question open`.
- Re-running creates a new run; earlier runs and their evidence never change.
