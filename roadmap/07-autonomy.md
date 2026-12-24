# Daily MacBook wishes (t1141u)

Tests-first plan for five wishes Stefan asked for on 2026-11-24, because he uses bot-widget every day on his MacBook (and `--dev` on the PC). Nothing in this file is built yet. Each work block is one Grok Build `/goal` (or a local llama.cpp pass for logic and tests), small enough for the 3% Grok Bot budget cap. Prefer the local model for simple blocks. Stay on `main`. `widget.json` is never committed. A test widget uses a temporary config. Only one `--dev` widget at a time (`python -m botwidget --instances`). No manual sudo: a missing system package is installed only through the app's PolicyKit consent, after a yes in the widget (`botwidget/system/control.py`, `CONSENT`, and AGENTS.md).

Findings belong on `roadmap/` on main (AGENTS.md). This file is the plan; the design questions at the end are the only ones that need a General or Stefan decision before the matching block is built.

## What already exists (shared)

- Slash commands, including `/screenshot`, `/feedback` and `/demo` (dev only): `botwidget/menu_pages.py` `COMMANDS` (19–22), `commands()` (32–55); dispatch in `botwidget/qt_ui/face.py` `on_user_message` (1825–1852), `start_screenshot` (717), `open_feedback` (1672–1689), `_start_demo` (1874–1881). Tests: `tests/test_feedback.py`, `tests/test_screenshot_discoverable.py`, `tests/test_screenshot_mode.py`, `tests/test_skill_commands.py`, `tests/test_demo_command.py`, `tests/test_slash_button.py`.
- Approval and question cloud: Accept / Decline / Always allow, a pending dot, a ten-minute wait, typed answers to an open question (`face.py` `_attention_blocks` 1988–2028, `_attention_command` 1456–1466, `_open_question` 1969–1979, `_give_answer` 2044–2054). ACP decisions go through `AcpLink`; OpenBot approvals through `_send_attention`. The approval log is append-only from the widget (`harness/approvals.py`). Shell: `botwidget approve|decline` in `botwidget/remote.py` (needs `"remote_control": true`, off by default).
- Skills in the lean agent, advertised as slash commands: `harness/agent/agent.py` `_advertise_skills` (186–191), `_skill_target` / `_run_skill` (202–278), `SKILL_IDLE_S = 600` (73), nudges when a skill turn ends without a tool call. Tests: `tests/test_harness_skills.py`, `tests/test_skill_commands.py`.
- Background shell jobs that outlive the bubble and are adopted after a restart, with a timeout, a cap, and secret redaction, but no stall detector for a silent job: `harness/agent/jobs.py` (`JobRunner.start` 203, `_watch` 329, `adopt` 283). Tests: `tests/test_harness_jobs.py`.
- Scheduler-like behaviour today is only UI timers, start-at-login, and GitHub update checks: `botwidget/qt_ui/app.py`, `botwidget/updates.py` `newer_release` (53), `botwidget/startup.py` `set_enabled` (35–44), `botwidget/supervisor.py`. There is no widget-native routine list or watchdog.
- OpenBot already has routines of its own; the widget hides those messages from the chat (`botwidget/openbot.py` `_chat_text`, 206–207: `source == "routine"` returns empty). That is OpenBot's scheduler, not the widget's.
- Settings live in `widget.json` under the app data dir (`botwidget/config.py` `APP_DIR` / `CONFIG_PATH`, 10 and 66–67; `SETTING_KEYS` 70–72, comment: "no secrets go in here"). Paths: Linux `~/.config/botwidget` (`system/linux.py` `data_home` 168–170), macOS `~/Library/Application Support/botwidget` (`system/macos.py` 50–51), Windows `%APPDATA%\botwidget` (`system/windows.py` 135–136). Tests isolate `HOME` (`tests/__init__.py`, `tests/test_isolation.py`) and point `CONFIG_PATH` at a temp file (see `tests/test_skill_commands.py` `_temp_config`).
- Secrets today: OpenBot's Bearer token is read from OpenBot's own headers file (`config.py` `HEADERS_FILE` 16, `openbot.py` `read_auth_token`). The lean agent refuses private paths (`harness/agent/tools.py` 42–43) and redacts keys in job output (`jobs.py` `redact` 70). There is no OS keychain, and no consent gate before a secret is used. Computer-control PolicyKit consent is designed but the in-widget dialog is not built (`system/control.py` 14–21, `CONSENT["built"] is False`; still open in `roadmap/05-roadmap.md`).
- Phase 6 on the lean-backend roadmap ("Self-modify", `05-roadmap.md`) is a different idea: the widget taking a roadmap coding task itself. Do not fold these wishes into that phase.

## Order

The consent/confirm primitive is the foundation of wishes 1, 3 and 5. Build in this order. Do not start a later wish until the earlier one's unit tests and smoke are green, except that later tests may be written as soon as the interfaces exist.

0. Confirm primitive (shared)
1. Wish 1 — feedback, confirm the exact text, send only after yes
2. Wish 5 — vault (OS keychain, consent before each use)
3. Wish 3 — suggest a widget action and run it only after yes
4. Wish 4 — long-running goals without slash commands, stall detection, report back
5. Wish 2 — self-wake routines and a watchdog (uses 4 to do the work, 0 to confirm a new routine)

## 0. Confirm primitive

**Removed 2026-12-24.** It was built but the app never asked a confirm. `botwidget/confirm.py` and `ask_confirm` are in git history.

**Why first.** `/feedback` sending the wrong text, a suggested `/screenshot`, and every vault read all need the same rule: show the exact payload, and act only after an explicit yes for that payload.

**What exists.** The approval cloud and OpenBot questions (citations above). `confirm_remove` on a menu row is a second click, not a payload confirm (`menu_pages.py` `_remove_button` 136–139). None of these hash a body of text and refuse a yes that no longer matches.

**Design.** A toolkit-free module `botwidget/confirm.py`. One pending `ConfirmRequest` per bot: `id`, `kind` (`feedback` / `action` / `vault` / `routine`), the exact `payload` string the user saw, a hash of that payload, the callback name, and an expiry (use the same ten-minute window as approvals unless a test needs a shorter one). The bubble renders the payload in a `code_block` (or wrapped text) plus Yes and No. A Yes is accepted only when the hash still matches; a typed "yes" in the field counts only while this request is the open question. No "Always allow" for `feedback` or `vault`. Decline, timeout, a changed payload, or a second request replacing the first, all leave the action unrun and write a line to the approval log (`harness/approvals.py` `record`). Logic stays out of `qt_ui/`; the face only shows blocks and forwards the click, the same way it does for approvals.

**Tests first**

- Unit (`tests/test_confirm.py`): yes with the same hash runs the action once; yes after the payload changed is refused; no / timeout / a second request never runs it; `feedback` and `vault` cannot be marked always-allow; a typed yes is ignored when no confirm is open.
- Offscreen smoke: a temp-config face shows the payload and the Yes/No row; clicking Yes calls the stub once; clicking No does not.

**Blocks**

- **0a.** Write the unit tests and the offscreen smoke (no implementation yet; they fail).
- **0b.** Implement `botwidget/confirm.py` and hook it into `_attention_blocks` / `_menu_command` so Yes/No and a typed answer work. Local model is enough.

**Depends on.** Nothing. **Unlocks.** 1, 3, 5, and the "save this routine?" step of 2.

## 1. The bot posts feedback itself, only after a yes for that exact text

**Removed 2026-12-24.** `botwidget/feedback.py` was never used by the app; git history has it. `/feedback` still opens the prefilled issue page.

**What exists.** `/feedback` opens a prefilled GitHub new-issue page in the browser. The title is always "Feedback". The body is only version, OS and install kind. The app has no GitHub token (`menu_pages.py` `feedback_issue_url` 58–64; `face.py` `open_feedback` 1672–1689). Tests lock that shape and the absence of a token (`tests/test_feedback.py`). The user is expected to type the report in the browser. That is how a report can go out without Stefan having agreed the wording in the widget, and also how the bot cannot "post feedback itself".

**Design.** `/feedback`, or a clear user ask such as "send this feedback: …", never posts on its own. The widget (or the bot) prepares a draft title and body, shows that exact text through the confirm primitive, and only then sends. If the user has not supplied the wording, the bot asks what to send and waits; it must not invent a report. After a yes for that exact text:

- Prefer `gh issue create` against `Menziess/bot-widget` when `gh auth status` is already good (gh's own store, not widget.json).
- Otherwise open the existing prefilled issue URL, now filled with the confirmed title and body, and tell the user the browser still needs Submit.
- Once the vault exists, a stored GitHub token may be used, and only after a second, vault-kind confirm for that use.

Keep the no-token browser path as the fallback so a machine without `gh` still works. Never put a token in the URL, in a log, or in the bubble. Do not offer Always allow.

**Tests first**

- Unit: a draft is required; an empty or model-invented body (no user-supplied wording and no confirmed edit) is refused; yes posts exactly the confirmed title and body (the sender is a stub); no / a changed body / a second yes does not call the sender; the URL still contains no token; `feedback_issue_url` accepts a confirmed title and body.
- Offscreen or subprocess smoke with a fake `gh`: `/feedback` with a given text, decline, assert the fake was not called; repeat with yes, assert one create with that exact body.

**Blocks**

- **1a.** ✅ Tests above, including an extended `feedback_issue_url`. (`tests/test_feedback_confirm.py`)
- **1b.** ✅ Draft + confirm + stubbed sender; browser fallback with the confirmed text. Local model. (`botwidget/feedback.py`)
- **1c.** Real `gh issue create` path, skipped in CI when `gh` is not logged in. Only after 1b is green. A live smoke is a `--dev` widget with a temp config, never the daily MacBook widget, and should target a dry-run or a throwaway issue only with Stefan's yes.

**Depends on.** 0. Vault (5) is optional and only for 1c's token fallback.

## 2. Self-wake via routines, with a watchdog

**What exists.** Start at login, update checks, Qt timers, the `--dev` supervisor (`supervisor.py`, `instance.py`: a supervisor and its child are one widget). OpenBot routine messages are hidden in the chat (citation above). Grok Bot routines live in Grok Bot, not here. Jobs have a timeout and adopt-after-restart, not a routine schedule. Phase 6 is not this.

**Design.** Widget-native routines, in the widget process, so they run whenever the widget is running (including after login). They do not wake a powered-off machine and they do not install launchd, systemd or Task Scheduler units in v1. A routine has an id, a name, a schedule or a trigger (cron-like interval, or an event such as "widget started"), a bot, a prompt or a goal id, and enabled/disabled. When it fires, the widget asks that bot, or starts a wish-4 goal, and reports in the bubble with a clear "this was a routine" line (do not silently hide it the way OpenBot routine source is hidden).

Watchdog: a heartbeat file under `APP_DIR` (last progress time, routine id, pid). If a run makes no progress for a set interval, mark it stalled, tell the bubble, and refuse a second overlap of the same routine. A `--dev` reload must adopt or drop the run cleanly, the same way jobs are adopted. Saving or enabling a new routine uses the confirm primitive.

Storage is a design question (below). Do not put routine payloads in `widget.json`, and do not put secrets there.

**Tests first**

- Unit (`tests/test_routines.py`): parse a schedule; a due routine fires once and not again until the next due time; a disabled routine does not fire; a hung run with a frozen heartbeat is stalled and reported; a second overlap is refused; a reload adopts a still-running run; a confirm is required to enable a new routine.
- Smoke: a `--dev` widget with a temp config and a +20 s routine; it fires, the bubble shows the routine line, the watchdog marks a stuck fake run. Not on the daily config. Check `python -m botwidget --instances` first.

**Blocks**

- **2a.** Tests for the store, the scheduler clock, and the watchdog (fake clock).
- **2b.** Store + in-process scheduler behind a `--dev` flag or a hidden setting until the smoke is green.
- **2c.** Wire firing to a bot prompt or a wish-4 goal, the bubble line, and the confirm on save. Smoke on the PC with a temp config.

**Depends on.** 0 for "save this routine?". 4 for "run this goal", otherwise a plain prompt is enough for a first smoke. **Unlocked by.** 4, but 2a/2b can start after 0 if 4 is still in flight.

Event-triggered routines via a script watcher are an open extension of this wish (2026-12-09, below). The design above still stands: a routine may name a trigger, and this extension is the cheap check in front of that trigger.

## 3. Suggest a widget action and carry it out with a built-in feature

**What exists.** The bot can already *use* tools and the user can already pick `/screenshot` (citations above). There is no path for the bot to propose "shall I take a screenshot?" and, after yes, call `start_screenshot()`. Computer-control actions already require an approval (`system/control.py` `perform(..., approved)` 236). Windows and macOS computer control are named and not implemented (`system/control.py` 5–6); do not suggest those there.

**Design.** A small allow-list of *widget features* the bot may propose, each mapped to an existing handler: `/screenshot` → `start_screenshot`, `/settings` → `open_menu("settings")`, and later others that already exist. The model (or a deterministic hint) may only *suggest*. The confirm primitive shows the action name and what it will do ("I'll open screenshot mode; you still pick the region, and nothing is sent until you send"). On yes, the face runs that handler. On no, it does nothing. Screenshot mode stays as it is today: the picture waits in the field and nothing goes out until the user sends (AGENTS.md, Screenshot and attachments). Feedback, vault, quit, install, and sending a message are never auto-run from this list. Whether a later "Always allow for /settings" exists is a design question; v1 can confirm every time.

**Tests first**

- Unit: a suggestion for `/screenshot` does not start mode until yes; yes calls `start_screenshot` once; no does not; an unknown or disallowed action (quit, feedback, vault, send) is refused even if "yes" is injected; a suggestion is just a confirm, not a user message in the outbox.
- Offscreen smoke: temp-config face, inject "shall I take a screenshot?", Yes, screenshot mode starts and the bubble closes the way `/screenshot` already does (`test_screenshot_mode.py` is the pattern).

**Blocks**

- **3a.** Tests and the feature map (no model required).
- **3b.** Hook suggestions from the lean-agent tool side or a widget-side "propose_action" the face understands; dispatch only through confirm. Local model for the wording; the gate is deterministic.

**Depends on.** 0. **Unlocks.** 4, which may suggest the next step of a goal.

## 4. Work on a goal for a long time without slash commands

**What exists.** Skills start when the message begins with `/name` (`agent.py` `_skill_target` 202–212). A skill that waits more than `SKILL_IDLE_S` (600 s) is dropped so the chat can answer (73, 220–223). Skill nudges cover a turn that ends without a tool call, not a long silence. Jobs cover background shell work with a timeout, not a user-level goal. There is no intent recognizer that starts a skill without a slash, and no stall report in the bubble.

**Design.** This is not phase 6 self-modify. A "goal" is a user intention that may run for minutes to hours: recognize it, start (or attach) a skill or a job, watch progress, detect a stall, and report.

Intent: a small, toolkit-free classifier in the lean agent. Prefer a tight rule first (clear task verbs plus an object, and not a short question) and only then a local-model check. If unsure, ask "Shall I start this as a background goal: …?" through the confirm primitive, rather than starting a skill by accident. Starting a skill still loads the same skill body as a slash command, so existing skill tests stay the source of truth.

Progress and stall: reuse `skill_active` and job heartbeats. If there is no tool call, job output, or user reply for a stall interval (shorter than `SKILL_IDLE_S` for the watchdog ping, longer before giving up), post a status line in the bubble ("this goal has made no progress for N minutes") and optionally nudge once. A finish calls `done` as today and reports the result. A restart adopts the goal the way jobs are adopted.

**Tests first**

- Unit: "please keep refactoring X until the tests pass" starts (or proposes) a goal without a slash; "what time is it?" does not; a slash skill still wins when the message starts with `/name`; a frozen heartbeat is a stall and produces one report; a later tool call clears the stall; adopt after restart still reports.
- Smoke: `--dev` temp config, a fake skill that sleeps without progress, the bubble shows the stall line, then a finish report. Local model or a scripted fake agent (`tests/fake_acp_agent.py`).

**Blocks**

- **4a.** Tests for intent (rule-based) and stall accounting, against the existing skill store.
- **4b.** Rule-based intent + "shall I start this as a goal?" confirm; start the existing skill runner.
- **4c.** Stall monitor + bubble report + adopt on restart. Keep `SKILL_IDLE_S` as the "give up waiting for the user" timer; do not overload it as the stall timer.

**Depends on.** 0 (and 3 if a goal step is a widget action). **Unlocks.** 2c's "run this goal".

## 5. Vault: secrets in the OS keychain, consent before each use

**What exists.** No keychain wrapper. `widget.json` is not for secrets (`config.py` 66). Private paths are refused; job output is redacted. OpenBot's token stays in OpenBot's headers file; do not silently migrate it in v1. Tests must never touch the real keychain of the daily login (temp `HOME` already isolates most tests; still use a fake backend by default).

**Design.** A thin `botwidget/vault.py` over the platform stores: macOS Keychain, freedesktop Secret Service, Windows Credential Manager. The recommended backend is the `keyring` library, which already maps to those three, plus a fake backend for tests. The service name is fixed (e.g. `botwidget.vault`). Values never go to disk under `APP_DIR`, never into `widget.json`, never into logs, never into the bubble, and never into a model prompt. `get` requires a confirm of kind `vault` that names the secret's id and the reason ("post the confirmed GitHub issue", "log in to …"), not the secret itself. There is no Always allow on `get` in v1. `set` and `delete` also ask, and show only the id. Cross-platform: one module, three OS backends through `keyring`, CI uses the fake. A live smoke on the MacBook or the PC writes a throwaway secret, reads it after a yes, and deletes it.

**Tests first**

- Unit with a fake backend: set/get/delete; get without a matching yes returns nothing; a yes for secret A cannot read secret B; a declined get is logged without the value; redaction still applies if a value ever crosses a log path; the fake is the default in tests, so the real keychain is never opened under the isolated `HOME`.
- Live smoke (manual, not CI): one throwaway secret on the real Keychain or Secret Service of a test profile, yes to read, then delete. Confirm in the widget. Not the daily `widget.json`.

**Blocks**

- **5a.** Tests and the fake backend.
- **5b.** `botwidget/vault.py` + `keyring`, confirm on get/set/delete, no secret in logs. Local model.
- **5c.** Optional: a `/vault` or `/settings` row that lists secret *ids* only. Live smoke. Then, if wanted, the GitHub-token fallback for 1c.

**Depends on.** 0. **Unlocks.** 1c's token fallback, and any later login the bot must use.

## 6. Task list: the agent works through tasks on its own (t1354u)

The lean agent works the oldest queued task, one at a time, through the same turn loop and the same approval questions as chat. General can add a task from the shell and gets one wake when a task finishes, fails, waits, or stalls. This is the list wish 4 runs. The intent classifier in section 4 stays a separate block, and phase 6 self-modify stays a different idea. No Qt on this path. The signatures below are what `tests/test_tasks.py`, `tests/test_tasks_cli.py`, and `tests/test_tasks_notify.py` import. Those tests are `@unittest.expectedFailure` until the modules exist; when one passes, drop its decorator in that same change. This block does not add the modules.

### Store

The module `harness/agent/tasks.py` keeps one `tasks.json` in the agent state directory (`HARNESS_AGENT_DIR`, beside `session.sqlite`). The file is `{"next": 2, "tasks": [...]}`. A write uses a temp file in that directory and then `os.replace` (`os` imported at top level). A failed replace leaves the previous file and raises.

```python
class TaskStore:
    def __init__(self, state_dir: str): ...
    def add(self, title: str, body: str = "") -> dict: ...
    def get(self, key: str) -> dict | None: ...
    def list(self) -> list[dict]: ...  # oldest key first
    def transition(self, key: str, status: str, *, result: str = "", sha: str = "") -> dict: ...
    def append_progress(self, key: str, line: str) -> dict: ...
    def heartbeat(self, key: str, now: float | None = None) -> dict: ...
    def delete(self, key: str) -> None: ...
    def stop(self, key: str, reason: str) -> dict: ...
```

The call `add("Fix the door", "until it shuts")` stores that second string as the goal and returns the task. Keys are `T-1`, then `T-2`. Saved `next` survives a delete, so after `T-2` is removed the next add is `T-3`. One task is `{"key", "title", "status", "body": {"goal", "progress", "result"}, "created", "updated", "sha", "heartbeat", "tries", "stalled"}`. Timestamps are UTC `YYYY-MM-DDTHH:MM:SSZ`. Heartbeat stays `0.0` until a run starts. Statuses are `queued`, `in_progress`, `waiting_on_stefan`, `done`, and `failed`. Legal moves are queued to `in_progress` or `failed`, in progress to `waiting_on_stefan` or `done` or `failed`, and waiting to `in_progress` or `done` or `failed`. Done and failed are terminal. Done requires a result that is not blank. Any other move raises `ValueError`. A missing key raises `KeyError` from transition, delete, and stop. Stop sets `failed` and stores the reason as `body.result`.

### Runner

The callable `run_goal(task)` is synchronous and returns a `GoalResult`. Tick returns the key it ran, or `None` when it ran nothing.

```python
class GoalResult(NamedTuple):
    ok: bool
    result: str = ""
    sha: str = ""
    waiting: bool = False

class TaskRunner:
    def __init__(self, store, run_goal, *, stall_s: float = 600, max_tries: int = 3,
                 notify: list[str] | None = None, clock=None): ...
    def tick(self, now: float | None = None) -> str | None: ...
    def note_progress(self, key: str, line: str, *, now: float | None = None) -> None: ...
    def stall_check(self, now: float | None = None) -> str | None: ...
    def adopt(self) -> dict | None: ...

async def run_task_turn(agent, task: dict, session_id: str) -> GoalResult: ...
```

Tick never starts a second task while one is `in_progress` or `waiting_on_stefan`. When idle it takes the oldest queued task, sets `in_progress`, sets the heartbeat to now, and calls `run_goal` once. Waiting true wins over ok and becomes `waiting_on_stefan`; a later tick does not resume it and does not start the next task. A pass is ok true, waiting false, and a result that still has text after `strip`: status `done`. Anything else is a failed check: `tries` increases and the status stays `in_progress` until `max_tries`, which sets `failed` and stores that result. A non-empty sha is saved on the task. The next idle tick takes the next queued task.

The function `run_task_turn` is the production `run_goal`, wrapped in `asyncio.run` only when no loop is running. It calls `agent.prompt` with the goal (`body.goal`, or the title when the goal is empty) and does not change `agent.tools.permission`. A write still goes through `_use_tool`, so the bubble still asks, and allow-all stays off. Ok is true only when `stop_reason` is `end_turn` and the answer starts with `done: ` plus a non-empty result. A declined tool or a `refusal` is ok false. A checkable done_when and retry progress are open (2026-12-09, below). They do not change this paragraph until they land.

Stall check uses `stall_s` (default 600), the same idea as a job that stops making noise. On the one `in_progress` task, `now - heartbeat >= stall_s` with `stalled` false sets `stalled` and returns the key. A later check with no new progress returns `None`. Note progress appends one line, sets the heartbeat, and clears `stalled`. The store method heartbeat clears `stalled` without a line. Tick and stall check read the file each time. Neither progress nor heartbeat wakes. Adopt reads `tasks.json` again: the same `in_progress` key stays `in_progress`, `run_goal` is not called, and no row is inserted. No such task returns `None`.

### Commands and the shell

The function `tasks_command(text, store, *, actor)` in `botwidget/tasks_cmd.py` returns `None` unless the text is `/tasks` or starts with `/tasks `. Actor is `user`, `bot`, or `cli`. `format_task` and `format_list` live next to the store. The list is one `key status title` line per task, or `(no tasks)`. Show is `format_task` with no trailing newline: key and status, title, `goal: `, `result: `, `sha: `, then `progress:` and one `- ` line per entry. Stop sets `failed` and returns `T-1 failed: <reason>` (`stopped` when the reason is missing). Delete returns `deleted T-1`. Add `--title Hi --body G` from `bot` or `cli` returns `added T-1` and stores `G` as the goal. A user gets `only the bot can add a task` and the file does not change. The bubble will call this before it sends a turn; that hook is not part of this block.

```text
python -m botwidget task add --title Hi [--body G] [--state-dir DIR]
python -m botwidget task list [--json] [--state-dir DIR]
python -m botwidget task show KEY [--json] [--state-dir DIR]
```

The module `botwidget/__main__.py` handles `task` before it imports Qt. `botwidget/task_cli.py` `main(argv) -> int` talks only to the store. Add prints the new key. List and show print the same text as `/tasks`, or the task dict as JSON with `--json`. A missing key exits 1 and stderr contains `no such task`. `--state-dir` wins over `HARNESS_AGENT_DIR`. With `"remote_control": true` (off by default; this design leaves it off) a shell can already `botwidget ask` the local bot. The task CLI does not need that flag or a bubble: it writes `tasks.json`, and the agent reads that file on tick.

### Wake

One wake when the status becomes `done`, `failed`, or `waiting_on_stefan`, and one when `stalled` flips to true. Progress and an already-flagged stall send nothing.

```python
def wake_message(key: str, status: str, result: str, sha: str = "") -> str: ...
def send_wake(command: list[str], message: str) -> None: ...
def notify_command(settings: dict | None = None) -> list[str]: ...
def default_notify_command() -> list[str]: ...
```

The call `wake_message("T-1", "done", "tests passed", "abc")` returns `T-1 done: tests passed [sha abc]`. An empty sha leaves the bracket off. The result is one line with internal whitespace collapsed. A stall uses the status word `stall` and the result `no progress`; the stored status stays `in_progress`. Send wake calls `subprocess.run` (`check` false, no shell, timeout 30) as `command + [message]`. The tasks module imports `subprocess` at top level. An empty command returns without that call. A missing program, a non-zero exit, or a timeout logs one warning on logger `harness.agent.tasks` and does not raise. `notify_command({"task_notify": ""})` returns `[]`. A command string is `shlex.split`. A missing key uses `default_notify_command()`, the expanded path `~/dotfiles/agents/skills/gbot/scripts/wake-general`. The code names no person and reads no token. The runner `notify` argument overrides this (`None` means `notify_command()`). The implementation adds `task_notify` to `SETTING_KEYS`. Tests pass a fake command and never run the real script.

## Build rules (every block)

- Tests first, then the code that makes them pass. Unittest, not pytest: `QT_QPA_PLATFORM=offscreen .venv/bin/python -m unittest discover -s tests -t .` (AGENTS.md). A logic change lives in `botwidget/` or `harness/`, not in `qt_ui/`, unless it is a bubble hook.
- One general mechanism, not a one-off for `/screenshot` or `/feedback` (AGENTS.md: "Fix a bug only with a general fix").
- Temporary `HOME` and a temporary `CONFIG_PATH` in tests. Never read or write the real widget.json. Never assume OpenBot, Grok Bot or Hermes is installed.
- Cross-platform: Linux, macOS, Windows. POSIX-only behaviour needs `skipIf(os.name == "nt")`. The macOS CI run skips some tests; Windows runs only on GitHub.
- Pushing main runs ruff and the suite (`.githooks/pre-push`). Stage only the hunks of the change (`git add -p`). Do not commit `widget.json`. Ask before a commit if this plan does not already cover that push.
- A live smoke uses `python -m botwidget --instances` first, a temp config, and never a second `--dev` next to the daily widget.
- System packages: PolicyKit consent in the widget, no sudo line (AGENTS.md, `system/control.py`). The PolicyKit dialog itself is a separate open item and is not required for 0–5a unless a block actually needs a missing typelib or tool.

## Design questions (for General / Stefan)

Only these need a decision. The plan can start on 0, 1a/1b, 3a, 4a and 5a with the recommendations below.

### Q1. How does a confirmed feedback report actually go out?

- **A.** Only open the prefilled GitHub issue page (user still clicks Submit in the browser). Safest, but the bot does not "post itself".
- **B.** After yes, `gh issue create` when `gh` is already logged in; otherwise fall back to A.
- **C.** After yes, GitHub API with a token from the vault (needs 5, and a vault confirm for that use).

**Recommendation:** B for the first send path, A as the fallback, C only after the vault is in. The hard rule in every option is the confirm of the exact text. Do not invent wording.

### Q2. Do suggested widget actions need a yes every time, or may some be always-allowed?

- **A.** Every suggested action needs a yes, every time (v1).
- **B.** A tight allowlist may be "Always allow" per action, never for feedback, vault get, send, quit, or install. Screenshot mode still needs a yes, because it captures the screen; the user still has to send the picture afterwards.
- **C.** The model chooses when to ask. Rejected: that is how unconfirmed feedback happens.

**Recommendation:** A now, B later if the yes-prompts get noisy, with the exclusions in B. Not C.

### Q3. Where are routines stored?

- **A.** `routines.json` (or a sibling) under `APP_DIR`, next to `widget.json`, not inside it.
- **B.** A sqlite file, like the lean-agent session store.
- **C.** OS schedulers (launchd / systemd user units / Task Scheduler).

**Recommendation:** A in v1. The widget is already a login item, so an in-process scheduler is enough and stays cross-platform. B is fine if the file grows, but it is more machinery. C needs extra privileges, differs per OS, and is harder to test in the isolated `HOME`. Revisit C only if routines must fire when the widget is not running.

### Q4. Which vault backend?

- **A.** The `keyring` library (macOS Keychain, Secret Service, Windows Credential Manager), plus a fake backend for tests.
- **B.** Hand-written ctypes/native wrappers for each OS.
- **C.** An encrypted file under `APP_DIR`.

**Recommendation:** A. It is the cross-platform standard and keeps tests off the real store. Not C for real secrets. Not B unless `keyring` fails on one of Stefan's machines. OpenBot's existing headers file stays where it is in v1; do not copy that token into the vault unless Stefan asks.

## Settled decisions (2026-11-24)

General approved these on 2026-11-24. The recommendations are now the design; only the open-question history remains above.

### Q1. Feedback send path: B
After a yes for the exact text, `gh issue create` when `gh` is already logged in; otherwise open the prefilled GitHub issue page (user still clicks Submit). A (browser-only) is the fallback. C (GitHub API with a vault token) only after the vault is in, and only with a vault-kind confirm for that use. The hard rule: confirm the exact text. Do not invent wording.

### Q2. Suggested actions: A
Every suggested action needs a yes, every time, in v1. Not C. A later tight allowlist (B) may be considered if prompts get noisy, still excluding feedback, vault get, send, quit, and install, and still confirming screenshot.

### Q3. Routine storage: A
`routines.json` (or a sibling) under `APP_DIR`, next to `widget.json`, not inside it. In-process scheduler. Not OS schedulers in v1.

### Q4. Vault backend: A
The `keyring` library plus a fake backend for tests. OpenBot's headers file stays where it is in v1.

## Next: lean turns (see 04-efficiency.md H8)

After block 5 (vault), the order is the eight H8 blocks in
`roadmap/04-efficiency.md` (stop/Esc cancel, stable prefix first, adaptive
window, ack-first, thumbs-up or silence, lazy skill body, autonomy via
`confirm.py` for writes only, short skill summary return), then LoopDetector,
verify-before-done and `Tools.hide` per turn. Block 7 reuses the confirm
primitive from block 0 here.

## Open items, 2026-12-09

Trackmind, "Your agent did not get dumber at 2 a.m." (21 Nov 2026): https://x.com/0xTrackmind/status/2124105677748527453. Two failures in that guide match the task runner in section 6. Today `run_task_turn` in `harness/agent/tasks.py` marks done when `stop_reason` is `end_turn` and the answer starts with `done: ` plus a non-empty result. That is the model's own line. A failed check stores `body.result`, and `note_progress` can append a line, but the next `agent.prompt` is only the goal (`body.goal`, or the title). A loop-detector stop (`LoopDetector` in `harness/agent/turn.py`: the same call, a tool failing again, or too many searches) is a notice in that turn, not a progress line the next attempt reads.

Eric Zakariasson on Grok Bot 1.4.0 (1 Dec 2026): https://x.com/ericzakariasson/status/2127826563123278297. A bot starts when something happens, instead of a routine that checks on a schedule and often finds nothing.

Open, tests first, each through the normal KEEP/DROP gate, in this order. The two task items change the runner on the model path, so each gets `harness/benchmark.py --live`, 5 before and 5 after, alternating, as in `roadmap/04-efficiency.md` H9, when it is implemented. This docs commit does not implement them, so those runs have no result yet. The watcher does not change the harness or the model path, so that live pair is left out there.

- **Tasks get a checkable done_when** (medium). Add an optional check, a command or a test named when the task is added. The runner sets done only when that check exits 0. With no check named, the `done: ` rule above stays. Why: the guide's done_when line is the contract, and an answer that starts with `done: ` is the model reporting its impression. A command that can exit non-zero is evidence that can say no. Tests: a task whose check exits 0 is done; a check that exits non-zero stays not done even when the answer starts with `done: `; a task with no check still follows the `done: ` rule; the check is the command stored at add time, not one the model invents at the end. Benchmark: live 5+5 when this lands. Not run on this docs commit.
- **Retries continue from task progress** (small). Write each attempt's result and reason, including a loop-detector stop, to `body.progress`, and include that progress in the next attempt's prompt. Why: the guide says state that is only in the chat is dropped on the next run, and a retry that cannot see why the last attempt stopped repeats it. Tests: a retry prompt contains the earlier progress, including a loop-detector stop line. Benchmark: live 5+5 when this lands (the next prompt is what the model sees). Not run on this docs commit.
- **Event-triggered routines via a script watcher** (small to medium). Extends wish 2. A cheap script checks for a change and starts a routine only then. Why: a scheduled check spends a model turn when the world did not change; an event spends one only when the script says something changed. Measure no-op routine runs: while the script reports no change, routine runs stay at zero. The harness live 5+5 is left out, because this does not change the harness or the model path. Tests: a script that reports no change starts no routine; a script that reports a change starts that routine once; a later tick with no new change does not start it again.
