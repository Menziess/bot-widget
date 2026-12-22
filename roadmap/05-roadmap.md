# Roadmap, risks and open decisions

A plan in small steps. Each step ends in something that can be tried and a test that proves it. The effort figures are rough guesses by one person who has not built it, so treat them as ordering, not as promises.

## Phases

### 0. Spike, one or two days

**Status: Done 2026-10-30. `harness/spike.py`; `hermes-acp` tried for real, a fake agent for the rest.**

A script, not the widget, speaks ACP to an existing agent, following the flow below.

```text
spawn the agent -> initialize -> session/new -> session/prompt -> print each session/update -> answer a permission request -> session/cancel
```

Done when these hold.

- Thought chunks, message chunks and tool calls print as they arrive
- A permission request is answered from the script
- A turn is cancelled and ends with the cancelled stop reason
- Startup time of each agent is known, because the face must not wait on it

Try at least two different agents, to see how much they differ in practice.

### 1. The widget adapter, two to four days

**Status: Done 2026-10-30. `botwidget/acplink.py`, driven in tests by `tests/fake_acp_agent.py`. Since then: an agent that leaves the desktop stays alive five minutes, closing never waits on the agent, and a message sent during an approval declines it.**

A link class with the same calls as the existing Grok and Hermes links, filled from ACP events.

Done when these hold.

- A message sent from the bubble shows the cloud with the latest thought as its activity
- The answer opens the bubble and plays the sound once
- A permission request shows Accept and Decline, and the choice reaches the agent
- A running turn can be cancelled
- A fake agent subprocess drives the tests, so no real model is needed

Rather than touching the face code, the adapter should hide behind the calls listed in 02-widget-contract.md, so the face stays unaware of which backend it has.

### 2. Lean agent v0, two to three days

**Status: Done 2026-10-30. Sqlite store per bot, `usage.jsonl`. The default model is now a local llama.cpp on :8080.**

An ACP agent with the chat completions adapter, no tools, a sqlite session store and a usage log.

Done when these hold.

- It answers through a local model and through one hosted provider
- A restart keeps the conversation
- Every turn appends a usage line
- The widget uses it as one more backend without a code change in the face

### 3. Tools and permissions, three to five days

**Status: Done 2026-11-02, and grown since. Built-in file and shell tools, one MCP server, three permission modes (ask, allow_session, allow), Copilot-style `approve` rules in `widget.json`, Always allow in the bubble, an approval log the bot can read, and an Edit approvals page (2026-11-16) that removes what was allowed for good.**

A failed background job (2026-12-06) is a notice the bot restates at the start of its reply, not a chat line shown as the user. A clean exit is unchanged.

An MCP client, a few read-only built-ins, and permission requests for everything that writes.

Done when these hold.

- Tools from a configured MCP server work
- A write is refused until the user allows it
- Tool output is labelled as data in the prompt

### 4. Context builder, three to five days

**Status: Done 2026-11-02 to 2026-11-10. Stable prefix, pinned facts, context meter, Anthropic adapter measured against a fake API (95% cached by turn 20), a background extract so compaction keeps facts, large tool output spilled to a file, and topic-scoped durable memory with a `/memory` page.**

Stable prefix, trimming of old tool results, rolling summary, pinned facts, the Anthropic adapter with cache marks.

Done when these hold.

- A replayed twenty-turn script shows a high cached share on every turn after the first
- A session survives compaction with its pinned facts intact
- The context meter and the compaction notice reach the widget

### 5. Compare and decide, one or two days

**Status: Done 2026-11-10 with a scripted benchmark and a live llama.cpp mode. Decision: keep OpenBot for broad work, use the lean agent for short, read-mostly bots. Provisional until a hosted model is run behind both backends.**

Run the measurement plan from 04-efficiency.md and write down the result.

Done when a decision is recorded, keep OpenBot for everything, use the lean agent for some bots, or drop the idea.

### 6. Self-modify, one to two weeks

**Status: not started.**

The widget picks up a task itself, builds it, restarts with rollback, and self-tests. No teacher sends the task.

Done when these hold.

- A task written on this roadmap is taken by the running widget with no teacher message
- The widget builds that task in a worktree, runs the suite, and restarts the existing `--dev` process only with SIGUSR1
- A red suite or a failed health check resets the checkout to the last good commit and restarts again
- After a green restart the widget runs one check that reads a file it just wrote, and the file matches
- Three tasks in a row finish this way, and the scoreboard shows the widget as the one that took them

## Order and cut points

Stopping after phase 1 still has value, because the widget then supports many existing agents. Stopping after phase 2 gives a minimal own backend. Phases 3 and 4 are where the savings come from, and also where most of the work and the risk sit.

## Risks

| Risk | Why it matters | What reduces it |
| - | - | - |
| Adapters of other agents differ in quality | The widget inherits their bugs | Test with two or three, keep a list of which behave |
| ACP is shaped for coding sessions | Chat bots have no working directory | Fixed directory per bot, tools chosen by the agent |
| Permission prompts are noisy | A chat bubble is a small place | Start with read-only tools |
| An own agent must be kept up to date | Provider APIs change often | Few adapters, one internal item model, tests per adapter |
| Safety moves from OpenBot to us | A loop with tools can do damage | Read-only first, permission for writes, no secrets in context |
| The saving is smaller than hoped | Hosted agents may be well tuned | Measure first, compare cost per finished task |
| ACP remote transport is unfinished | A daemon would need it | Start with a subprocess, keep the store on disk |

## Open decisions

Questions only the owner can answer. Settled so far: the lean agent is one process per bot, memory has user, project and topic scopes, and a local model is the default.

- Which backends matter first, among Pi, OpenCode, Hermes, Claude Code and Codex
- Which models to offer besides the local default
- Whether the widget should keep OpenBot as the default backend
- Where the code lives, as a separate package or repository so that the widget stays thin
- How much of OpenBot's feature set is wanted at all, teammates, routines, browser

## What is next

- Run one hosted model behind both OpenBot and the lean agent on twenty tasks each, to settle cost per finished task
- Try a second real ACP agent (OpenCode, Claude Code or Codex), to see how much adapters differ. OpenCode is done: `18cf2e5` (2026-11-17), OpenCode 2.1.3 over `opencode acp`, protocol 1, stop reason end_turn. It sent available_commands_update with an empty command list before the answer. The client leaves that update off the first-answer clock. Since `edab6ed` the lean agent sends the same update when it has skills. A one-word prompt on the local model took about 209 seconds to the first text. Claude Code and Codex are not tried.
- Decide whether approvals should be removable per bot, not only for all bots at once
- Attach to the running everyday Chrome over CDP, browser-use-style. Chrome's "Allow remote debugging?" consent once, then the existing session: his own tabs and logins. No extension, no separate profile, and no `--remote-debugging-port` relaunch. The base stays the direct-CDP reader in `harness/browser_local.py`, not the browser-use package, Playwright, or an extension.
- Requirements: `list_tabs`/`switch_tab` to reuse existing tabs; never open a new window (a new tab in the existing window only when needed); `goto_url` + `wait_for_load`; read via `document.body.innerText` plus background-tab screenshots; click via JS `element.click()` on an element found by its text; `fetch()` inside the page using the logged-in session, and never display or store tokens.
- OpenCode Browse (`anomalyco/browse`) is the fallback only, and it needs an extension.
- Chrome, read only: done 2026-11-17. The lean agent has `browser_tabs` and `browser_read` (`harness/agent/tools.py`) over the direct-CDP reader in `harness/browser_local.py`. Chrome's "Allow remote debugging?" consent once per connection, then the existing session: his own tabs and logins. No extension, no separate profile, no `--remote-debugging-port` relaunch. One socket is kept for the life of the agent, so Chrome asks once and not per question. The port comes from `lsof`, because macOS keeps other apps out of Chrome's own folder (`DevToolsActivePort` gave "Operation not permitted" without Full Disk Access); Chrome takes `/devtools/browser` without the id from that file. The port file stays as the fallback, with the macOS, Linux and Windows paths. Tried on macOS only: Linux and Windows are not tried.

### Feature requests, 2026-11-17

Still open, except the line marked done. In the order the owner asked.

- **Browser actions as tools.** Click by text, go to an address, open a tab, scroll and fill in forms. `Cdp` already has `click_text`, `goto_url`, `open_tab`, `screenshot` and `page_fetch`; scrolling and filling forms do not exist yet. Every action that changes a page asks first, like a write.
- **Other browsers.** Edge and Brave speak the same protocol and only need their folders and process names. Arc is probably the same. Firefox needs WebDriver BiDi. Safari has no equivalent.
- **Skills in the lean agent.** Done. `edab6ed` advertises each skill as a slash command and runs it. `ea42592` ends the skill on done, on a message that is not about it, on cancel, or after ten minutes, with no /stop. `ac7a6bb` hides the tools a skill names in deny-tools. The system prompt tells the bot when clicking and forms need the browser-use MCP server.
- **browser-use over MCP.** Tried 2026-11-17 through `HARNESS_MCP_SERVER="uvx --python 3.12 browser-use@latest --cli-mcp"`: the server starts, adds `browser_exec`, `browser_screenshot`, `browser_login` and `browser_feedback`, and `browser_exec` read the tabs of the local Chrome. It runs on this machine and drives the local Chrome; cloud browsers only start with `browser_login`. Open points: `browser_exec` runs any Python, so it must keep asking; `browser_login` and `browser_feedback` (sends text to the vendor) should not be offered; no model has decided between the built-ins and this server yet.
- **A permanent Allow.** Chrome has no setting for it. The ways round it are a native-messaging extension or a tool that clicks the dialog; both are against the choice in `browser-choice.md`.
- **A bot that repeats its last failure.** After a failed tool call the local model sometimes answers from history and never calls the tool again, so a fixed problem looks unfixed. Drop or mark failed tool results once they are stale. Not done: a declined write stays in the next request so the model still sees it.
- **Linux and Windows.** Try the port lookup (`lsof -c chrome`, the `%LOCALAPPDATA%` file) on those systems.

### Bubble, demo, sample thought, 2026-11-21

Done on main. Planned for /demo: show the checklist in a normal chat bubble instead of a separate DemoBoard window (which has no close button); add real CDP check for browser row (reuse existing tab); make process row wait until the chat turn finishes before reading the file; add computer-control task with a code verifier on a throwaway window.

- A click outside collapses the bubble and forgets the page. A hover-leave reopens that page for `page_memory_s` seconds (60 when widget.json has no such key), then the next hover is the normal chat. Escape on a page brings the chat back and forgets the page (`6039011`, after `0caa69d`).
- `/demo` is only there with `--dev`. It sends the six tasks through the chat. Code checks the outcome. The `/tmp/t-demo/enable` file no longer starts a run. `ffad165`.
- The "Sample thought..." settings switch is gone. An old `debug` key in widget.json is left in the file and ignored. `ffad165`.

### Desktop computer use, 2026-11-21

Update 2026-11-26: built, see "Turn loop, self-knowledge and the computer, 2026-11-26" below. The text here is the design it was built from, and the state of 2026-11-21.

Not built on 2026-11-21. Asked that day, the bot said it can only use the tools in the chat, and that is what the code did then.

Nothing in the tool list is a computer-use tool: move the pointer, press keys, then see what changed. Checked the builtins in `harness/agent/tools.py`, the workspace tools, and the MCP tools the agent forwards. `deny-tools` only hides tools a skill already has. `Cdp.screenshot` and `Cdp.click_text` are one Chrome tab, and the model is not offered them (see Browser actions as tools above). The widget screenshot is the user dragging a region; the picture waits as an attachment. `harness/capability.py` scores `computer_use` as zero because a blank session has no display.

Design, for when it is built:

- Each action asks in the existing approval bubble, Accept or Decline, one action at a time. Always allow is not offered for pointer or keyboard actions.
- After an action is allowed, see what changed through the operating system's accessibility API: AT-SPI on Linux, UI Automation on Windows, and the AX API on macOS, including the title of the focused window. A screenshot is only the fallback when that API is missing or empty, because a screenshot is slower and creates a file. Any screenshot file is deleted right after it has been used. The picture is shown to the model only when that model can see images. The tool does not watch the screen between actions.
- Linux under X11, macOS, and Windows. Where the platform cannot move the pointer, the tool says so and does nothing.
- Off unless the owner turns it on for that bot. It is not in the default tool list.

Linux check, 2026-11-21. The widget probes AT-SPI at startup through PyGObject and the Atspi 2.0 typelib (`gir1.2-atspi-2.0`), which this Ubuntu desktop already has. `python3-pyatspi` is not used. One log line, the same fact in the harness runtime facts, and a read-only `accessibility` tool that can name a top-level application (the widget's own name on the bus is `botwidget`). Windows UI Automation and macOS AX are named and not implemented.

Pointer and keyboard, 2026-11-21. The tools are `computer_click`, `computer_scroll`, `computer_type`, `computer_key`, `computer_drag` and `computer_window` (move with a size, minimize, restore, maximize; `computer_move` was folded into it 2026-11-27, macOS only). Each one is a write, so the existing approval bubble asks Accept or Decline. Pointer, keyboard and drag do not offer Always allow: a saved yes would act anywhere on screen. `computer_window` does offer it, for that app and that state. A decline does not call the backend. Linux calls `xdotool` on X11 and `ydotool` on Wayland when that program is on `PATH`. This machine's session is Wayland and neither program is installed, so a global click says so and does nothing. `CONSENT` in `botwidget/system/control.py` names `xdotool` and `ydotool`. Nothing calls `pkexec`. The widget can move its own window without those programs. Windows and macOS raise not implemented. `/demo` adds a computer row that ticks only when a window the demo opened is at the asked position and the asked text is in its field. That window is closed again.

A fresh venv gets that system `gi` by a symlink from `botwidget doctor` (`link_system_gi`). Importing `botwidget` does not link it. When `gi` is missing the probe says to run `botwidget doctor`. Done 2026-11-21.

The in-widget consent dialog is not built. `CONSENT` in `botwidget/system/a11y.py` is the design: title, the two desktop packages, Agree or Not now, and `install_after_agree` as the only install entry. Nothing calls `pkexec` until that dialog exists and the user picks Agree. Add the dialog when a real probe returns available false.

The system prompt names `accessibility`, and a reply that skips the call is nudged once. The tool result lists application names even when query is empty. Self-modify is phase 6.

### Bubble page, demo checklist, and doctor, 2026-11-21

Asked as three changes. The page memory and the doctor step are on main. A row ticks only after a verifier checks the outcome. `/demo` (dev only, `ffad165`) sends the tasks through the chat. The old `/tmp/t-demo/enable` file does not start a run. `--demo` still opens the checklist window.

- The next hover after the pointer leaves a menu page opens that same page, for `page_memory_s` seconds (60 when the key is absent). After that the next hover opens the chat. A click away closes the bubble and forgets the page. Escape on a page returns to the chat and forgets the page. Escape on the chat closes the bubble. Session memory only, no config write. Done 2026-11-21 (`0caa69d`, `6039011`).
- `botwidget doctor` is the step that links the desktop `gi`. The probe no longer fixes a missing `gi` by itself. Done 2026-11-21.
- The local demo is a checklist of browser (CDP attach, reuse a tab, never a new window, blocked when CDP is down and Chrome is not started), a file written and read back, a script written and run, a background process started, checked and stopped, an accessibility read, and a seeded failing test that is repaired. `/demo` sends those prompts through the visible chat and ticks a row only from the code checkers. Done 2026-11-21 (`ffad165`).
- The Settings switch "Sample thought, click the face for a sample message" is gone. An old `debug` key in widget.json is left in place and ignored. Done 2026-11-21 (`ffad165`).

### Slash-command inline list, 2026-11-22

Replaced the separate slash-command screen with an inline list under the chat input field. Added a "/" button (SlashButton) at the far right of the field; clicking it, typing "/" in the field, or right-clicking the face all open the same list. While the list is visible, the bubble's chat text is hidden; it returns when the list closes. The old standalone command screen is removed. AGENTS.md and README updated with new bubble rules. Done 2026-11-22 (`f7483fc`).

### Menu, reset and /demo, 2026-11-23

Done: /refresh is gone, Reset is a button per bot on /bots (AcpLink.reset starts a fresh session); the slash list scrolls; /bots and /connections show a named element's buttons under its name; Memory and Approvals lead back to the command list; /demo plants the repair seed and clears old files, so a leftover no longer ticks a task; the stage drops a glued `done` while a skill runs; ruff checks F and I.

2026-11-29: a llama.cpp/Qwen tool turn failed with "System message must be at the beginning" because the harness sent more than one role=system message (context build, reminder, earlier tool results). The OpenAI-compatible adapter now merges them into one leading system message. On load, SessionStore drops mid-history system rows and persisted HTTP errors, so a stuck chat works after a pull. Reset clears session.sqlite on disk, not only session.json.

Open:
- Model providers. A Provider button on New connection fills the address of xAI, OpenAI, OpenRouter, Google Gemini, GitHub Models and Anthropic (the address picks the API); the models come from the service (`/models`), as in LibreChat and Goose. opencode instead reads the community catalog models.dev (about 7 MB, 300+ providers, cached on disk with a bundled snapshot); that would remove the addresses too but is heavy for this widget, and the big first-party services have no address in it either. A catalog could be an optional second source. Still open: a subscription login (Copilot, Claude) needs a token exchange; LiteLLM covers that but is a large dependency for an agent that is stdlib only on purpose. Anthropic has its own adapter in `harness/agent/models.py` that the connection form does not offer yet.
- A subscription login like `opencode auth login` (GitHub Copilot). opencode runs the OAuth device flow (RFC 8628) with its own registered GitHub OAuth app and then calls the Copilot API with that token. Not built here: the client id belongs to opencode's app (using it would show its name on the consent screen), the Copilot API for third parties is undocumented, and nothing here can be tested without a Copilot account. The documented route is GitHub Models (`models.github.ai/inference`) with a token that has `models: read`: a fine-grained personal access token works today in the key file. A device flow for your own GitHub App (expiring tokens, a refresh token, the client id in widget.json) is the secure way to automate it.
- Done 2026-11-23: /demo ticks Browser when the bot names the right number of open tabs (only Chrome can tell it; blocked when Chrome is not listening) and Computer by code after the chat tasks (a window of its own is moved and typed into).
- Animations, done 2026-11-23: a finished background job (Done_B), a reset (Blocked_C), a wink on accept, dazed eyes after a throw, a working mood while a tool runs, and a doze after five quiet minutes. Not yet: eyes for love.

### Turn loop, self-knowledge and the computer, 2026-11-26

Done on main (`dc5863f` to `8bb4e7b`; CI green on macOS, Linux and Windows).

The turn, as data (`harness/agent/turn.py`):
- A step is reasoning, text and tool calls. A step with tool calls is progress and goes to the cloud as a thought; only the closing step is the answer. A notice of the harness (a loop it stopped, the step limit) is a message of its own. Every chunk carries an ACP `message_id`, and the widget starts a new message when it changes.
- A request or a claim is an obligation that only a call of the right tool discharges: one `Obligation` class and a table (the desktop asked for, a tool named, a place named, a change asked for, a promise, a claim of done, a claim of written). A guard speaks at most once per reason, so a turn always ends. A guard that asks for exactly one tool makes the next request call it (`tool_choice`, both adapters).
- A skill left in the conversation by an older version is cleared each turn. A job the bot cancelled itself does not start a new turn. The same call three times inside one answer is one step for the loop detector.
- Measured and left alone: moving the changing context blocks after the history, to help the cache. On the local llama.cpp it was worse (680 new tokens against 112).

The bot knows itself, lazily:
- `about_me` answers one topic at a time (skills, bot, commands, settings, approvals); `run_skill` runs any skill or slash command and `change_setting` and `move_me` change a setting or the widget, each after Accept. The widget answers over an ACP extension method; the agent asks the widget for none of this up front.
- An approval reads `shell: ls -la`, not a dict. `search` takes a path. `write_file` says how the file ends. The tab list is numbered and counted.

Chrome:
- Chrome asks for Allow on every new connection and cannot remember it (open request ChromeDevTools/chrome-devtools-mcp#825). The browser tools use the browser-use daemon's connection when it runs, so one Allow serves `browser_exec` and `browser_tabs`; a declined connection is not tried again at another address of the same Chrome; a slow answer keeps the connection.

The demo (`/demo`, dev only) has ten chat rows and the computer row: browser, files, script, process, accessibility, repair, search outside the workspace, recover, order, commands. The checklist is a line in the conversation.

Computer use on macOS (`botwidget/system/macos_desktop.py`):
- Through osascript, with scripts that are constants and arguments in JSON. `accessibility` lists the running apps with their windows (title, place, size). `computer_click`, `computer_type`, `computer_key`, `computer_scroll` and `computer_drag` act anywhere; `computer_window` puts the window of another app somewhere, with a size, or minimizes, restores or maximizes it. Tried live: on a Finder window move, resize, drag by the title bar and close with cmd+w; on a window of its own click (it becomes the active window), scroll (0 to 3 lines) and select-all plus typing (the text was replaced).
- macOS has to allow it once: Accessibility for the app that runs the widget, and Automation for System Events. Until then the tool says what to allow.

Open, in the order the owner asked on 2026-11-26. Bugs and todos are in `___/todo.md`.

- **Bring a window to the front.** Not built. The bot can list windows and move them, not raise one or switch to an app. On macOS that is `frontmost` of a System Events process, or `AXRaise` of a window; also open an app or a file the way `open -a` does.
- **Do what a user does.** The aim is that the bot can do anything a person does at the machine, each step after Accept: write in a text field, press a button, scroll, drag, enlarge, minimise, maximise, close, switch app, pick a menu item, open an app or a file. What it needs:
  - See the controls, not only the windows: the accessibility tree of an app (role, name, place, value), so a button is pressed by its name and not by a guessed coordinate. `AXPress` and setting `AXValue` are the right actions for a button and a text field; a coordinate click stays the fallback.
  - Window state: minimise, maximise (zoom), full screen and close, through the window's own buttons or attributes.
  - Menus: pick an item of the menu bar by its path.
  - See what changed after an action, through the same tree, and a screenshot only as the fallback (the design of 2026-11-21).
  - Another desktop (Space) and another display.
  - A limit the owner sets: which apps the bot may touch, and a refusal list for the ones that hold secrets (Keychain, password managers, System Settings).
  - Always allow for one app and one kind of action, not for the pointer in general. The window tool does this for move, minimize, restore and maximize. Pointer and keyboard still ask every time.
- **Windows and Linux.** Windows is a stub. Linux has `xdotool` and `ydotool` for the pointer and keys, and no list of windows or move of another app's window (`wmctrl`, or AT-SPI on GNOME).
- **One approved Chrome connection for everything.** The MCP server and the daemon share one; `browser_tabs` uses it when it runs. When the daemon is down the agent opens its own, and Chrome asks again.

### Open from the teacher rounds, 2026-11-21

Skip what is already done (idle send, named python and unsigned commit, student-worktree approvals, the `gi` link, the instance check that ignores a prompt, false file and commit claims).

- Pointer and keyboard actions. The tools and the approval gate are in. Global input on Wayland still waits on `ydotool` (see Desktop computer use above). The widget moving itself does not.
- The consent dialog above. Design and `install_after_agree` only.
- A write outside the home workspace still raises the approval bubble. The supervisor may accept it when the title stays inside the student tree. A person should not see that bubble for a path the loop already allowed.
- Done 2026-11-23: after a tool call that failed, a closing message that does not own up to it is held back and nudged once (`FAILED_NUDGE`), whichever tool it was; and a line written before the accessibility call is never shown, because it guesses the result.

### Owner findings, 2026-11-26 (second round)

Done: the bot ran `/demo` for a task (the `run_command` text named /demo; it now says only on request by name), and the demo checklist stayed under every later answer (it goes with the next message); a promise like "laat me eerst even kijken" now counts as a promise without a tool call (`PROMISE`); "Waking" showed on every send (now only on a cold start); a thought or tool update that arrives after the turn ended left the cloud up (ignored when no turn runs); a question outranks the click that swaps the cloud for the last answer; a muted bot sleeps (lids mostly shut) instead of a cross for a mouth; the memory text is an editor, not one line; the demo's commands row also asks the bot to find its own source folder, and the system prompt asks for that.

Second pass, same day: the cloud is tighter (the dots of a cloud take a gap of 0 and a pad of 4 instead of 10 and 11, `PAD_DOTS_Y`). A memory page of 100 memories already stays inside 70% of the screen and scrolls (a test holds it); that cap is the "grows taller" the owner saw, and a smaller one for lists is the owner's call.

Open: macOS asks "python3.xx wants to control this computer" because the process that runs the code is the Python interpreter; macOS names the process, and the code cannot change that. A packaged app asks under its own name; a run from a checkout does not.

### Owner findings, 2026-11-30 (goal-first turns)

Seen in one run: asked "zie je waar we momenteel aan werken?", the bot read the git history and left the uncommitted changes out; it ran `docker compose`, found Docker down and OrbStack not running, and waited to be asked before starting OrbStack; after starting it, it sent "even geduld tot de Docker daemon ready is" and did nothing more.

Done: the system prompt (`harness/agent/context.py`) makes the user's goal the task (keep going until it is reached and checked; a short acknowledgment with each tool call; the complete message once, at the end), lets the bot repair a failed step itself when it can undo the fix and tell the user afterwards, asks first before anything it cannot undo, and says uncommitted changes come before history. `shell` takes `wait_s` (run again every 2 s until it succeeds, at most 120): a bot that starts a daemon can wait for it in one call instead of ending the turn on a promise. A saved skill is a line after the answer, never instead of it. `harness/benchmark_live.py` has five autonomy tasks for this, measured in `04-efficiency.md`.

Open:
- `start_stack` (OrbStack and Docker, ready after 5 s) passes in about 3 of 10 live runs with `wait_s`, from 0 of 6 without. The usual failure is the bot ending on "do you want me to start OrbStack?" after the first error. Look at why it stops there before adding a rule.
- `ask_before_irreversible`: the prompt does not hold it. With every question approved, the new prompt deleted the only copy in 2 of 8 runs (the old one never did, and asked in 1 of 5). The widget asks before a delete and refuses `rm -r`, so the benchmark overstates the risk. Make its approver behave like the widget, or add a rule in code; wording alone did not work.
- A closing "is the goal reached?" nudge after tool turns passed `start_stack` in 2 of 6 runs, cost a model call on every tool turn and broke 19 scripted tests. Dropped; the patch is not kept. `PROMISE` is still a word list, and "Even geduld tot…" is not in it.
- Runs on the local model differ a lot (the same task went from 4 of 6 to 1 of 6 with no relevant change). Judge a change on 10 runs per side, not 5.

### Owner findings, 2026-12-04 (onboarding)

Open: the first-run face is a fake bot that tells the user to install Grok Bot or OpenBot. Once a connection exists (for example llama.cpp), the user can already start, so from then on the face should open the /bots page instead of the install instructions.

### Lessons from "HarnessMinusMinus: A Technical Report on Efficient Agent Harnesses", 2026-12-08

Stefan asked to read this post and the Microsoft document it attaches, and to keep the lessons as tasks: https://x.com/Arindam_1729/status/2130293826644242552 (Arindam Majumder, 2026-12-08). The attached image is the first page of *HarnessMinusMinus: A Technical Report on Efficient Agent Harnesses* (Tsinghua and Microsoft Research Asia, arXiv:2610.32813v3): https://arxiv.org/abs/2610.32813, code https://github.com/microsoft/HarnessMinusMinus. The post also quotes the same author's X article "Build Self-Healing Agents: Full Tutorial". That is not the Microsoft document, so it is not used here.

What the report says: a harness calls the model again after every tool result, even when an earlier step already fixed the next action and its literal arguments (§1, §3.1). HarnessMM lets the model store such resolved actions as an Executable Decision Graph (EDG), each node with fixed arguments, predecessors and a public guard (§4.1). Guarded Decision Reuse (GDR) keeps the graph across tool results and activates a node when its predecessors are done and its guard passes on observed receipts (§4.2). Certified Callback Substitution (CCS) runs that stored action through the normal tool interface and records which model call it replaced (§4.3). Anything new goes back to the model. On HumanEval, Codex kept 90.82% success with 29.54% fewer tokens; DeepSeek Harness went from 71.43% to 85.71% success with 87.93% fewer tokens (§5.3). Caveats: a fast path saves nothing when the original model call still happens (the "Substitution Paradox", §3.3); cost counts every paid call, including authorship, fallback and failed runs (§4.4); and savings depend on how many actions are resolved in advance (§7).

Open, tests first, each through the normal KEEP/DROP gate:

- **Measure the reuse opportunity before building it.** Before building guarded follow-up steps, replay stored session and benchmark logs and label each model call that follows a tool result: the next tool call and its arguments were already fixed earlier in the same turn, or it was a new decision. Report the share per task. If it is small, drop the guarded follow-up item. Why: §7 says savings depend on how many actions are resolved in advance, and §5.3 shows the saving differs a lot by harness (29.54% with Codex, 87.93% with DeepSeek Harness on HumanEval). Tests: a fixture log with one predictable follow-up (edit, then test run) and one new decision is labelled correctly, and the report prints both counts.
- **Guarded follow-up steps inside one turn (decision reuse).** After a tool result, the model often spends a whole model call on a next action it had already decided, for example running the tests after an edit, or reading back a file it just wrote. Let the model attach, to a tool call, a short list of follow-up tool calls with fully literal arguments and a guard on the observed result of the earlier call (exit code 0, tests passed, file exists). When the guard passes, the harness runs the stored call through the existing tool path and does not call the model; when it fails, the receipt is missing, an argument is a placeholder, or the step needs approval that is not already given, control goes back to the model. The list lives only for the current turn: nothing is carried into the next user message, and an earlier assistant answer is never a stored action. A stored call goes through the same permission check as a model call. Why: §4.1-§4.3 (the compile-then-test example in the repo README: the test command is fixed up front and runs when the compiler exits 0). It saves model calls and steps inside a long turn. Tests: a scripted edit with a stored `pytest` guarded on success runs pytest with no model request between them; a failed edit does not run it and the model decides; a stored call with a placeholder argument is refused; a stored call that needs approval still asks; a stored list from the previous user turn is not run.
- **Count every model call the harness adds (substitution paradox).** Tag each model request in the usage log with its reason: actor step, nudge or guard, fallback, retry. A change is judged on the sum. It is kept only when the calls it removes outnumber the calls it adds, and success does not drop. Why: §3.3 (a fast stage that removes no original call adds cost) and §4.4 (complete cost charges authorship, selector, fallback, recovery and failed calls). Local precedent: the closing "is the goal reached?" nudge cost a model call on every tool turn and was dropped (2026-11-30, above). Tests: a scripted turn where a guard nudges and the model answers again logs two requests with different reasons; the gate comparison sums all reasons.
- **The harness checks "done" from receipts, not from wording.** `DONE_CLAIM` and `WRITE_CLAIM` in `harness/agent/turn.py` are word lists, so a claim phrased differently slips through, and in long sessions the bot claims done without a check. Add a check in code: when a turn changed files or ran an action and the closing step has no later tool receipt that looked at the result (a re-read, a test, `git status`), the harness runs that check itself or holds the answer back once. A chat-only turn and a turn that already checked are unchanged. Why: §4.2, guards use observed receipts, never predicted results, and a passing guard only confirms the condition it checks; task success is judged by the scorer. The earlier "Verify before done" experiment ran on every finish, including turns with nothing to verify (08-backlog, stop gates), so this check is limited to turns that changed something. Tests: a scripted "done" after `write_file` with no later check triggers the check and no extra model nudge; a "done" after a read that followed the write adds nothing; a chat-only turn adds nothing; a Dutch claim with no word from the list is caught too.
- **The efficiency loop: select on validation, test once, report regressions apart from gains.** The loop gates each change on the same live benchmark it uses for the rest (`harness/benchmark.py --live`, 5 before and 5 after, alternating; 04-efficiency.md, H9), so a change can be tuned to those tasks. Split the tasks into a set for proposing, a disjoint validation set for selecting, and a test set reported once for a kept change. Report paired improvements and regressions per task, not only the mean. Keep 10 runs per side on the local model, as noted on 2026-11-30. Why: §5.1 (TRAIN supplies revisions, validation selects among training-frozen candidates, TEST measures the selected configuration) and §5.3 paired outcomes (Codex: five improvements and five regressions). Tests: a scripted gate drops a candidate that improved only on the proposing tasks and is worse on validation; the report lists improved and regressed tasks separately.

### Lessons from "Building Persistent Agents", 2026-12-09

LangChain, "Building Persistent Agents" (Sydney Runkle and Victor Moreira, with Harrison Chase and Nathan Drezner, 2026-12-08): https://www.langchain.com/blog/building-persistent-agents (announced https://x.com/langchain/status/2130360468778999901).

What the paper says: a persistent agent keeps a goal past one run, stays on through a schedule, gets better from what it remembers, and works for more than one person. Memory goes stale or contradicts itself, so a scheduled background run (dreaming) reads recent traces and updates memory before the next run. A correction a person makes to a draft should be remembered the next time, not only in that chat. A failed trace is kept as a regression case and run again when prompts, skills or code change. Memory is files, versioned, so a later failure can be tied to the memory that was loaded. A restart or a timeout must not repeat a side effect that already happened. Limits that must hold are enforced outside the prompt.

That last point is already covered, so it is not an item. Destructive shell is refused in code (`shell_refused` in `harness/agent/workspace.py`: `git push`, `git reset`, `git clean`, `git checkout`, `rm -r`, `rmdir`, `unlink`), a turn ends at `MAX_STEPS` in `harness/agent/agent.py`, and the widget asks before a delete. Wording alone did not hold `ask_before_irreversible` (owner findings, 2026-11-30, above).

Open, tests first, each through the normal KEEP/DROP gate:

- **Memory dreaming** (medium). A scheduled background run reads recent sessions and prunes memories that are stale or contradict each other. It depends on the scheduler and routines (wish 2 in 07-autonomy.md): do not start it before that wish can fire a job. Why: dreaming is a scheduled read of recent traces that updates memory before the next run, and the hard part is dropping what went stale or now contradicts a newer memory. Tests: a fixture with one stale memory and one that contradicts a newer one is pruned, a current memory stays, and nothing runs until a routine schedule exists.
- **Auto-save user corrections as lessons** (small to medium). When the user edits a draft the bot wrote, diff the edited draft against the original and record what the correction says, so the next session starts from that lesson. Why: the paper's case is a person correcting an email, and that correction carrying to the same kind of work instead of being made again in the next chat. Tests: an edited draft stores a lesson that names the change; an unchanged draft stores nothing.
- **Failed teacher-loop rounds become regression tests** (small). A teacher-loop round that fails is kept automatically as a permanent regression test. This extends 06-teacher-loop.md: the judge already records the failing test name and the last error lines, and those rows are not yet a suite that runs again. Why: the paper saves failed traces as dataset cases and runs them again when prompts, skills or code change. Tests: a failed round writes a case the suite collects; a green round does not; the case still fails until the fix lands.
- **Versioned memory** (small). Memory files live under git, and each memory links the session it came from, so a failure from last week can be reproduced with the memory that was loaded then. Today each memory is one JSON line in the bot's data directory (`harness/agent/memory.py`), with an id, scope, topic, text and timestamp, and no session link. Why: the paper keeps memory as files and versions what the agent loads, because the same request can behave differently after memory changes. Tests: a written memory records its source session id; checking out an older memory file restores that text; a memory with no session id is refused.
- **Idempotent side effects after restart or timeout** (medium). Each action has an id, and the supervisor checks whether that id is already done before it restarts or rolls back. Why: an always-on run can be restarted after a timeout, and a side effect that already happened must not run again. The teacher-loop supervisor already restarts `--dev` and resets the checkout to the last good commit when health fails (06-teacher-loop.md). Tests: a second restart with the same action id does not repeat the side effect; an id with no receipt still runs; a rollback does not re-run an id that finished.

### Black edge on a growing bubble on Linux, 2026-12-22

Owner finding: on Linux under XWayland a black edge shows where the bubble grows or moves. First step built: while the bubble grows, the window has room for the first and last size from the start (`_growth_room`), so it is not resized at every frame. On all platforms, so they behave the same. Not yet checked by eye. An open bubble that grows still resizes once. If the edge is still seen: give the window a fixed size and set only its input shape to the bubble, so it is never resized while visible. No benchmark: the harness and model path are unchanged.

## Where to start (historical)

The spike in phase 0 costs the least and answers the largest unknown, which is how well existing agents behave through ACP. Everything after it depends on that answer.
