# bot-widget

- Stay on the default branch. Do not create a branch unless asked. A branch that is asked for starts with `feature/`. Ask before committing. Never push on your own: wait until the owner says push, also after a green check or an earlier yes, because a yes covers that push only. Commits may pile up locally; the owner often pushes several of them in one go.
- `botwidget/` is toolkit-free logic; `botwidget/qt_ui/` is the PySide6 UI.
- Test: `QT_QPA_PLATFORM=offscreen .venv/bin/python -m unittest discover -s tests -t .` (unittest, not pytest; logic plus a few offscreen Qt tests). `.venv/bin/python scripts/test-fast` runs the same tests in parallel (about 45 s instead of 4 minutes) and is what `.githooks/pre-push` runs; use it for the full run, and `python -m unittest tests.test_x` for the file you touch.
- An output glitch (repeated text, a leaked tool name, a skill-nudge leftover) is fixed in the one sanitizing stage, `harness/stream_text.py`, and locked with a replay fixture under `tests/replay/`. Keep improving that stage and folding the next glitch into it, instead of adding another one-off patch.
- `git config core.hooksPath .githooks` so `.githooks/pre-push` runs that command when main is pushed and rejects the push when it fails.
- Run live: the widget starts through the OS login item (macOS: Bot Widget (dev) in Login Items), which runs `botwidget --dev` and restarts on .py changes. Check UI changes by eye. Agents never start it any other way (`nohup`, `botwidget --dev` in a shell, `python -m botwidget`): that child belongs to the tool call, gets SIGTERM when it ends, and starts with another environment and focus behavior than the installed app.
- Restart the live widget after a change under `harness/` (the dev supervisor watches only `botwidget/`, and the `harness.agent` subprocess never reloads), and whenever it is not running. The only way is `.venv/bin/python -m botwidget --login-item restart` from the checkout: it stops the widget and lets the OS start it as at login (macOS launchd, otherwise a detached start), and switches the login item on when it was off. Never `kill` plus a manual start. Check first that the bot is idle (`.venv/bin/python -m botwidget read acp:local`, `active` false): a restart cuts a turn off, though it is picked up again afterwards. After 20 seconds `.venv/bin/python -m botwidget --instances` lists one widget and `.venv/bin/python -m botwidget ask acp:local "Zeg alleen: pong"` must answer. Killing only the agent leaves the link closed (`Connection closed`) and it does not come back. The agent command in `widget.json` already uses this checkout through `PYTHONPATH`. Ask the owner before restarting a widget that was running before the session started. A Quit from the owner stays quit until the next login or this restart.
- The macOS dev login item is a small app, `Bot Widget (dev).app`, in `~/Library/Application Support/botwidget/` (built with `cc`; macOS names it, not python, when asking for folder or Accessibility access). `--login-item restart` unloads and loads the plist again, so a changed launcher takes effect; never `launchctl` by hand. A helper that deletes a path it derived (`dirname` and the like) checks what it is first, and a test that patches such a path gives it the real shape, never a bare file in the test home.
- One widget: `python -m botwidget --instances` (a `--dev` supervisor and its child are one). Do not use `pgrep` for that check.
- Fix a bug only with a general fix: one mechanism that covers the whole class of failure (any tool, any phrasing), never a patch for the one tool, word or case that showed it. A list of words per tool is a patch; when a heuristic is unavoidable, one shared list, not one per case. Example: a bot that ends on "ik ga het doen" without a tool call is nudged for every tool (`PROMISE_NUDGE` in `harness/agent/agent.py`), not only for browser questions.
- Every solution that determines behavior in the harness must be generic and abstract: one mechanism that applies to any tool, any phrasing, any skill, any app or browser, never hardcoded or specific to one browser, one word, one skill, one app, or one case that showed it. Derive behavior from general properties (structure, intent, state), not from names, keywords, or word lists tied to a single case. Behavior is enforced through the harness (prompts, gates, checks), not through hardcoded logic in the code.
- A failing test or benchmark on a new or better model is a failure of the harness, not of the model: the harness has over-fitted to the previous model (specific phrasing, tool order, or procedure). Improve the harness generically (abstract the check, widen what counts as correct) instead of patching the code to the new model. A model change is a probe to reflect on the harness logic, not a reason to hardcode behavior.
- Findings from a bot or from the owner always go on the roadmap (`roadmap/` on main; there are no other long-lived branches), in the phase they belong to.
- To talk to a running widget's bot from a shell (the widget needs `"remote_control": true` in widget.json, off by default), use `botwidget bots | ask BOT TEXT | read BOT` (`botwidget/remote.py`; README, Talking to a bot from a shell). From a checkout run `.venv/bin/python -m botwidget ...`: the `botwidget` on PATH may be the uv install, which is another copy.
- A question tagged `[reply:<id>]` from a widget is answered with `~/Projects/bot-widget/.venv/bin/python -m botwidget reply <id> "<answer>"` run on the machine whose widget asked. That delivery uses the same door as `botwidget ask`, so remote control has to be on. The thread is polled only when `gbot doctor` reports `gateway auth: present`.
- `site/` is the static website (no build, deployed by Pages on push to main). `site/face.js` ports `avatar.py` and `animation.py` to canvas; keep them in step.
- Release: `gh workflow run release.yml --ref main -f version=vX.Y.Z` builds and publishes, and creates the tag (see README, Releasing). Never push a `v*` tag by hand. Bump the patch number of the latest tag (v0.1.0 becomes v0.1.1), not the minor one, unless told otherwise; when unsure, ask for the version before starting.
- Pushing: stage only the hunks of the change itself (`git add -p`, or `git apply --cached`); a whole-file `git add` takes along unfinished work of the owner that sits in the same file, and its tests then fail on CI because their code is not pushed
- Pushing: the macOS run skips tests that Linux and Windows run (`skipIf darwin`), and the pre-push hook only runs on macOS. Do not run `scripts/test-linux` by default: push, and let the GitHub run say. Run it only when that run shows a failing Linux or Windows test, to reproduce the Linux side on this Mac and to check the fix before the next push (README, Testing on Linux from a Mac). Run it on its own, in the background, and never chain `orb stop` after it or run another `orb` or `docker` command while it runs: stopping OrbStack in the middle shows up as `Error waiting for container: Canceled: grpc: the client connection is closing`, which is no test failure. Run `orb stop` as a separate command once it has finished. Windows only runs on GitHub
- Pushing: never push to main unless `uvx ruff check .` and the full test suite pass locally. A global `core.hooksPath` skips `.githooks/pre-push`, so run both by hand there.
- Pushing: one push is one CI run. Do not start a second run for the same commit (a re-run, or the release workflow by hand) while the first one runs, and do not push again before it has finished. A run for an older commit that a newer push replaced is cancelled
- Lean loop (Builder, PC): an attempt stays local, is tested and gated there, and is pushed to main only on KEEP; on DROP it is reset locally, with no revert commit on main. On DROP, first run an automatic check-and-fix round before dropping: diagnose the cause from the gate numbers and the saved diff (noise/flaky task vs cost regression vs correctness regression vs impossible premise), then make the smallest targeted fix (e.g. narrow the prompt trigger) and re-gate once with the same 5+5 alternating live runs. Only drop after that fix attempt still fails, or the premise is impossible; never blindly re-run the same attempt. Record the cause and the fix outcome in the `roadmap/04-efficiency.md` log and keep the diff under `~/.local/state/lean-loop/dropped/`.
- After implementing a roadmap item, run `python -m harness.benchmark --json` and `harness/benchmark.py --live` (5 before and 5 after, alternating, as in `roadmap/04-efficiency.md` H9) and record the result on that item. Leave out the live runs only when the item does not touch the harness or the model path, and say so on the item. Tell the owner before starting that the live benchmark takes about an hour (ten live runs, about one per hour in the log), so the owner is not surprised by the wait; compare against the latest entry in the `roadmap/04-efficiency.md` log, not against a single baseline file. After recording the result, show the trend: `python3 scripts/benchmark_trend.py` prints an ASCII chart of the passed score over all gates (KEEP `*` / DROP `x`) plus the last 10 gates with steps and tokens, so the owner sees whether the score improved or degraded.
- Releasing: start it only for a commit whose CI run is green; the run then skips the tests. It tags only after every build succeeded, so no build-only run is needed first. Check that the run's `headSha` is the commit you mean: `gh run list --workflow release --json event,headSha,conclusion`
- Releasing: a version whose release failed has no tag, so use the same number again (delete a leftover draft release first). The next version is the patch number after the latest published release
- Windows SmartScreen: unsigned until `WINDOWS_CERTIFICATE` and `WINDOWS_CERT_PASSWORD` GitHub secrets exist. Buy a standard Authenticode cert, set those secrets, release a new version. Do not spend money from this agent. See README, Windows Authenticode.

## Keep these true

Each of these went wrong once. A test or a rule holds it now; keep both.

- A test run gets a temporary `HOME` (`tests/__init__.py`, checked by `tests/test_isolation.py`). A test never reads or writes the real home, and never assumes OpenBot, Grok Bot or Hermes is installed: a CI runner has none.
- Code that only works on POSIX (process groups, `sh`, file modes, adopting a job after a restart) has `skipIf(os.name == "nt")` tests, because Windows runs only on GitHub. Check `gh run view` after a push.
- A key goes only to `https://`, or `http://` to a machine of your own, never after a redirect, never in an error (`harness/agent/netsafe.py`). Every call that carries a key uses `open_url`, not `urlopen`.
- Stopping a process stops its whole group (`harness/agent/procs.py`). Never `proc.kill()` alone for a command that can start others.
- The dev supervisor ignores `_version.py`: a wheel build rewrites it, and a restart cuts a bot off in the middle of a turn.
- The stream stage (`harness/stream_text.py`) looks only at the end of the text: it runs on every piece of an answer, and a pattern over the whole text made a long answer quadratic (`tests/test_stream_text.py` holds the window).
- Always allow never saves a program that runs other code or commands, in any version or spelling (`never_saved` in `harness/agent/workspace.py`); a rule for one is a regex written by hand.
- A model name is never written in the code: ask the service (`acp_bots.fetch_models`).
- What the bot is told about its tools is what it believes, so it matches the code: the tool descriptions (`harness/agent/workspace.py`, `tools.py`) and `SYSTEM` (`harness/agent/context.py`). Change what a tool does and its description in the same commit. A tool description once said "inside the workspace" while any folder worked, and the bot told the user it could not edit its own code; `tests/test_harness_workspace.py` now fails on that wording
- Always allow is offered from one place, `_always` in `harness/agent/agent.py`, for every question that asks (a command, a file write, a delete, any other tool). A tool is left out only where the saved rule would cover more than was approved, and the reason sits in that function. It once existed for shell and for write_file and edit alone, because it was built into the one code path being worked on, and delete_file and every other tool had none. A new kind of question gets it by going through `_always`, not by a copy of it
- Ruff checks imports, pyflakes and bugbear (an `except` that raises says `from` what; a `zip` says its `strict=`). A dead-code scan (`uvx vulture`) must also read `scripts/`: files there have no `.py`.

## Taskbar

Widget windows never appear in the taskbar, dock or alt-tab; only the tray icon. Do not change these window flags without updating the test.

```python
set_flags(self, Qt.FramelessWindowHint | Qt.Tool | layer)
```

- That call lives in `botwidget/qt_ui/face.py` (`_apply_flags`), `bubble_window.py` (`_apply_flags` and `Trail`), `faces.py` (`ArcCatcher`, `_spawn_guest`) and `marks.py` (the click-through overlay for the bot's notes and circles, tested in `tests/test_marks.py`).
- The `Qt.Tool` flag keeps the window out of the taskbar on Linux, Windows and macOS.
- Linux also writes skip-taskbar in `botwidget/system/linux.py` (`before_show`) before each map.
- The regression test is `NoTaskbarButton` in `tests/test_logic.py`.

## How the bubble and the arc behave

The rules below are what the user expects. A change that breaks one is a bug, also when the tests still pass. A change that moves a rule changes this section and the README in the same commit.

### Bubble
- Pointing at a face opens its bubble with the latest answer, and the field only shows while the pointer is on the bubble or its face
- A background job that fails does not appear as a message from the user. The bot is told, and it restates that error at the start of its reply. A job that finishes cleanly still arrives as it does now
- A new answer opens the bubble by itself and keeps it for the time it takes to read, unless the pointer is on it
- Sending a message closes the bubble, at once and also with the pointer on it: the face says "Thinking" under it until the words of the answer come in. Pointing at the face opens the cloud with the thoughts and the field (while the bot works a light runs along its outline); moving away closes it. The cloud holds thoughts only, "Thinking..." while there are none; a running tool is named under the face instead of "Thinking". While the model (or the agent) is still loading, both say "Waking" instead. A new answer appears word by word
- A question or approval outranks everything in the cloud: clicking the face while one waits never swaps it for the last answer. Without one, a click on a thinking face switches between the thought and the last answer; with the bot idle, a click pins the answer
- The demo checklist goes when the next message is sent
- The bubble stays while the pointer is on the face or the bubble, with a margin around it
- The bubble also stays while words are typed or selected, a draft is in the field, a file waits to be sent, a form was typed in, or the bot works
- Moving the pointer onto the bubble (from the face or from anywhere) gives the bubble the focus, once per visit, on a platform where hover focuses (macOS): its buttons then light up and its field types. A pointer that merely rests there takes nothing
- Keyboard focus that came from resting the pointer on the face never keeps the bubble open, only typing, a click in the field or one of the reasons above does
- The bubble closes shortly after the pointer left: 0.4 seconds, longer while the pointer moves faster than 300 pixels a second, never beyond 1.5 seconds
- The bubble closes at once on Escape, when another face opens one, when a face is dragged, when the pointer clicks outside it, and when /screenshot starts
- The bubble closes when another window is clicked into with nothing typed, and where the pointer position is unknown (Wayland) it closes the moment the pointer is not on it
- An unread answer closes after its reading time unless the pointer was on it
- Clicking inside the bubble never opens or closes it
- Clicking the face while its bubble is open pins the bubble: it stays when the pointer leaves or another window is clicked, and the face keeps looking straight at you. Clicking the face again lets it go, and it then closes the usual way
- When the pointer leaves a menu page, the bubble closes the way it always did. The next hover, within page_memory_s seconds (60 when that key is absent from widget.json), opens that same page. After that many seconds the next hover opens the normal chat. A click away closes the bubble and forgets the page at once. Escape on a page or any sub-screen returns straight to the chat bubble and forgets the page (never one level up). A page shown under the pointer asks to be activated (`requestActivate`), including one that page memory restored, because a tool window otherwise never receives Escape. A line on that page does not swallow the key. Escape on the chat closes the bubble. The page is not written to config. A click on the face, or the line back to the command list, also forgets it. The chat that a click on the face brings back keeps nothing of the page's area: it closes when the pointer leaves, not only once the pointer is outside where the page was
- The chat input field has a "/" button at the far right. Clicking it shows the slash-command list inline under the field. Typing "/" in the field does the same. Right-click on the face also opens this inline list (there is no separate command screen). While the command list is visible, the bubble's chat text (messages) is hidden; it returns when the list closes (Escape, picking a command, or deleting the "/"). The "/" button is hidden while the list is open, and is a stop square while the bot works (a click on it, or Escape, stops the turn). A list taller than the chat band scrolls inside the bubble. The field accepts typing only when no command list is up

### Arc
- The arc opens when the pointer is near the top middle of the screen, on the /bots page, or when a face is dragged into it
- Pointing at a bot on the desktop never opens the arc
- An open arc stays while the pointer is on the arc or one of its bots, or a bot is dragged, and closes shortly after the pointer left all of them
- Escape or a click outside closes the arc

### Pointer
- The pointer position decides where the platform gives it; enter and leave events only back that up, because a drag ends without a leave
- Buttons and rows light up from the pointer position, because the widget is rarely the app in front

### Screenshot and attachments
- Double-click on a face or /screenshot closes the bubble, darkens every screen and cancels on Escape or a right-click
- The picture waits in the field as an attachment, the bubble stays open for it, and nothing goes out until the user sends

### The bot
- An approval shows a dot and a cloud with Accept and Decline, and Always allow when the agent offers to remember the command. The cloud opens by itself when the approval comes, also when the pointer is elsewhere, and goes by itself after the time it takes to read unless the pointer is on it; the dot stays. It waits ten minutes, and is logged with who answered
- A relay status of stuck or needs you shows that same dot. start and done do not. With no local approval the bubble shows the status line, not Accept or Decline
- A widget running from a checkout with newer code (out, or pulled but not running) shows a blue arrow up at the top left of each face. It updates and restarts itself when no bot is in use and Install updates automatically is on; otherwise a click on the arrow (tooltip: newer code is out) opens /settings, which starts with the button. An update hides the widget at once; it comes back if the pull or the restart fails
- A turn that a restart cut off is picked up again when the widget is back
- The eyes follow the pointer wherever it is

## Desktop accessibility

- The user never runs an install command for this. Linux reads AT-SPI through PyGObject and the Atspi 2.0 typelib a GNOME desktop already ships (`gir1.2-atspi-2.0` and `python3-gi` in `botwidget/system/a11y.py`). `python3-pyatspi` is not a dependency. `botwidget doctor` links that system `gi` into the venv when it is missing. Importing `botwidget` does not. When `gi` is missing the probe says to run `botwidget doctor`.
- Startup logs once whether accessibility is available and why. The same line is in the harness runtime facts, and the read-only `accessibility` tool can name a running application.
- Windows (UI Automation) and macOS (AX) are named in that module and not implemented. A PolicyKit install is only for a desktop that is actually missing the typelib, and only after the user agrees in the widget. Do not print a sudo line.
