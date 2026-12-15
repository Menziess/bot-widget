# Open backlog, 2026-12-07

Audited against the code on 2026-12-08; statuses below are updated where the code shows otherwise.

This is the single list of open bot-widget items as of 2026-12-07, collected from General's history (memory, earlier conversations with Stefan, and the roadmap already on `main`). Items already written up in another roadmap file are linked, not rewritten. Only items with a source are listed.

## In progress

### Autonomous task list (bui25)

The local lean agent should work through a task list on its own, one task at a time, until each item is checked done. Stefan can see the list with `/tasks`. General can add tasks through a CLI on the PC. The widget sends General one wake when a task is done, failed, stalled, or waiting on Stefan's approval. Approvals still go through the existing cloud. Allow-all is not part of this block.

Source: Stefan, 2026-12-07 (t1354u). `/tasks` was earlier queued on its own as bui23 under t1336u, and was folded into this block.

Status: built on `main` (checked 2026-12-08). The design is section 6 of [07-autonomy.md](07-autonomy.md); `harness/agent/tasks.py` (TaskRunner, TaskStore, notify_command) is wired into the agent (`_adopt_tasks`, `kick_tasks`), `/tasks` lives in `botwidget/tasks_cmd.py`, the PC CLI in `botwidget/task_cli.py`; 19 tests pass (`tests/test_tasks.py`, `test_tasks_cli.py`, `test_tasks_notify.py`). The old warning not to edit 07-autonomy.md applied while the Builder block ran; it is stale now the code is on `main`.

### Lean-loop nudge ablation

The harness loop on the PC is ablating one nudge at a time, as specified in [04-efficiency.md](04-efficiency.md). "Ablate the FAILED nudge" was dropped (logged in `4526294` on 2026-12-07 17:23 Europe/Amsterdam). "Ablate the GROUNDING nudge" was kept on a later try (`2dab660`, logged in `bba1140` at 19:24 Europe/Amsterdam; KEEP passed 33→37/25, mean steps 31.0→32.8, mean input tokens 128026→125854). The next item in that queue is "Ablate the NAMED nudge".

Source: the queued guard/nudge ablation in [04-efficiency.md](04-efficiency.md) (Stefan, 2026-12-06, via General). Cycle results came from the automatic PC-message webhook and from `origin/main` at 19:24 Europe/Amsterdam.

Status: in progress. The loop is expected to start the NAMED ablation next. Later items in that same 04-efficiency queue stay there; they are not repeated below.

## Stefan's points, 2026-12-07

In the order he gave them (t1351u and t1352u). These were queued behind bui25.

### 1. "Kun je X zien/lezen" should mean use the tool and act

When Stefan asks whether the bot can see or read something (for example an open tab), the local bot explained the idea instead of calling the tool and then acting. The instructions should treat that wording as a request to use the tool, without over-explaining.

Source: Stefan, 2026-12-07 (t1351u).

Status: open.

### 2. Words glued together with a capital mid-word

The bot produces glued words with a capital in the middle, for example `tabsOpsommen`.

Source: Stefan, 2026-12-07 (t1351u).

Status: fixed. Inside one model call a capital that lands right after a lowercase letter gets a space ("moet" + "Ik" becomes "moet Ik"); an all-capital tail stays an acronym ("mac" + "OS" stays "macOS"). A new model call still starts a new paragraph. Tested against the real bot sessions first: they no longer contain such glued words.

### 3. A thinking cloud that shows only `...` does not open on click

Clicking a thinking cloud that shows only dots does not open the bubble or the message history.

Source: Stefan, 2026-12-07 (t1351u).

Status: open.

### 4. A global `*` approval rule is not applied to chained commands

A chained command had to be approved even though a general rule existed. `shell acli jira` ended up stored in `*` and also on the specific bot, so the general rule apparently did not catch the approval.

Source: Stefan, 2026-12-07 (t1352u).

Status: fixed. Each part of a chain is allowed when that part matches `*`, a saved prefix, or a read-only command. Always saves a new prefix once, in `shell-allow.json`. A prefix `*` already covers is not copied onto the bot. A file that already has the same prefix in both places still allows the chain.

### 5. Approvals often have no Always-approve option, and allow-all was never built

Stefan often has to press approve with no "Always allow" (or "Always approve") option on that prompt. The approval cloud already offers Always allow on some prompts (see [07-autonomy.md](07-autonomy.md) and `AGENTS.md`: Always allow comes from `_always` in `harness/agent/agent.py`, and is omitted when a saved rule would cover more than was approved). The general allow-all switch (bui24) was never built. The agreed shape, queued under t1336u, is a switch that defaults to off, that only Stefan can turn on.

Source: Stefan, 2026-12-07 (t1352u), and the bui24 queue from 2026-12-06 (t1336u).

Status: the missing Always allow choices are in. An action or a routine confirm offers Always allow for that exact text. Feedback, vault and money stay one yes or no: a saved yes would send that text, read the secret, or pay again. A window change offers Always allow for that app and that state. Pointer, keyboard and drag still ask every time. A background job does not treat a saved command as covering a webhook, a key file, or a different hook command. The general allow-all switch (bui24) was never built and stays queued behind bui25. It would sit in the gate that decides whether to ask at all (the lean agent's permission mode, before `_always`, and `AcpLink._ask` before the wait). OpenBot's local-scripts API only accepts or declines, so it cannot save an Always there.

### 6. `exceed_context_size_error`

Stefan got an `exceed_context_size_error`. He has not yet said which question or task produced it. This may be related to the older wish that the harness should let him talk endlessly, save topics for later, and compact in the background after an answer when the window is above about 80%, so the next question does not wait mid-turn (Stefan, 2026-11-21 and 2026-11-22). That older wish is not written up elsewhere and is still open; see "Endless talk and background compaction" below.

Source: Stefan, 2026-12-07 (t1352u).

Status: open. The exact trigger is unknown.

### 7. Browser click, forms and scroll

The lean agent can only list and read already-open Chrome tabs (`browser_tabs`, `browser_read`). Clicking, filling forms and scrolling are not offered as tools.

Source: Stefan, 2026-12-07 (t1351u). He asked whether the bot can already drive the browser; this was the lowest-priority point of the seven.

Status: open, with groundwork. `harness/browser_local.py` already has a CDP layer with `click_text`, `goto_url`, `screenshot` and `page_fetch`; what is missing is exposing them as agent tools — `harness/agent/tools.py` offers only `browser_tabs` and `browser_read`. Already specified, in his earlier order, under "Feature requests, 2026-11-17" in [05-roadmap.md](05-roadmap.md) and in [browser-choice.md](browser-choice.md). Note: the self-launch part of the browser tools landed with `c0f8090` (2026-12-09).

## Stefan's points, 2026-12-10

### 8. Top-middle half-circle: bots do not hide anymore on Linux (fixed, verified); click-through not yet fixed

Source: Stefan, 2026-12-10. Two symptoms on his Linux (XWayland) desktop; macOS works fine there, including the bots hiding themselves.

**Bots do not hide (fixed in this change).** On XWayland `QCursor.pos()` goes stale once the pointer leaves the widget: it keeps reading the last position over the arc band. The close path (`faces.py` `_semicircle_hide`) trusts that stale position and `catcher.underMouse()`, so the arc stays open forever and the hidden bots stay visible. On macOS `QCursor.pos()` is accurate and the arc is opened by polling the top edge, so the bug cannot appear there. Fix: the close path now asks the X server first (`_pointer_off_widget` via `XQueryPointer`, `botwidget/system/linux.py`): if the pointer names no window of the widget — no X window at all, or another app's — the arc closes even when the stale cursor still reads the band. A window of ours (a face, a guest, a bubble, the catcher, including a gap between bots) keeps the arc, matching the macOS behaviour. A 400 ms tick (`_arc_pointer_tick`) is the backstop for the case where the leave event never arrives because the pointer landed straight on a native window. Tests: five new cases in `tests/test_arc_close.py` (stale cursor closes, no-window closes, guest keeps, tick starts the close, tick leaves our windows alone); the full offscreen suite passes.

Status: fixed and verified by eye on Stefan's Linux desktop (2026-12-10); committed on `main` (`110402b`) and the widget restarted. Click-through below is still open.

**Click-through (still open, trade-off unapproved).** With Chrome open, the tab's × behind the top-middle semicircle spot cannot be clicked, even when clicking past the bots. The 200×70 top-middle strip is the hover hot zone: while idle the catcher window sits over the whole strip with the mask cleared (`faces.py` `_fit_catcher_mask`), so every click there lands on the widget and the tab behind never sees it — by design. While the arc is open the mask keeps the gaps clickable (`arc_catcher_region`). Click-through and hover-hold conflict on this platform; today the code chooses the hold. Proposal (unapproved): shrink the idle hot zone to a thin top strip (~12 px) so the Chrome tab strip stays clickable, hover from the very top still opens the arc, and the strip grows back to the full 70 px band while the arc is open. Trade-off: opening the arc then needs the pointer at the topmost pixels rather than anywhere in the 70 px band.

Status: open — diagnosis recorded, fix not started (needs owner sign-off on the trade-off).

## Other open items

### Already on the roadmap

These stay in their own files. Status reflects what General's history and `main` show as of 2026-12-07.

- Remaining 07-autonomy wishes after confirm (`3fb6f41`), feedback (`076caae`) and vault (`4ad9f7a`): suggest a widget action (wish 3); long-running goals without slash commands, stall detection and a report (wish 4, overlaps bui25); self-wake routines and a watchdog (wish 2). The intro line in [07-autonomy.md](07-autonomy.md) still says nothing in that file is built, which is stale. Source: Stefan, 2026-11-24 (t1141u); status as of 2026-11-27 in General's notes. Status: open, except the three blocks already on `main`.
- Open items in [05-roadmap.md](05-roadmap.md), including: other browsers; open points on browser-use over MCP; a permanent Chrome Allow; a bot that repeats a stale failed tool result; Linux and Windows Chrome port lookup (tried on macOS only); bringing a window to the front; doing what a user does (controls by name, menus, Spaces and displays, an app allow/refuse list); Windows and Linux computer use (Wayland still waits on `ydotool`); the in-widget PolicyKit consent dialog (`CONSENT`); a write inside an already-allowed student tree that still raises the approval bubble; eyes for love; macOS naming a checkout run as `python3.xx`; `start_stack` still asking whether to start OrbStack; `ask_before_irreversible` not holding in the prompt; the first-run face still showing install instructions after a connection already exists; a hosted model not yet measured behind both OpenBot and the lean agent; Claude Code and Codex not tried; phase 6 self-modify (not started); and the open decisions at the end of that file. Source: the dated sections in that file, and Stefan's asks on 2026-11-17, 2026-11-21, 2026-11-26, 2026-11-30 and 2026-12-04. Status: open, as written there.
- Model providers and a subscription login (Copilot device flow) are still described as open in [05-roadmap.md](05-roadmap.md) (2026-11-23). Checked 2026-12-08: GitHub Models and Anthropic are in the connection form (`botwidget/acp_bots.py:213-214`), so that part has landed. Status: the Copilot device flow is still open as written there.
- Seed leftovers and later research in [04-efficiency.md](04-efficiency.md): the `Tools.hide` mechanism exists (`harness/agent/tools.py:381`, called every turn for `skill_deny` in `harness/agent/agent.py:455`) but the efficiency use from 04-efficiency item 11 — hiding tools the turn cannot need — is still not built; the Qwen4 OpenCode/Hermes adapter re-measure waits for a finetune release (Stefan, 2026-12-04); after the current ablation come the later gated items in that file (empty `new_string` edit, unchanged-read stub, sampler params, batched eviction, slim toolset, whitespace-tolerant edit, failure-feedback descriptions) and the server tests in a held window. Compress tool output, raw transcript next to condensation, and the coding-fix suite were tried and given up; they are not open. Source: Stefan via General, 2026-12-04 and 2026-12-06, and the loop log in that file. Status: open or waiting, as written there.

### Not yet written up elsewhere

#### Endless talk and background compaction

Stefan wants to talk with a bot endlessly. The bot should save certain topics for later discussion, and compaction must never get in the way of the conversation. On 2026-11-21 he also asked for proactive background compaction after answers when the context window is above about 80%, so the next question does not wait mid-turn. Compaction and a context meter already exist (phase 4 in [05-roadmap.md](05-roadmap.md)); this background-after-answer behaviour and "save for later" were not found as done.

Source: Stefan, 2026-11-21 and 2026-11-22.

Status: open.

#### Stop gates after a failed verify-before-done experiment

After "Verify before done" failed in research (the check ran on every finish, including already-done and chat-only turns), three follow-ups were named and none were implemented: an open-todo stop gate (at most two continues while a todo is open); a failed-command stop gate (one continue if the last shell exit is non-zero); and one retry after a failed tool, then stop.

Source: bui12-research, 2026-11-30, in General's notes.

Status: open.

#### Microsoft Store submission

Stefan chose (2026-11-03) to submit to the Microsoft Store as MSIX so the Store signs for free. The unsigned website installer stays as the direct-download channel. The package can be built, and the release workflow publishes `BotWidget-Windows.msix` on a tag, but the README still says to upload it in Partner Center as a new submission. SignPath free signing was unavailable for lack of popularity; a paid Authenticode certificate for SmartScreen is documented and was not bought from an agent.

Source: Stefan, 2026-11-03; README, Microsoft Store (MSIX) and Windows Authenticode.

Status: open, blocked on a Partner Center submission and, for SmartScreen, on a purchased certificate that only Stefan can buy.

#### SWE-bench Lite run

On 2026-12-06 Stefan approved research into a SWE-bench Lite run of bot-widget with Qwen4 on his PC (time and setup). Lite was then the only open public harness board (self-run, public repo of predictions and logs, then a PR; a tech write-up or blog post is wanted; harness and model can be listed separately).

Source: Stefan, 2026-12-06, in General's notes.

Status: unclear. The same note is truncated after "An overnight Lite pilot did no", so it is not confirmed whether the pilot finished or what it found.

#### Empty-bubble fix (t1214u)

A specific empty-bubble bug from t1214u was queued for a regression test. bui12 did not land it (`a4953d55`). bui16-empty-bubble was killed after about a minute on 2026-12-01 11:14 Europe/Amsterdam, with no local commits, and was to be retried when the lean loop was free. Later commits fixed other empty-bubble cases (`31b4313` slash-list / click on the face, `469db5b` `/feedback`, `0f9d5e1` `/refresh`).

Source: t1214u; General's notes of 2026-11-30 and 2026-12-01.

Status: unclear. The named t1214u block was not confirmed to have landed; some later empty-bubble cases did.

#### Bubble height, stacking and menus (older product wish)

Stefan (2026-10-23) wants bubbles to be more user-friendly, including menus in the bubbles. Bubbles must always have the same height as the corresponding bots; they must hang above other bots but not above windows where the corresponding bot itself does not hang above. Menus in the bubble, a window-layer setting, and taskbar hiding have landed in later work (`f7483fc`, `33b8bf0`, `5394e7e`, `a29f040`). What remains of the height and stacking rule was not re-checked in a live session for this list.

Source: Stefan, 2026-10-23, in General's notes.

Status: unclear for the height and stacking rule.

#### Detect token exhaustion (truncated note)

Stefan's interaction preferences of 2026-11-30 include: smooth drag into and out of the top-centre half circle, snap-back when a bot already in the half circle is dragged and released, right-click settings on every face including when busy, settings-page bubbles that grow with content up to the max size before scrolling, and going back from settings with the back arrow to only the slash-command list. The same note then says "detect token exh" and is truncated. Several of the UI points have tests or code on `main` (`tests/test_right_click_settings.py`, `tests/test_leave_open.py`, `tests/test_settings_in_chat_window.py`, half-circle catch size 200×70 in `botwidget/qt_ui/faces.py`). The token-exhaustion wording may overlap item 6 above, but the cut-off text is not enough to treat it as a separate, confirmed open bug.

Source: Stefan, 2026-11-30, in General's notes.

Status: unclear.

## Stefan's points, 2026-12-15: Skydive features

Source: Stefan, 2026-12-15 (t1588u): research OpenAI Skydive and give bot-widget the same features: speech, computer use, instant arbitrary widgets shown on the desktop, and very fast responses, possibly together with a decision/Jev model.

What Skydive is (launched 2026-12-14 in the ChatGPT desktop app for macOS, from the team of Sky, which OpenAI bought in October 2025): you speak or type, and it sees the screen and clicks, types and scrolls in your apps in real time. Sources: https://openai.com/index/meet-skydive/ , https://learn.chatgpt.com/docs/features/skydive , https://help.openai.com/en/articles/20001745-using-skydive-on-your-mac , https://venturebeat.com/orchestration/openai-unveils-skydive-a-persistent-audio-visual-agent-that-controls-your-entire-computer-by-voice-in-near-realtime . OpenAI says the speed comes from one model, GPT-6.1 Terra, that gets a live video feed of the whole desktop instead of screenshot round trips, and your voice as streamed audio tokens; it publishes no separate small router or decision model. A small decision model in front is Stefan's own idea (he asked on 2026-12-03 to look at a Qwen decision/classifier model in the Jev category, which must not replace the main chat model).

Local first: every item runs on the local model on the PC where it can (the local server at http://127.0.0.1:8080/v1). Quality stays ahead of speed, except where an item says speed is the goal. Measure before and after.

### 9. Speech: talk to the bot and hear it answer

Skydive: voice or typing, switchable in one session (Cmd+D); in voice mode the microphone audio goes straight into the model as audio tokens, and it can start on the first step while you are still talking (sources above).

bot-widget today: no speech input or output. The "speech bubble" in the code is only the chat bubble. The PC has `pw-record` and `arecord`; no speech model (whisper, vosk, piper) is installed. The widget depends on PySide6-Essentials only, which has no QtMultimedia.

Smallest first step: measure whether the local server accepts audio input (`/props` modalities, with the API key), without changing the server. If it does not, try a small local speech-to-text model that turns a push-to-talk recording into text for the existing input field, and record its size, VRAM and word error on a few Dutch and English sentences. Tests: a recorded wav becomes the text sent to the bot; a failed transcription shows an error and sends nothing; typed input is unchanged. Spoken answers (text to speech) come after that.

Status: open.

### 10. Computer use at Skydive speed (extends "Desktop computer use" in 05-roadmap.md)

Skydive: sees the screen as live video, clicks, types and scrolls across apps, starts before you finish speaking, and can be steered mid-task; moving your mouse or typing takes over; Stop, or Esc twice, ends it (sources above).

bot-widget today: the pointer and keyboard tools exist (`computer_click`, `computer_scroll`, `computer_type`, `computer_key`, `computer_drag`, `computer_window`, each behind Accept), plus a read-only `accessibility` tool. On Stefan's PC the session is Wayland and `xdotool`, `ydotool`, `wtype` and `wmctrl` are all missing, so a global click says so and does nothing. `/dev/uinput` is `root:root` 0660, so writing to it would need a permission change by Stefan. AT-SPI lists app names only; there is no control tree, no screen capture for the model, and no "see what changed". The open Linux and Windows items and "Do what a user does" stay in [05-roadmap.md](05-roadmap.md); this item does not repeat them.

Smallest first step: a read-only measurement on Linux: time from a request to the first computer action and per action, with the accessibility tree as the view and a screenshot only as fallback (the 2026-11-21 design). Record what blocks input on Wayland and list the options for Stefan (for example installing `ydotool` or a uinput rule, both need his ok) instead of installing anything. Tests: the timing is logged per action; a blocked backend reports the reason; approvals still ask for every pointer or keyboard action.

Status: open.

### 11. Instant widgets on the desktop: the bot draws or shows UI on screen

Skydive: answers with on-screen text, drawings, pointers and annotations on an overlay above your apps, for example circling where to click; you can ask it to change text or background colour, and clear a drawing by asking or with its X (sources above). The sources show text, drawings and annotations; they do not show arbitrary interactive widgets.

bot-widget today: the bots, the speech bubble and the thinking cloud are always-on-top overlay windows (`botwidget/qt_ui/bubble_window.py`, `face.py`), and the bubble renders markdown blocks (`botwidget/markdown.py`). There is no tool for the bot to put its own text, shape or panel anywhere on the screen.

Smallest first step: one new tool that shows a short text note or a circle at a screen position in a click-through overlay window, and a way to clear it (command or X). Tests (offscreen): the tool shows the note at the given position; clear removes it; clicks pass through; a bad position or empty text is refused. Interactive panels (buttons, fields) come after that.

Status: open.

### 12. Very fast responses, possibly with a small decision model

Skydive: action response 17x faster on Default and 26x on Fastest than the same model in existing ChatGPT computer use; about 2 minutes per OSWorld 2.1 task versus 11 minutes, at similar accuracy. OpenAI credits a rebuilt inference stack, the live video feed and streamed audio; safety checks run in two stages, a quick check first (sources above).

bot-widget today: streamed answers, and the usage log records milliseconds to the first token. The lean-loop backlog has "Decision-graph controller skips model calls on known tool results" (pending), which saves model calls inside a turn; that is related but different. No decision/Jev model is wired in.

Smallest first step: measure the baseline on the local model: time to first visible text and to the first action for a fixed set of short requests (chat, a lookup, a computer action). Then, only as a proposal to measure: a small local classifier (Jev category, or a small Qwen classifier) decides "answer directly / needs tools / needs computer use" and can give a short first reply, while the main model keeps doing the work. The GPU is nearly full (RTX 5070 Ti: 15246 of 16303 MiB used, about 14920 MiB by the Strata model server), so measure whether a second model fits, or runs on CPU, before proposing it. Tests: the baseline numbers are logged; a routed request reaches the same result as without routing; a wrong route falls back to the main model.

Status: open.
