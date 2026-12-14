// Assay network capture, flush. Run after the last step (Playwright MCP "run code" tool, by file name).
// Hands the recorded requests to the current page as window.__assayNet, so the evaluate tool can write them to a
// file with its `filename` (never into the conversation). Only a count is returned. The gate allows this file only
// as shipped.
async (page) => {
  const state = page.context().__assayNet;
  if (!state || !Array.isArray(state.entries)) return 'not capturing: run net-start.js when the run starts';
  await page.waitForTimeout(300);  // let responses that are still being read finish
  await page.evaluate((entries) => { window.__assayNet = entries; }, state.entries);
  return state.entries.length + ' requests ready';
}
