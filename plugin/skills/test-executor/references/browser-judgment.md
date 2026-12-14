# Driving the browser with judgment

## Verify after every interaction

1. Take a snapshot and confirm the expected change: a checkbox is checked, a field holds the
   typed value, the selected option is the intended one, the URL or heading matches the
   destination, a row appears.
2. **When the expected change does not happen, take a screenshot before concluding anything.**
   A dialog, toast, overlay or validation message you have not accounted for is the usual cause.
   An unexplained non-change is the strongest signal that something is on screen you have not
   seen.
3. If the state still did not change, try one alternative (a direct ref click, a key press,
   hover then click) and say "Technique had no effect — trying an alternative." Record the failed
   technique as an observation. After two failed alternatives, the step is blocked.
4. Never move past a step without confirming its state change.

## No error is not a result

Never conclude what happened from what did not happen. "No error appeared, so the notebook was created" is a
guess: look where the outcome would show — the list, the record's own page, the other app — and record what you
saw there. What you could not check, say so in `--actual` ("not checked: …"); do not word it as a fact.

## The evidence shows the result

A step's screenshot is taken after its action, of the screen that shows the result you record. Read your
`--actual` and look at the screenshot: would a person see it there? When the result is something missing or
blank (a notebook with an empty name, a note with no text) or sits elsewhere (the list, another page, the other
app), the screen you landed on does not show it. Go where it is visible and attach a second screenshot to the
same step, with a label that says what to look at ("step 2: notebooks list, the entry with no name"). For a
failing or mismatching step this is part of the failure evidence.

## Choosing elements

Prefer accessible name or label, then test id, then role with visible text, then CSS. Use
knowledge items of type `locator` and `flow` (`assay kb list --type locator`) when they exist; when
one no longer matches the page, record an observation ("locator drift: …") instead of silently
working around it.

## Expected results

Compare what you see with the step's expected result literally. "Looks right" is not a result:
state what you compared and what you observed. A difference in wording, number, order or state is
an observation, even if it seems harmless.

## "By design"

Calling a difference "expected" or "by design" requires a citation: a confirmed knowledge item, an
answer source or an earlier run that recorded the same behaviour. Without one, it is an
observation.
