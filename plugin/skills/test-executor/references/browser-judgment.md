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
