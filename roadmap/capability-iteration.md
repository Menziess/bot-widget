# Capability iteration

## Live Chrome

Run each check against the live Chrome, on the everyday session after Chrome's "Allow remote debugging?" consent once. These checks are separate from the offline scripted H2 benchmark.

- `list_tabs`/`switch_tab` to reuse existing tabs
- never open a new window (a new tab in the existing window only when needed)
- `goto_url` + `wait_for_load`
- read via `document.body.innerText` plus background-tab screenshots
- click via JS `element.click()` on an element found by its text
- `fetch()` inside the page using the logged-in session, and never display or store tokens
