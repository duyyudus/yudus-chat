# Log

Notable changes, newest first: what was delivered, surprises, and what wasn't tested. Every change is in `git log`; this is for what the commits don't show well. Old entries are history and aren't rewritten: for how the app works now, see [BRIEF.md](BRIEF.md).

The reports of the 32 reliability reviews aren't kept as files. Each is in git: `git show f64d91f:docs/AGENT_RELIABILITY_REVIEW_32.md` (the first has no number; the second is `git show ec60789:docs/AGENT_RELIABILITY_FOLLOWUP.md`).

M0 to M6 were the milestones of the original implementation plan, and `§` numbers below point into it: `git show 0038b78:docs/IMPLEMENTATION_PLAN.md`.

## 2027-01-01: Navigation rail

Ticks at the left of the chat, one for each of the user's messages, to see and go to any of them, and to bookmark some. Until now a long chat could only be scrolled.

During a reply it goes there at once instead of gliding: as the reply grows, the chat would be pulled back to the bottom.

Not tried: touch screens, and the real desktop window.

## 2027-01-01: Permission of a tool in the composer

In the `+` menu's Tools, a tool that asks first has a choice: Manual (asks each time, as before), Auto (the model decides which calls to ask about) or Allowed (runs without asking in this chat). It can be set before the first message, for one tool or at the top for all. Until now a tool could only be allowed from the card of a call that waited. A call that is already waiting isn't answered by the choice: its card is.

The tools that change files in the chat's folder, and those that act in the browser, are on Auto by default. File changes can be undone; what is done on a website can't. Chats from before get that too, except for tools they already run without asking. Files that always ask still do, and so does saving a helper's report.

In Settings, an MCP tool's "Auto" is now called "Don't ask", which is what it does.

A review found more, now fixed. A model that said `ask_user: false` for `task` could have the report saved unasked, as `write_file` is on Auto; and the same worked for a tool set to Auto during the reply. A permission changed while a new chat was being made could come after its first message. And a change that failed did so without a word. A second review found a change that was tried again over a later choice, and one that was lost when the new chat was left before it was made.

An older backup that is imported keeps its chats' permissions as they were: they don't get the new default.

Not tried: how well real models decide.

## 2026-12-30: Side chats open at the top left

Settings › Appearance & data has "Side chat position": Top left, now the default, or Top right (as so far). One that was moved stays where it was put. At the top left a popup can cover the start of the replies and the buttons under them; at the top right it covers less of them.

## 2026-12-30: Widgets in replies

A new tool, `widget`: the model shows a small interactive page in the reply itself, like a calculator with sliders. Until now that took an HTML file in the folder and the preview pane. It is on by default, and can be turned off per chat or in Settings.

- **No network:** a sandboxed frame with a policy inside its page isn't enough, as the page can still send its own frame to another address. It takes a second frame around it. The browser test tries 15 ways out; with a loose policy 12 of them reached the test's server, so it does notice.
- **Left out for now:** showing a widget while it is written, widgets that send something to the chat, chart libraries, and changing a widget without writing all of it again.

Tried with Qwen4-35B-A3B (llama.cpp): it made a widget for each of four questions where one helps, without being told to, and none for four others; the widgets worked. It wrote one again after finding a mistake in it, and both showed: now the second takes the first one's place.

A review found more, now fixed. The live reply showed a call's arguments as the model wrote them, so a widget given as `code` instead of `html` was blank until the chat was loaded again; `tool_result` now has the mended ones, for all tools. The check refused a comment like `// from "https://…"`, and let through what the page's policy blocks. And enlarging a widget could mix up its height.

Not tried: the real desktop window, and browsers other than Edge.

## 2026-12-30: Color themes

Settings › Appearance has a theme picker: Ayu, now the default, and Claude (the colors so far). Who had chosen a mode keeps it, but gets Ayu too. Dark / Light / System is now called Mode and works in both. Ayu's light mode is made from Ayu Light, the official counterpart of Ayu Dark. Its accents are too pale for text on white, so links there are darker. Code in replies follows the theme.

## 2026-12-29: One + menu in the composer

Attach files, Tools and Think moved from buttons under the message box into one `+` menu. The Web search button is gone: `web_search` and `fetch_page` are switched in Tools, each by itself. The box no longer shows how many tools are on or whether Think is set; the menu does.

## 2026-12-29: Inspect prompt

The chat's menu has "Inspect prompt": the latest request to the model, whole, as it was sent. Chats from before this have none until their next message. Each request is now also written to the chat's folder (`last-prompt.json`), one file per chat.

## 2026-12-29: Less personal data in requests

With a cloud provider, requests had things in them that the model has no use for: full paths, and with them the user's name on Windows, in every saved chat; and what a camera writes into a photo (place, time, device), in photos up to 2048 px and in all that `read_file` opened.

- **Paths:** the model isn't told the folder's full path. It gets relative ones, `../uploads/…` for attached files, which are real paths for the file tools, Python and commands. Nothing is translated back and forth: a masked path in a file's text would break edits.
- **Photos:** only the copy that is sent loses its metadata. The picture isn't encoded again.

A full path still goes along: with a file attached (also a picture, which Python may be asked to work on) in a chat with a picked folder, with a loaded skill, in what programs print, in browser pages from outside the folder, and in older messages of a chat. Attached files' names are sent as they are.

A review found more, now fixed: a crafted JPEG with a long run of FF bytes could stop the app for minutes; previews in a JPEG's JFIF part, and what is added to a GIF's loop or a damaged file, were kept; pictures written straight into an imported message weren't cleaned; and full paths came back in the browser's errors, for attached pages, and in the system's own errors (a file that another program has locked).

Not tried: a real model with the new prompts.

## 2026-12-29: Any file in the preview

The preview pane was limited to the chat's folder. Now it shows any file on the computer, by its full path in the file picker or in a reply, or with Browse in the desktop window. Only the app's own data folder stays closed. HTML from outside the folder shows as text. UTF-16 and old Windows text files, which were refused or garbled, are readable.

With an access token, whoever has it can now read any file this way. They already could, by choosing another folder for a chat.

Not tried: the Browse button in the real desktop window.

## 2026-12-28: Choosing an endpoint's models

For servers that list hundreds of models, like OpenRouter, an endpoint has a "Models" field in Settings: type names, or pick them from the server's list, also before the endpoint is added. Only those are then offered in chats. None means all, as before.

It was a single model at first, for a few hours and never committed. The database has a migration for each step, since the first had already run on a real one.

Not tried with OpenRouter itself, only with a fake server.

## 2026-12-27: Quote selected text

Text selected in the chat has a second button, "Quote", next to "Ask side question". It puts the passage into the message box, to ask about it in the chat itself.

Tried with Muse-Glimmer in one short chat: it took "this" and "these" from the quotes, and knew where in its earlier reply a quoted line was. Not tried: quotes of code or tables, and long chats that have been summed up.

## 2026-12-27: Helpers' reports saved as files, and no more files without a name

Found with a deep-research skill, which tells its helpers to write their notes to files:

- **Reports weren't saved.** Helpers can only read, so the model wrote each report out again with `write_file`, and asked then. `task` now has `save_to`: the app saves the report, and asks, if at all, before the helper starts.
- **A file card without a name** after `list_files` and `search_files`, whose Open and Download failed: these keep the number of files as `meta.files`, which the card took for a list of files made.

Not tried: whether a real model uses `save_to` by itself when a skill tells helpers to write files.

## 2026-12-26: Automatic summing up, tried for real and fixed

Summing up older messages when leaving out tool results isn't enough (`compact.py`) was built but never tried with a real model. Tried now with Muse-Glimmer on llama.cpp at 131,072 tokens: two pasted logs of 47,000 tokens each with facts hidden in them, an email the model wrote, then a third paste that filled the context and "repeat the email, changing only line 3". The first try failed badly: the model made up another email and knew none of the facts. What was wrong:

- **Notes cut off in the middle of a sentence.** This model thinks even with thinking switched off, and that took most of the 2,500 tokens for the notes. Only empty notes were written again. Now it is also asked for low effort, which it follows, has up to 8,000 tokens, and notes that were cut off are written again with more room. "Continue in a new chat" had the same fault.
- **The last reply was only in the notes**, while the next message is often about it. It now goes along word for word, up to 12,000 characters.
- **The middle of any message over 200,000 characters was left out**, also when there was room for it.
- By reading the code: a part too big for the request was left out whole when notes went before it, and parts didn't take into account that some languages have fewer characters a token.

After that the same conversation went on correctly: the email with only line 3 changed, the contact's name, the standing instruction and all the facts asked for. The context went from about 106,000 tokens before the third paste to 30,000 with it. Writing the notes took 39 s (55 s before), and 24 s once the message being answered was left out of them.

A review of this found more, now fixed: a summary request refused as too long could be sent again unchanged, up to five times; a summary could make the request longer (it is then not used, and not written at all when the older part is under 10 % of the context); the message being answered was summed up too, though it stays as it is; the "last reply" could be an older one when the last had failed; and Ollama and gpt-oss didn't get the switch for less thinking in the form they know.

The small line "Older messages summed up for the model" was easy to miss. It is now a divider above the reply, "Compacted · ~125k → ~28.1k tokens", which opens the summary. Both sizes are estimates, saved with the summary; chats summed up before this show "Compacted" only.

One conversation, run once with the final code and twice shortly before; a run just before it, still without the third fix, went well except for the contact's name.

**Long jobs in a folder**, summed up in the middle of a reply: four chats, each reading 10 to 14 invoices one at a time with a comment on each, then writing a table of their codes and totals. Two of them did a second batch in the same chat. The app was told that the context is 18,000 or 20,000 tokens, so that it fills up in a minute or two; the server had 131,072. There were seven summaries: two within one reply (in two chats), one in each of two replies in a row (in one chat), and a single one. All 68 rows in the six tables were right, no invoice was read twice, and asked afterwards without opening a file, all four chats knew an early code, the files written and the user's rule. Nothing had to be fixed. The notes can call the step just before the kept rounds unfinished, as they don't cover those; the model wasn't misled by it.

Not tried: such a job at the full 131,072 tokens, one that edits files or runs commands, and other models.

## 2026-12-26: Helpers search the web, four at once

Helpers get `web_search` and `fetch_page`, also in temporary chats. Four work at once (a new setting, up to 8) where it was three, and they have as many rounds as a reply in a folder (100) where it was 40.

Tried with Muse-Glimmer on a llama.cpp server with four slots of 524,288 tokens each. One run each, so the times are rough:

- **A few facts about four databases:** 123 s with four helpers, which the model started by itself, and 48 s without: its own searches run in parallel too. It then looked up again what the helpers had reported. The prompt now keeps helpers for research in depth; with it the model used none for this question (44 s).
- **Where a design studio should keep its files, in depth:** four helpers, 74 to 95 steps each, all four slots busy most of the time, 430 s. They read 93,000 to 124,000 tokens each, and the chat held 40,000. How many rounds that took wasn't recorded.
- **Wrong sources in that answer:** numbered across all helpers, results went up to 1,732, and one report gave URLs only. The model then numbered its sources itself from 1, and 11 of the 52 in its list were what the app linked. Now only sources a report uses get a number in the chat. Asked again, the highest number was 188, all 73 that the answer cited exist, and the dozen looked at fit what they were cited for.
- **The same in depth without helpers:** 98 s and 54,000 tokens in the chat, against 393 s and 40,000 with. So helpers cost time here too. They read much more (63 to 80 steps each, against 41 calls in all), and it showed in one place: without them the answer gave SharePoint 1 TB per license, where Microsoft's page, which the other answer cited, has 1 TB for all and 10 GB per license. The rest of the two answers wasn't checked.

**When the model uses helpers**, with the final prompt: 12 questions, three times each, stopped at the first helper or after 6 rounds. None of the web questions said "in depth".

- Simple look-ups (4 on the web, 1 in a folder): helpers in 0 of 15.
- Broad work in separate parts (3 on the web, 1 about this app's code): in 12 of 12, three or four helpers, by round 3.
- In between (which project tool, which desk, what changed in EU rules on AI): in 1 of 9. Only the EU question went both ways.

Only Muse-Glimmer was tried, with a first message in a new chat. A helper started after round 6 would have been missed.

The model server went down once, 25 seconds into a run with four helpers. Restarted, it took the same run without trouble; why it stopped isn't known.

## 2026-12-26: "New reply" only for replies the user hasn't seen

Leaving a chat right after its reply ended could put the "New reply" dot on it, with a notification if the window wasn't in front. The chat list said only that a chat was writing, not which reply, so a list from just before the end made a reply the user had watched look like news. The list now names the reply (`generating_id`), and one that had ended on screen when the user left is no news.

## 2026-12-26: The backend and e2e tests run in four processes

The suite took 11:42, 64% of it in `tests/test_browser.py`. With `pytest-xdist` and four workers it takes about 4 minutes (command in the README).

- **Not the browser's start**, as was thought: starting and stopping it 127 times is about 60 of the browser tests' 450 seconds, so one shared browser isn't worth resetting it between tests. About 300 seconds are the app's own waits: for a page to stop changing, and for more files after a click. Many tests are about files that come late, so those waits stay as they are.
- **Not more workers:** with 8 the full suite passed once (2:56), but the browser tests alone had 4 failures, all about files. They passed with 4; each failure wasn't looked into.
- **The `e2e` tests too:** 83 tests in about 3 minutes, where one at a time took up to 30. Each has its own server, port and data folder. The first two runs had one failure each, both at Playwright's limit of 5 seconds for `expect`; with 15 seconds, two runs passed. The tests' own `until` helpers had the same limit, and now wait as long. One of the two led to a bug in the app (entry above).
- **Not in pytest's default options**, so that the two `live` tests still run one at a time: search engines are quick to answer with a bot check.

## 2026-12-25: Fork a chat from a reply

"Fork into a new chat" under a reply opens a new chat with the same history up to there. How it works: "Forking a chat" in the brief.

- **The workspace is copied as it is now**, not as it was at that reply: what programs changed in it isn't kept, so it can't be put back. In a picked folder both chats work on the same files.
- **Undo stays with the first chat:** its copies aren't duplicated, since two chats could then put the same files back over each other's work.
- **Not tested:** a very large workspace, macOS and Linux.

## 2026-12-25: Side questions reuse what the model has read

A side question made the server read the whole conversation again: it had fewer tools and a shorter system prompt than its main chat, and both come before the messages. Now its request begins exactly as the main chat's, and what it may not do is refused when called.

- **Live test** with Muse-Glimmer, in a chat of about 23,000 tokens: the first side question read 17,023 tokens before (4.8 s) and 76 after (0.3 s). The main chat's next turn still reads only what is new.
- **New with it:** a side question can read files in the main chat's folder, run git's read-only commands and use the folder's skills. In the live test the model read a file there, and when refused a write it sent the user to the main chat.
- **What a review found**, fixed: a side chat's settings could differ from the main chat's without the user having changed them; `read_file` couldn't open files attached to a side chat; and `calculate` could take an attached workbook for one of the same name in the folder.
- **Still read again:** when the user changes the popup's tools, skills or system prompt.
- **Not tested:** a server with a single slot, or other chats competing for slots.

## 2026-12-25: Boxes without lines, and schematics

- **`diagram`, boxes that nothing connects** (teams by department) all stood in one row: 200 of them made a picture 45,000 px wide. Now they stand in a grid, in the order given, also inside groups and beside boxes that are connected.
- **`draw`, schematics:** when `diagram` came, "simple schematics" had dropped out of what `draw` says it is for. It is back, for those where position or shape matters.
- **Live test** with Muse-Glimmer, with Python on as well: a floor plan and a cross-section went to `draw`, a network and a list of departments to `diagram`, a line chart to `run_python` (not run). The schematics were good but not exact: a label's line that ended just beside its part, two chairs that overlapped.

## 2026-12-25: Diagrams that lay themselves out

A new tool, `diagram`: the model says which boxes there are and what leads where, and ELK finds the places. Before, it guessed every coordinate in `draw`, which goes wrong with many boxes. `draw` stays for infographics and illustrations, and can now change passages of an earlier drawing. The model also gets a sharper picture to check, and large drawings in parts.

- **Why ELK in QuickJS:** the lines go around boxes at right angles, groups can be nested, and labels get room. It needs no Node, Java or Graphviz, and adds 2 MB. elkjs is under the EPL-2.0: its file is unchanged, with its licence beside it.
- **Live test** with Muse-Glimmer, over the API: a purchasing process of 23 steps, an org chart of 16 people, a poster, and changes to two of them. It picked the right tool each time without being told. Changing the poster's headline and background took 6 to 10 seconds, where drawing it had taken about 50, and changed nothing else. The second run used the packaged app.
- **What the test found**, fixed: a direction the model named though nobody asked made an org chart 2,100 px wide, too small to read, so now the other one is used then; and boxes outside groups were placed before all groups, so a process didn't begin at its start.
- **What a review found**, fixed: in diagrams that run down, a group was as tall as its name is long, and the name was cut off; `null` for an argument left out counted as a value (now for no tool, unless its schema takes null); the same edit of "the last drawing" gave the first one's result again; arrows written as text broke at hyphens in names; the old drawing flashed up while it was edited; the warning about CSS also came for words in a text; and very long diagrams were refused.
- **A direction the user asked for:** the review wanted the model told when its direction is changed. In the live test that wasn't enough: asked for a chart from left to right, it gave up on `diagram` and drew by hand. With `keep_direction` it got it right at once, twice out of two.
- **Pictures at their own size:** opened over the window, a picture was only ever made to fit, so a tall flowchart couldn't be read. A click on it now shows it at its own size, to scroll.
- **Not tested:** macOS and Linux, and a model that can't see images.
- **Limits:** a process that goes back and forth between groups still gets long lines around them; a color per department reads better, and the model is told so. There are no real swimlanes.

## 2026-12-25: One picture instead of every draft

The model checks what it drew and often draws it again, and each version stayed in the chat. Now a call of `draw` or `run_python` can say which pictures it makes again, and only the last version shows. A picture waits until the model has looked at it, so drafts don't flash by.

- **Why the model has to say it:** two pictures in a row may both be wanted, and names don't tell, as each Python run starts at `figure-1.png`. A model that forgets leaves both, as before.
- **Checked** in Edge with a stand-in model that drew, wrote what it would fix, failed once and drew again: the first version never showed.
- **Not tested:** a real model, so how often one remembers `replaces` isn't known.

## 2026-12-24: A live test after the reliability rounds

27 scenarios with Muse-Glimmer, against the real app over its API and two of them in Edge: approvals, undo, Stop, killing the app, browser downloads, documents, a small context, Python, skills, helpers, questions, web search and temporary chats. 25 passed at once. What the test found, all fixed:

- **Line ends:** `write_file` turned a file with Windows line ends into one with plain ones, and dropped a BOM. The diff leaves line ends out, so nobody was told.
- **Commands after the app died:** with the Store's PowerShell 7, a command ran on to its end when the app was killed, as that shell starts its programs outside the app's job object. They are now put into it while the command runs. `run_python` had no job at all and has one now.
- **Slow downloads:** after a click whose file took seconds to come, the model only heard that nothing had changed, and once looked for the file in odd places. Now it is told that it can wait with `browser_save`.
- **Limits:** a program started less than about 0.05 seconds before the app dies (0.25 after the first 5 seconds) can still outlive it.
- **Not tested:** the desktop window, macOS and Linux (where a command can still outlive an app that was killed), MCP servers, and downloads from public websites.

## 2026-12-24: Reliability, thirty-second round

A thirty-second review found four bugs and one order of events in which the download test failed. All held and are fixed.

- **Browser, asking before a save:** with "Always allow", a path in two kinds of quotes (`'"AGENTS.md"'`, `'".env"'`) was saved without the question that these names always bring. All file tools now read a path in the same way.
- **Browser, stopping when idle:** a download of more than 20 minutes could be lost right after it had finished. It now has another 20 minutes to be saved.
- **Browser, several files:** while a save waited for the folder, a second file from the same click could be pushed out by newer ones, and then the first was saved without asking which one is meant.
- **Browser, tabs:** a new tab that failed while the app took it over stayed as a dead one. Now it is closed.
- **Browser, using another tab** (found when the fixes were reviewed): a key press or click in an unrelated tab made the app forget which click a file may come from. The model then wasn't told that a late file may belong to it. Now only the click's own tab, and those opened from it, count. Files for a running call are kept whatever is pressed.
- **Browser, slow pop-ups:** a call gave up on a file after 10 seconds even if the tab that would bring it was still opening. It now gets 10 more.
- **Not tested:** a live model, public websites, macOS and Linux.

## 2026-12-24: Reliability, thirty-first round

A thirty-first review found three bugs and a stray comma. All held and are fixed.

- **Browser, programs:** `browser_save` could save a file as a program or script if its path had spaces, quotes or a dot at the end. Now the path that is really written is looked at. Two more ways, found on the way, are closed too: `evil.bat::$DATA`, and `AGENTS` for a file that ends in `.md`, which became `AGENTS.md` without asking.
- **Browser, stopping when idle:** it could be stopped in the middle of the model's call or of a download, and ten newer files pushed out the one that was being saved.
- **Browser, pop-ups:** one that closed the moment the app took it over stayed in the list as a dead tab, and could be shown later.
- **Limits:** only `browser_save` refuses programs. The tools that write, copy and run commands can still make or rename one, under their own permissions. A download that gets nothing for 20 minutes no longer keeps the browser open.
- **Not tested:** a live model, public websites, macOS and Linux.

## 2026-12-24: Reliability, thirtieth round

A thirtieth review found four bugs. All held and are fixed.

- **Browser, saving in the pane:** a picture that the user saved while Python ran in the same folder counted as made by Python, also in another chat, and could go to that chat's model. Now the save waits until the folder is free.
- **Browser, waiting for a file:** if a second file came while the call waited for the folder, it still saved the first. Now it asks which one, as after a click.
- **Browser, pop-ups:** after closing a pop-up whose opener was closed already, the browser went to another tab. Now it goes to the nearest page still open of those it came from.
- **Browser, what the model hears:** a file from a pop-up was said to be from the page that had opened it. Now the model hears the right tab, or that the tab has closed.
- **Test:** the event-order test for downloads now has other chats running things in the folders, for both the model's saves and the user's.
- **Limits:** a file that the user saves appears only when the run in that folder ends, which can take minutes. Files put into the folder with other programs during a run still count as made by it.
- **Not tested:** a live model, public websites, macOS and Linux, and more than one window of the app.

## 2026-12-24: Reliability, twenty-ninth round

A twenty-ninth review found five bugs. All held and are fixed.

- **Browser, waiting for a file:** a pop-up that was already open could supply the file for a call that waits for the page's own. Now only the page, or a tab it opens after that, counts.
- **Browser, two at once:** the model and the user could both save the same file, or one remove what the other was saving. Now the first one has it until that is done.
- **Browser, several files:** a second file from a click was missed if it came more than 0.3 seconds after the first. Now the wait is 2 seconds, and a file that comes later is reported as maybe from the same click.
- **Browser, pop-ups:** the download of a pop-up opened by another pop-up could be cancelled if the first wasn't ready yet. Now it is kept.
- **Preview:** a page didn't change when an old stylesheet beside it was deleted. Now files that come, go, are renamed or are replaced count too.
- **Found on the way:** when a pop-up closed, as it does after a download, the browser went to the chat's last tab, not to the page that had opened it. Now it goes back to that page.
- **Test:** the event-order test for downloads now also plays the browser's own reports of new tabs, waiting without a name, and the user acting in the middle of a write.
- **Limits:** saving from a button takes about 2 seconds longer. No wait can prove that a click brings no second file, so one that comes after it is only reported, not prevented.
- **Not tested:** a live model, public websites, macOS and Linux, and more than one window of the app. The nested pop-ups were only tested with made-up events, as in the review.

## 2026-12-24: Reliability, twenty-eighth round

A twenty-eighth review found four bugs. All held and are fixed.

- **Browser, saving files:** a file from another tab could be saved under the name that was approved for a button's file. Now only a file from the tab that was clicked, or a tab it opened, counts. If more than one comes, none is saved and the model is told.
- **Browser, clicks:** if other files kept taking the name, the button was clicked again, up to five times. Now it is clicked once, and the file waits to be saved.
- **Preview:** a file that changed all the time could look unchanged, and another file put in its place could go unnoticed. Now each load ends before the next begins, and the version includes which file it is.
- **New:** `browser_save` takes `offer`, the name of a file that waits. A test plays downloads, pop-ups, clicks, the user's saves and taken names in random orders: 300 with the other tests, 3,000 more once. It fails if the tab isn't looked at, if older pop-ups count, or if the call starts over.
- **Limits:** two downloads from the same tab can't be told apart, so an unrelated one that the page itself starts just after the click can be taken if it comes alone. A file written over in place with its old size and time put back isn't noticed; nor is a CSS or script file beside a page that is replaced by one with the same time.
- **Not tested:** a live model, public websites, macOS and Linux, and more than one window of the app.

## 2026-12-24: Reliability, twenty-seventh round

A twenty-seventh review found three bugs. All held and are fixed.

- **Browser, saving files:** if a folder was renamed or made while the user was asked about `browser_save`, the file could go somewhere the card hadn't said. Now the approval also holds for the place. If that changes, it asks again, or saves nothing and says so. The card shows whether the place is a folder or a file.
- **Preview, text:** a deleted file's text came back if a new file had the same size and time, and couldn't be loaded. Now the text is forgotten when it leaves the screen.
- **Preview, pictures:** a picture whose request hung was never asked for again. Now pictures load the same way as text, with the same time limit and retries. A damaged one is named as such at once.
- **Limits:** a picture or text that takes over 20 seconds to load can't be shown. A web page, PDF or Office file that fails to load still needs Reload.
- **Not tested:** a live model, macOS and Linux, and more than one tab. The review tested the preview and chat list with the browser offline, which the last round hadn't.

## 2026-12-24: Reliability, twenty-sixth round

A twenty-sixth review found three bugs. All held and are fixed.

- **Preview:** it stopped checking when one request hung, showed the link of a deleted file again after an error, and never asked again for text that failed once. Now requests have a time limit, the last clear answer holds, and text and pictures are asked for again.
- **Browser pane:** if another file took the name just before a file was saved, the pane lost its connection without a word. Now the file gets the next free name. The same goes for the model's `browser_save`, unless it gave the name.
- **Model:** it didn't hear that the user had saved a file it already knew of. Now it does, with the name and folder. It also hears when the user didn't want one.
- **Found on the way:** without an internet connection the app stopped asking its own backend in places like the preview and the chat list. Now it doesn't matter.
- **Limits:** a web page, PDF or Office file in the preview that fails to load needs Reload, as the frame doesn't say that it failed.
- **Not tested:** the change for no internet connection, a live model, macOS and Linux, and more than one tab.

## 2026-12-24: Reliability, twenty-fifth round

A twenty-fifth review found three bugs. All held and are fixed.

- **Browser pane:** Save could put a file in the old folder while the header showed the new one. Now it waits until the new one is saved, and the note afterwards says which folder has the file. The model is told that too.
- **Preview:** a file deleted by Undo stayed in the open preview. Now it goes, and is shown again if it comes back. If the app can't be reached, the preview stays, marked as maybe out of date.
- **Files:** pressing Stop could bring back more files than a message can have, and sending them failed for good. Now the message box says how many to remove, and Send waits.
- **Test of orders:** it now also picks 10 files at once, so that too many can come together.
- **Not tested:** a real download from a website saved by hand (the offered file was put there by the test), a live model, macOS and Linux, and more than one tab.

## 2026-12-24: Reliability, twenty-fourth round

A twenty-fourth review found four bugs. All held and are fixed.

- **Temporary chat:** a late check of a folder could turn it off, so the next message was saved. Now the check only shows whether the folder can be used.
- **Folder:** a message sent while a new folder was being checked worked in the old one, and of two folders the older could win. Now a folder counts at once, and messages wait until it is saved, as for other settings.
- **Run and Preview:** if the chat got another folder meanwhile, Run wrote in the old one and Preview showed the file of the same name in the new one. Now each reply keeps its folder, the question names it, and Preview is off while the chat works elsewhere. The same goes for file names in the text, files made, and an open preview.
- **Files:** those picked separately were sent in the order they were read. Now it is the order they were picked.
- **Found on the way:** opening the browser pane while a reply was written gave the reply's browser the chat's new folder. Now the reply keeps its own. A file saved from the pane goes to the folder the chat has at that moment.
- **Test of orders:** it has folders now, good and bad, their checks, and the folder each reply worked in, and it compares the order of files.
- **Limits:** replies from before this don't say where they worked, so their files open in the chat's folder now. A file of an earlier folder can't be previewed until the chat works there again.
- **Not tested:** the desktop window's folder dialog, folders on a network, the change to the browser pane, a live model, macOS and Linux, and more than one tab.

## 2026-12-24: Reliability, twenty-third round

A twenty-third review found four bugs. All held and are fixed.

- **Web search:** a message could be sent before a change of the chat's settings was saved, so a reply could search the web although the switch was off. Now every message, edit and regenerated reply waits for the settings. If they can't be saved, it isn't sent.
- **System prompt:** a change that got there late could undo a newer one, and one that was saved could replace text that was being typed. Now changes go one after the other and are numbered, and text being typed stays. The same goes for sampling, skills, tools and the folder.
- **Files:** one that was stuck being read held up the others after it was taken out. Reading is now cancelled then, and after 2 minutes.
- **Memory:** a file whose upload was stopped was kept until the chat was left.
- **Found on the way:** settings changed while a chat was made were lost if the chat was left before it was there. On the new-chat screen the settings panel covered the Retry button, so the line is in the panel too.
- **Test of orders:** it now notes the settings each reply was really written with, and compares them with what the user had chosen. It has a tool switch, overlapping changes, late ones and going back to what is saved.
- **Limits:** a change made while a message is already on its way may or may not count for that reply. The app's own settings (Settings) are saved as before: a message doesn't wait for them.
- **Not tested:** with a live model, macOS and Linux, and more than one tab. Regenerating is tested directly, not in the test of orders.

## 2026-12-24: Reliability, twenty-second round

A twenty-second review found three bugs. All held and are fixed.

- **Files being read:** after Stop, the message could be sent without a file that was still being read, which then got into the next message. Now Send waits for it, and it can be taken out while it is read.
- **Settings:** those changed while a chat was made were gone without a word if saving them failed. Now they stay in sight, with Retry and Discard.
- **Memory:** the data and previews of sent files were kept until the chat was left, the previews until the page was closed. Now they go once the message is stored.
- **Test of orders:** picking files, reading them, reading that fails, and changed settings are now steps of their own. It found a mistake in the fix for the settings, once in 4,500 orders: a Retry that got there late could undo a newer change.
- **Found on the way:** a click on the words "System prompt" in a chat's settings pressed "Use default", which cleared the prompt. Now it goes to the text field.
- **Limits:** settings that couldn't be saved are gone after a reload of the page.
- **Not tested:** with a live model, macOS and Linux, and more than one tab.

## 2026-12-23: Reliability, twenty-first round

A twenty-first review found four bugs that the test of orders couldn't see. All held and are fixed.

- **Temporary or saved:** after Stop while a chat was made, switching to a temporary chat could still save the next message, or the other way round. The first came with the round before.
- **Lost text:** the message box was emptied when the chat came late. It was also emptied by the switch to a temporary chat. Its text and files now stay.
- **Edits:** one that wasn't sent, in a chat that was left, was gone. Now it is on screen again, in its place. It can also be sent again as it is.
- **Files:** editing a message whose upload failed was refused. Now the missing files are uploaded, and it also works if the chat couldn't be made.
- **Found on the way:** settings changed while a chat was made were lost; taking an unsent message off the screen could show a chat as empty.
- **Test of orders:** now with files, edits, typing, the switch, refusals, and where each message belongs. With each of the four bugs put back it fails.
- **Limits:** the chat that isn't wanted any more after such a switch stays in the list, empty, if it was to be saved.
- **Not tested:** with a live model, macOS and Linux. The test of orders has no new versions of replies, no switching between branches, and one tab.

## 2026-12-23: Sending and keeping chats, tested in any order

The test of orders that the twentieth review advised, now also for its other two rows: `delivery.test.ts`. The rules are in BRIEF.md, Approval. It and the tests written with it found six bugs, all fixed:

- A message on screen as not sent was gone once the user went to another chat. Now its text is in the message box when they are back.
- While a new chat was being made, Stop did nothing, and if that request hung, the text never came back. Now Stop gives it back at once. The chat is still made, and the next message goes to it.
- A new chat opened from the list before its first message got there, and written in, had two first messages (branches).
- A try to keep a temporary chat that was given up on could get there after a later one had failed: the chat was saved, though the user was told that it wasn't.
- If a message got to a chat while that was being opened, one sent right after could go past it, down another branch. This was rare: once in about 4,500 orders.
- A chat that was left while it was kept, and opened again once saved, was said to be in doubt again.
- **API:** `new_id` in `POST /chats`; `attempt` in `POST /chats/{id}/keep`.
- **Limits:** if making a chat gets no answer, or the user stops the first message and goes elsewhere at once, an empty chat can stay in the list. If Stop is pressed on such a request and it hangs, the next message waits up to 15 seconds for it.
- **Not tested:** with a live model, macOS and Linux. The test sends no files, edits or new versions of replies.

## 2026-12-23: Reliability, twentieth round

A twentieth review found three more gaps, all in permissions, and advised to test orders of events rather than single cases. All held and are fixed.

- **Fixed:** an answer to an old question could hide a later permission. Run and Skip could leave the card stuck. A late answer to taking a permission back could hide a newer one for a moment.
- **Changed at the root:** the tab used to work out what is allowed from the order in which answers and events came, with a rule added in each round. Now the backend says when each answer was so and which questions were open, and the tab goes by that only (BRIEF.md, Approval). That replaced the rules of rounds 15 to 19 in `store.ts`.
- **Test of orders:** `permissions.test.ts` plays random but repeatable orders against the real store and checks the rules after each step.
- **Found on the way, by that test:** "Ask before running" and other chat settings had no time limit, so a request that hung looked as if nothing had been clicked; now 15 seconds.
- **Changed for users:** after Run, Skip or an answer to a question the card says "Sending your answer…" instead of showing the call as running or skipped at once. If that gets no answer, the buttons come back after a look at what the backend has.
- **API:** `as_of` and `asking` in `GET` and `PATCH /chats/{id}` and `POST /chats/{id}/keep`; `POST …/tool-approval` with `always` answers with `chat`, the settings as they are then.
- **Limits:** a revocation that was given up on and gets there later leaves the tool listed, though it asks again, until the chat is loaded anew.
- **Not tested:** this round with a live model, macOS and Linux.

## 2026-12-23: Reliability, nineteenth round

A nineteenth review found four more gaps. All held and are fixed.

- **Fixed:** "Keep this chat" could say "Not saved" after it was saved, or return an empty chat to one that read it just then. A late "Always allow" could undo a later "ask again". Leaving a chat before an answer failed could hide a permission that did count.
- **Found on the way:** saving a chat's settings could also fail after they were saved, in reading them back; now that takes the change back. A file added, or settings changed, just when a temporary chat was being kept could be lost or answered with 404. A chat deleted between reading its settings and its messages came back empty. An "Always allow" that never got an answer was waited for without end; now for 15 seconds.
- **API:** status 507 means that nothing was saved, for `POST /chats/{id}/keep` and for "Always allow" (both were 500). `tool_status` has `always_id` once a tool was set to ask again while a call of it waits; `POST …/tool-approval` with `always` has to name it then, or gets 409.
- **Limits:** an older client that doesn't know `always_id` can't use "Always allow" for a call that waited when its tool was set to ask again; Run works.
- **Not tested:** this round with a live model, a real disk failure (simulated), macOS and Linux.

## 2026-12-23: Reliability, eighteenth round

An eighteenth review found four more gaps. All held and are fixed.

- **Fixed:** "Delete and leave" could leave a chat saved, with later messages. If the answer to "Always allow" was lost, a permission could count without being listed. A reply being prepared wasn't seen if it was sent for without an id. A message sent twice could come back as unsent although it was there.
- **Found on the way:** while a temporary chat was being kept, asking for it gave 404, and asking to keep it again gave 404 or 409, as if that had failed. A look at the settings that failed after a failed change wasn't tried again. The error of a failed "Keep this chat" was only in the button's tooltip.
- **Changed for users:** if the answer to "Keep this chat" is lost, the app says that the chat may have been saved and goes on trying. Until it knows, nothing is sent there, and leaving doesn't offer "Delete and leave" and deletes nothing. If it can't be saved, the header says "Not saved". A tool whose "Always allow" got no answer is listed as "maybe".
- **API:** `GET /chats/{id}` waits for a permission being saved and for a chat being kept. Messages sent without `new_id` count for `preparing` too. A repeated `new_id` gets "This was sent already" also while another reply is prepared or written.
- **Not tested:** this round with a live model, macOS and Linux.

## 2026-12-23: Reliability, seventeenth round

A seventeenth review found three more gaps. All held and are fixed.

- **Fixed:** a message could still skip a reply that was being prepared. An old look at the settings could hide a permission just given. A late refusal could give the same text back twice.
- **Found on the way:** a follow-up could also skip a reply being prepared after a reload, or from a second window. A chat loaded with settings from before a change could hide a tool just allowed, not only the look after a failed change. A message the backend had already, sent to it a second time, was taken for refused.
- **API:** `GET /chats/{id}` has `preparing`: a reply is about to be written, so `messages` may lack it. Sending the same `new_id` again while its reply is prepared or written gets 409 "This was sent already", as it did afterwards, not the 409 for another reply.
- **Not tested:** this round with a live model, macOS and Linux.

## 2026-12-23: Reliability, sixteenth round

A sixteenth review found four more gaps. All held and are fixed. Only the frontend changed.

- **Fixed:** after a chat was opened again, a message could skip the one before it. A permission that couldn't be taken back disappeared from the list, and taking one back in one chat could hide it in another. Two messages given back at once could overwrite each other, files included.
- **Found on the way:** the wrong branch was also possible while a message was still uploading or being sent from before the chat was left, and with an edited message or a new version of a reply. If loading what had come to a chat failed, it was never tried again. An old answer could also hide a tool that "Always allow" had just been given.
- **Changed for users:** a message written while the one before it is unresolved stays in the message box, which says "Not sent yet: still checking on your last message here". A tool stays listed under "Runs without asking in this chat" until taking it back is confirmed.
- **Limits:** another window doesn't know of this one's unresolved messages, and can still write on another branch.
- **Not tested:** this round with a live model, macOS and Linux.

## 2026-12-23: Reliability, fifteenth round

A fifteenth review found three more gaps. All held and are fixed.

- **Fixed:** taking back two permissions could restore the first. After a reconnection, Stop could end a newer version of the reply. Leaving before "Check again" lost a stopped message.
- **Found on the way:** a message that nobody knew the fate of was lost on leaving its chat also if Stop wasn't pressed. When two permissions were taken back quickly, an answer that came late could show one of them again.
- **Changed for users:** such a message, with its files, comes back to the message box when its chat is opened again, once it is certain that it wasn't sent.
- **API:** `PATCH /chats/{id}` takes `ask_tools`, the tools to take off `allow_tools`. `GET /chats/{id}` has `generating_for`, the `new_id` the reply being written was sent for.
- **Limits:** `PATCH /chats/{id}` still takes a whole `allow_tools` list for other clients, and one that is out of date can allow a tool again.
- **Not tested:** these timings in a real browser, this round with a live model, macOS and Linux.

## 2026-12-23: Reliability, fourteenth round

A fourteenth review found five more gaps. All held and are fixed.

- **Fixed:** leaving a chat right after "Keep this chat" could delete it. An "Always allow" that was refused could still count for later replies, and allowing one tool could bring back another that had been taken back. A Stop that failed while the connection came back said nothing. "Check again" could lose the text of a stopped message.
- **Found on the way:** the same revoked tool could also come back through the chat settings, which still list it when taking it back failed. "Check again" on a stopped message could have replaced text written meanwhile; now both come back.
- **Changed for users:** leaving a chat right after "Keep this chat" keeps it. If keeping fails after the chat was left, it is tried up to three more times. A Stop pressed while the connection is coming back says so if it fails.
- **API:** `DELETE /chats/{id}/temporary`, which never deletes a saved chat. The app uses it when a temporary chat is left; `DELETE /chats/{id}` is only for the user deleting one.
- **Limits:** if a permission taken back can't be saved, the running reply asks, but the next one doesn't; the app shows it as allowed.
- **Not tested:** real disk and database errors (they were simulated), these timings in a real browser, this round with a live model, macOS and Linux.

## 2026-12-23: Reliability, thirteenth round

A thirteenth review found six more gaps. All held and are fixed.

- **Fixed:** a permission taken back could still count for a reply being prepared, and one that couldn't be saved still let tools run. Keeping a temporary chat could forget which messages were withdrawn. A stopped request could run if it was sent again. A Stop without an answer hung for good, and an early one could leave the text on an error.
- **Found on the way:** a permission given while another was being saved could take that one back. Keeping a temporary chat goes on if the request is given up, so the chat is never in neither place or in both.
- **Changed for users:** if "Always allow" can't be saved, the call isn't run, and its card says why. A Stop nobody confirms says so after a while instead of spinning. Text and files of a message stopped before it was sent always go back to the message box.
- **Limits:** what tools ask in Settings holds from the next reply on. A side chat has its own copy of the permissions, made when it is opened.
- **Not tested:** real disk and database errors (they were simulated), this round with a live model or on real sites, macOS and Linux.

## 2026-12-23: Reliability, twelfth round

A twelfth review found five more gaps. All held and are fixed.

- **Fixed:** Stop could miss a reply that was just beginning, or wait for its first event. A reply could use settings that were then taken back. The next message could go to the wrong branch. That a message was withdrawn was forgotten after a while.
- **Found on the way:** endpoints, models and MCP servers could be read before they were saved, too. A temporary chat was lost if keeping it failed.
- **Changed for users:** Stop works before the reply has begun, and doesn't wait for a stream that is held up. A message stopped that early goes back to the message box.
- **Changed for the database:** a table `withdrawn`, with the ids of what must not begin any more.
- **Limits:** a temporary chat and its withdrawn ids are gone after a restart.
- **Not tested:** real disk and database errors (they were simulated), this round with a live model or on real sites, macOS and Linux.

## 2026-12-23: Reliability, eleventh round

An eleventh review found five more gaps. All held and are fixed.

- **Fixed:** a message that failed to save could be saved by something unrelated. A message that was accepted could come back as unsent, or be given up on while it was still starting. A Stop could be lost when the chat was left. An id used in another chat gave a server error.
- **Found on the way:** settings, endpoints, models and MCP servers were saved over the same database connection without waiting for others, so saving a setting could commit half a message, and a message that failed could take back a setting. The text of a message whose chat was left before any answer was lost if it never got there; it comes back now.
- **Changed for the API:** `POST /chats/{id}/withdraw` says what became of something sent; `POST …/stop` also takes the `new_id` of what was sent.
- **Limits:** text that waits to be given back is only in the window's memory, and a Stop that can't be delivered within its tries is given up.
- **Not tested:** real disk and database errors (they were simulated), this round with a live model or on real sites, macOS and Linux.

## 2026-12-23: Reliability, tenth round

A tenth review found six more gaps. All held and are fixed.

- **Fixed:** after a crash, undo could delete the only copy of a user's version, and a locked record could make it change files again. If the start of a reply was lost, the next message couldn't be sent. A reader could see half of an undo. Slow connections were tried without end. A replay hid text that was there already.
- **Found on the way:** the message after one the backend had refused was sent with a parent the backend doesn't know, too. A message that was saved but got no reply doesn't hold up the next one.
- **Changed for users:** when it can't be found out what became of a reply, its error has "Check again".
- **Changed for the API:** sending and regenerating take `new_id`, the id the new message or reply gets. One that is there already gets 409.
- **Limits:** if the app ends between making undo's copies and noting that, the copies stay in the folder.
- **Not tested:** real disk, lock and database errors (they were simulated), this round with a live model or on real sites, macOS and Linux.

## 2026-12-23: Reliability, ninth round

A ninth review found five more gaps. All held and are fixed.

- **Fixed:** undo could delete an edit made right after a copy, and putting a file back could overwrite a save made after a failed write. A database failure could make undo change files again. A stream that broke off after its first event wasn't followed up. A missing entry in an undo record wasn't noticed.
- **Found on the way:** a reply just sent for was also given up on when its connection broke, though it was still being written; it is followed again now. If the app ended in the middle of an undo, nobody was told; now the chat notes which files are back, the next time it is opened.
- **Limits:** replies from before these versions have undo records in which a missing entry isn't noticed.
- **Not tested:** real disk and database errors (they were simulated), this round with a live model or on real sites, macOS and Linux.

## 2026-12-23: Reliability, eighth round

An eighth review found six more gaps. All held and are fixed.

- **Fixed:** a failed write on Windows could lose the copy of the original. While the connection came back, Stop could end another reply, and a reply that had just ended stayed as it was. Choices of a branch could be saved in the wrong order. An incomplete undo record wasn't noticed, and a second try at an undo made the model forget the first.
- **Found on the way:** after a failed undo only the reply it was asked for was noted, not the later ones it took in. A file that couldn't be read made the undo dialog fail with a server error.
- **Changed for users:** undo is also offered for a file change whose outcome is unknown. A reply that ended just while the chat was being opened shows its end at once.
- **Changed for the API:** a chat has `generating_id`; `GET …/stream` takes `message_id`; `PATCH /chats/{id}` takes `newest_id`.
- **Limits:** if the app or the computer stops in the middle of writing over an open file on Windows, it can stay half written.
- **Not tested:** real disk errors (they were simulated), this round with a live model or on real sites, macOS and Linux.

## 2026-12-23: Reliability, seventh round

A seventh review found six more gaps, four of them in undo. All held and are fixed.

- **Fixed:** "Keep a copy" could lose the only version of an edit, and a failed undo could delete new work in a kept copy. A damaged record split an undo without a word. After a failed undo the model could be told wrong things about the files. Leaving a chat could drop a Stop, and a refresh could undo a change of branch.
- **Found on the way:** what the user wrote between two changes of one reply wasn't kept anywhere; it is now. A chat opened again right after going to another version of a message could show the old one.
- **Changed for users:** undo keeps every version from outside the chat, not only the last, and is refused if the records it needs can't be read. When it fails, the copies it had made stay. While a reply is written on another branch than the one shown, the user can go between them.
- **Limits:** a damaged undo record blocks undo for that reply and all before it in the chat, and can't be repaired in the app.
- **Not tested:** this round with a live model or on real sites, macOS and Linux.

## 2026-12-23: Reliability, sixth round

A sixth review found six more gaps, and a test that failed once for no clear reason. All held and are fixed.

- **Fixed:** undo could delete the copy it had promised to keep, and one that failed half way was reported as if nothing had changed. Browser steps went on after the page's address changed. A late Stop could end a newer reply, and one that wasn't delivered was shown as done. An old refresh could replace a newer message.
- **The test that failed once** was a bug in the app, on Windows: while one edit put a file in place, `os.path.realpath` could give another call that file's path with `\\?\` in front, which looked like a place outside the chat's folder. The edit was refused, with an error the model saw; nothing was overwritten. Found by running the test some 650 times under load with each call's result written down (3 failures).
- **Found on the way:** the browser's address of a freshly loaded page lacked what follows the `#`.
- **Changed for users:** undo changes all files or none. A Stop that didn't get through says so and can be pressed again. A message sent while the chat turns out to be busy goes back to the message box.
- **Limits:** a site that shows another record without changing its address is only noticed if the thing to click, or its item, reads differently.
- **Not tested:** this round with a live model or on real sites, macOS and Linux.

## 2026-12-23: Reliability, fifth round

A fifth review found six more gaps, two of them in undo. All held and are fixed.

- **Fixed:** undo missed what the user changed between two replies, and could put back a damaged copy. A list could get another option than the one approved. An unrelated click settled an unknown browser step. A Stop that failed could cut off another chat, and several failed messages overwrote each other.
- **Changed for users:** undo can keep files that were also changed outside the chat, as "name (before undo)", and does so unless told not to. It refuses if a copy it needs is damaged. After a browser step with an unknown outcome, cards name it until it is done again or the user ticks "I've checked".
- **Limits:** one damaged copy stops the whole undo, also for files whose copies are fine.
- **Not tested:** this round with a live model or on real sites, macOS and Linux.

## 2026-12-23: Reliability, fourth round

A fourth review found six more gaps. All held and are fixed.

- **Fixed:** a failed first copy could make undo delete the user's data. A later step could act on another item of a list. A click whose confirmation was lost could be made again. A message sent before a chat was left could take over the next chat. A copied file could have other content than was approved. A new tab was called ready while the text was still the old page's.
- **Found on the way:** opening two chats quickly could show the first one, if it loaded last. A page that couldn't be read after a click made the click look failed. Undo said nothing when it would lose what the user wrote between two changes of one reply. A damaged list of undo copies was taken for an empty one.
- **Changed for users:** the card names the item a button belongs to. Two clicks in one call on an item whose text changes with the first (a counter in a list) stop after the first. A message that fails to send after its chat was left is back in that chat's message box, until the app is reloaded.
- **Limits:** two items with the same text, or a button with no text near it, can't be told apart.
- **Not tested:** this round with a live model or on real sites, macOS and Linux.

## 2026-12-23: Reliability, third round

A third review found seven more gaps. All held and are fixed.

- **Fixed:** an approved edit could land in another part of a file, and an approved click on another tab's button. A saved edit could look failed and be made twice; identical calls in one round skipped the question about an unknown one. Stop during an upload still sent the message. Results of MCP tools that change something were reused. Skipped calls count towards the limit of calls, and the model is told so.
- **Found on the way:** numbers on a page start again not only in each tab but on every page, so an approved click could also land on another page in the same tab. In a call with several steps, the later ones weren't checked at all after the first led elsewhere.
- **Changed for users:** an approved edit asks again whenever the file was changed by anyone else meanwhile, also far from the edit (before, it held). Stop while files are uploading puts the message back in the box. An unknown call from before this version may ask once more.
- **Limits:** a page can still change in the few milliseconds between the last check and the click.
- **Not tested:** this round with a live model, a real MCP server, macOS and Linux.

## 2026-12-23: Reliability, second round

A follow-up review (`git show ec60789:docs/AGENT_RELIABILITY_FOLLOWUP.md`) found eight gaps in the work below. All held and are fixed; its last section says how.

- **Found on the way:** saving a call's images and making the Python environment could also go on after Stop. Undo reported a file saved at the last moment as a server error, so the dialog didn't look again.
- **Changed for users:** a file that another program has open for writing on Windows is no longer written over; the change is refused. When a call asks again, Run can't be clicked for the first 0.7 s, so a double click doesn't answer the new question.
- **Changed for the API:** `tool-approval` needs `message_id` and `approval_id`.
- **Not tested:** a real MCP server that breaks after doing its work (the errors it would give are), macOS and Linux, and this round with a live model.

## 2026-12-23: Reliability: stale previews, Stop, crashes, long jobs

From a review, whose findings all held and are fixed. In short: an approval or an undo only does what was shown, a reply that says it is stopped has nothing left running, only one reply is written per chat, after a crash the model knows which calls are done and which are uncertain, and a conversation that is too long is summed up. How it works now is in BRIEF.md.

- **Found on the way:** a tool call cut off by the token limit was mended and run, which could write half a file. A program that was just starting when Stop came was never killed. When one call of a round was cancelled, the others went on. A write that failed left a copy for undo, which could later overwrite the user's own work.
- **Windows can't replace a file that a program has open**, even just for reading. Such a file is written over in place, as before, so for it a crash in the middle can still damage it.
- **A stream without `[DONE]` or a finish reason now fails** the reply (its text is kept). A server that always ends that way would no longer work; none is known.
- **Tests:** `tests/test_reliability.py`, one in `test_run_command.py` and an end-to-end one with files changed while the app asks.
- **Tried with Muse Glimmer 1.5 30B:** a small file job with a stale and a fresh undo; Stop while it wrote and while Python ran; the app killed while Python ran, after which the model looked at what was there and didn't write it twice. A chat with its context set to 16,000 tokens lost two facts of six at first, because the text to sum up was itself shortened to fit. It is now read in parts, and the model knew all of them afterwards; that took 36 s.
- **Hosted MCP servers tried, without a key:** DeepWiki, Context7, Microsoft Learn, Hugging Face, Exa and AWS Knowledge. All connected in 1.5 s together and answered.
- **Not tested:** summing up a really long chat (several 100,000 tokens), a real power cut, macOS and Linux, a connection to an MCP server that breaks, killing the browser in the middle of a call.

## 2026-12-23: The browser stays in the background

The pane no longer opens when the model starts using the browser, which happens more often now that refused pages go there. Show on a browser card or the globe button opens it. What does open by itself, in the preview pane, is a web page the reply made, once the reply is done. The prompt says so, since the model told users that a page was "open beside the chat".

## 2026-12-23: Refused pages open in the browser

When a site refuses `fetch_page` (401, 403), the model is told to open the page in the browser, where it was told to use another source while the browser's own description said to try it. After a 429 it still uses another source. DataDome's check counts as one that only the user can do.

- **Tried with Muse Glimmer 1.5 30B:** it went to the browser every time, but none of the five sites that refused (Forbes, Reuters, MarketBeat, StockAnalysis, FinanceCharts) let the browser in either: they check for bots, and the browser runs headless and doesn't hide it. The model then used other sources, or asked the user to pass the check in the pane.
- **Not tested:** whether a user can pass such a check in the pane.

## 2026-12-23: The model sees the charts it makes

A model that sees images now gets the pictures `run_python` makes, as it did those of `draw` and the browser. Before, it drew blind: an earlier chat went through all its rounds redrawing one figure. The prompt also no longer says that a chart for the user has to be matplotlib, only how such a figure is shown.

- **Tried with Muse Glimmer 1.5 30B**, two charts: in both it saw an overlap in its first figure and drew it again. A legend over a note was properly fixed; in a figure of 12 panels it moved the row labels clear, but the axis labels then sat on the numbers and it let that pass. Both versions show in the chat.
- **Not tested:** a model without vision, which gets the names only, as before; whether charts are now made as pages when that suits better (neither request called for it).

## 2026-12-23: Every chat has a folder, and the browser opens local pages

A saved chat without a picked folder works in its own `workspace/`, with the file tools, the preview pane and undo. The browser opens files and local servers. The `draw` tool says what it is bad at (maps of real places), without naming what to use instead.

It started from a comparison: asked for a map of a region, OpenWork made a Leaflet page and this app drew a schematic seven times over, guessing where places go. The model's reasoning quoted our own prompt ("prefer draw"), and a chat without a folder couldn't have shown a page.

- **Tried with Muse Glimmer 1.5 30B**, the same two prompts. With only "a poor fit for a map of real places" one of two chats wrote a Leaflet page, the other plotted with matplotlib. With a line on what an HTML page can do here, five of five wrote a page. No rule says to use HTML.
- **A previewed page could start at 0×0** in a visible Edge window: the sandboxed frame gets its size a moment later, and a map that fits itself on load came out at full zoom. Such a page now loads once more when it has a size. A headless browser doesn't show this.
- **OpenStreetMap refuses tiles without a referrer.** Neither a page opened as a file nor a sandboxed one, as in the preview, ever sends one, whatever its referrer policy, so the prompt says that Esri's tiles work (CARTO's now want a key).
- **Not tested:** macOS and Linux, and the desktop window (WebView2).

## 2026-12-23: Downloading files Python makes

In a chat without a working folder, files `run_python` makes get a Download button below its card. The app's own texts say "working folder" for the user's folder, to tell it from the chat's private one; what the model is told still says "the chat's folder".

Tried with Muse-Glimmer, three jobs, all right: an attached budget given back with totals, a CSV asked for in Vietnamese, and a temporary chat, where the model gave the CSV's text in its answer.

Not tested: the desktop window's save dialog by hand (its code was run with the answer given), macOS and Linux.

## 2026-12-23: Attached documents as real files

An attached PDF, Word, Excel or PowerPoint file is kept itself, not only its text, and the model is told where it is. Scans can be attached (their pages go as pictures), and text files up to 20 MB. New tool `copy_file`; `calculate` works on attached workbooks in chats without a folder. Export and import carry the documents.

Tried with Muse-Glimmer, nine jobs, checked against known answers: revenue per region and product from 9,000 rows (with Python, with formulas only, in a temporary chat, in Vietnamese), sums over a CSV of 300,000 rows, a scanned invoice read and put into a workbook, and changes to an attached budget.

**Surprises**
- With the default tools a chat in a folder had no way to copy a file, so the model wrote the workbook again from its values, which loses formatting. Hence `copy_file`.
- The model tried to check its Python results with `calculate` on the attached workbook, twice, and was told the chat has no folder.

Not tested: documents attached before this (their text alone was kept, and still works), scans with models that take few images per message, attaching in the desktop window, macOS and Linux.

## 2026-12-22: Saving files from the browser

`browser_save` downloads into the chat's folder, and the pane has a Save button for files that a page offers.

Tried with Muse-Glimmer, four jobs, all right: a CSV whose page had moved, a paper's PDF and a score from it, a table made into a file by a page's own button, and a file from a list, asked for in Vietnamese. In the pane, the user saved the same table beside the first one.

**Surprises**
- A link to a PDF opens it instead of offering it, so links are loaded by their address, and only clicked if that gives a web page.
- Some sites call a file a web page. If they also call it an attachment, it is a file.
- Undoing two new files in a new folder left the empty folder there. It goes now.

Not tested: files behind a real sign-in, very big files, saving in the desktop window, Office opening a saved file, macOS and Linux.

## 2026-12-22: A browser the model and the user share

`browser_open`, `browser_read` and `browser_act`, and a pane that shows the same page and can be used too. The plan was Playwright with its own Chromium; an installed Chrome or Edge, spoken to directly, does it with no download. New direct dependency: `websockets`, which uvicorn already brought.

Tried with Muse-Glimmer on public sites, twelve jobs, all right: reading a shop's category, a page that needs scripts, a whole order form in one call, searching python.org, a page's questions, colors seen in a picture, two Vietnamese sites. It typed a user name and left the password to the user, and was refused a local address. In the pane: an address, a drop-down list, and a search the model finished from what was picked there.

Frames from other sites are read and used like the rest of the page: the page's script runs in each of them too, and the texts are put together. The Guardian's cookie notice is such a frame, and Muse refused the cookies by itself. The frames of checks that the user is human are left to the user.

The pane was also used in the desktop window: an address, clicking, typing with accents, paging, back and forward, a drop-down list. Closing the window closed the browser too.

**Surprises**
- The menu of a drop-down list is a window of its own, so it isn't in the pictures of the page.
- A click that opens a page's question gets no answer until the question has one, so each step also watches for questions.
- The model read the page again after getting only the changes, because it wasn't sure the numbers still held. The answer says so now.
- Closing the browser could wait for minutes on a connection that a site kept open. It takes about three seconds now.
- With a drop-down list open in the pane, Escape did nothing, and after closing the list the keys no longer reached the page. The list takes the arrow keys, Enter and Escape now.

Not tested: signing in with a real account, sites that check for robots, the mouse wheel and copying from the page in the desktop window (the test tool's wheel didn't reach the window), typing with an input method, macOS and Linux, the packaged program.

## 2026-12-22: Formatting and charts in workbooks

`format_workbook` changes how an Excel file looks and its charts. `read_file` lists a sheet's charts, and the preview pane shows cells' fonts and colors.

Tried with Muse-Glimmer: make a workbook look professional with a chart, highlight expenses over 400 including later ones, a header and a pie chart asked for in Vietnamese, and a new sales workbook with a line chart. All four were right, with one or two calls of the tool each. The results were looked at as LibreOffice shows them.

**Surprises**
- Muse gave a filter just the header row, which filters nothing. It reaches down to the data now.
- "Red" as a fill left black text on dark red. Text on a dark fill gets white now.
- Headers of `write_workbook` named no font, and LibreOffice showed them in a serif one.

Not tested: Excel itself, workbooks saved by it, macOS and Linux.

## 2026-12-22: Private files ask, changed files are read again

Changing `.env`, keys and other private files always asks. A file that the user, a command or an undo changed since the model last read it must be read again first.

Tried with Muse-Glimmer in four chats that allowed all writing, with a config file changed between two replies. Each time the change was refused, Muse read the file again and kept what was new. Two of the four rewrote the whole file, which before would have wiped the user's change. All four changes to `.env` asked.

**Surprises**
- Taking a folder's hash on Windows gives "permission denied", which hid the message that says to use `list_files`.

Not tested: macOS and Linux; a private file reached through a link, on Windows without the right to make links.

## 2026-12-22: Changing Word files in place

`edit_file` now changes text, paragraphs, list items and table rows in Word files, and keeps the formatting. It is the tool models already know, not a new one.

Tried with Muse-Glimmer, twice each: another discount in a letter, a product added to its table with new totals and a paragraph, a task added to minutes in Vietnamese, a report without its last section and with another title. All eight were right. The discount took five and six calls, without a script; before, nine and a script. One result of each was looked at as LibreOffice shows it. A test makes 150 random changes one after another and reads the file after each. Also tried on a file with tracked changes, content controls, comments, a page number, a text box and merged cells.

**Surprises**
- Asked to take out an empty table row if there was one, Muse looked in the file's XML with scripts: empty rows aren't in the text it reads.

Not tested: Word itself, files saved by it, macOS and Linux.

## 2026-12-22: Rows and columns in and out of workbooks

`edit_workbook` can now delete rows and insert and delete columns too.

LibreOffice did the same 60 random inserts and deletes on its own: all 1,411 formulas were the same afterwards, and so were the 518 results compared (deletes only). Tried with Muse-Glimmer: removing one person's expenses, removing small amounts and adding a line, a VAT column between two others, one column out and another in. Asked to delete a column that a summary is calculated from, it was refused, and asked the user what to do with the summary.

**Surprises**
- llama.cpp has the model write a tool's fields in the order of the schema. `insert_before` came after `rows`, so when Muse wrote it first it could give no rows any more: it tried the same call six times and then rewrote the sheet cell by cell, losing a header, or the server went silent. The hang in the entry below was most likely this too. With the fields in the right order, eight of eight replayed requests were right.
- A new VAT column beside Net got into the summary's sum of Net, because ranges grew sideways too. Muse saw it and repaired the formulas; ranges now grow only in the direction they run.

Not tested: Excel itself, files saved by it, tables and filters in a real workbook.

## 2026-12-22: Changing workbooks, and making Word files

`edit_workbook` changes cells, inserts rows and adds sheets, and leaves the rest of the file as it is. `write_document` makes a Word file from Markdown. New dependencies: `python-docx` (until now only for the tests) and `markdown-it-py`.

Tried with Muse-Glimmer on a workbook with formulas, number formats, two sheets and a chart: a corrected amount, a new expense (four times), two expenses with a renamed category, a new sheet with totals per person (twice). All were right, and the new expenses went above the total each time. In four of the resulting workbooks LibreOffice calculated the same 56 results. Also an offer letter, a report on the workbook and minutes in Vietnamese, looked at as LibreOffice shows them.

**Surprises**
- A formula that several cells share is stored in the first of them, so changing that one took it from the others. The formulas are written out first now.
- Narrow table columns split words in two; each column now gets room for its longest word.
- The model server went silent once at the start of a tool call, for over six minutes, and the reply just waited. The same request then worked four times.
- Asked to change a letter, Muse edited the file's XML with a script. It worked, in nine calls; a tool for it is in the backlog.

Not tested: Word and Excel themselves, files saved by them, macOS and Linux.

## 2026-12-22: A calculate tool

The model can now call the formula calculator by itself, with or without a workbook, instead of doing sums in its head.

Tried with Muse-Glimmer: the budget request three times, two sums in a chat without a folder, and questions about two workbooks. It called the tool first each time, all seven answers were right, and none began with a wrong number, as two of four budget replies had before.

**Surprises**
- `=2**3` and `=A1+` passed the check of formulas, so `write_workbook` could have made a file Excel calls damaged. Both are refused now.
- The tool is on in every chat, so a chat with all other tools off now gets a short system prompt. Turning it off in the Tools menu takes that away.

Not tested: a model that calls tools poorly.

## 2026-12-22: Formula results, and Ctrl+P inside previews

The app now calculates the common formulas itself (`calc.py`), so the model, the preview pane and programs that don't calculate see results. The two libraries for this, `formulas` and `pycel`, bring in numpy and more, hence our own. Ctrl+P opens the file picker also after a click inside a shown file.

Compared with LibreOffice 25: about 250 formulas on 30 rows of random data, twice, and a chain of 3,000 rows. All the same but five, where Excel's documented behaviour was kept: three error codes, `COUNTIF` finding the text "12" for 12, and `TRUE` joined to a text.

With Muse-Glimmer, the budget request that had ended with savings of 530 a month was made four more times, and two loan plans. Every final answer was right.

**Surprises**
- Muse still gets the sum wrong in what it says before it writes the file: two of the four replies began with 530. Both then saw 1,530 in the tool's answer and corrected themselves.
- Passing a key on takes a script in the page, so the documents' frame allows scripts now; the page's policy allows only ours.

Not tested: Excel itself, the pane in the desktop window, macOS and Linux.

## 2026-12-22: Making Excel files, and documents in the preview pane

`write_workbook` makes an Excel file from rows and formulas, without Python. The preview pane shows PDF, Word, Excel and PowerPoint files.

Tried with Muse-Glimmer: a CSV turned into a workbook with totals per category and month, household budgets, a copy of a workbook with an extra column, loan plans, and a change to an existing file, which was then undone. LibreOffice opened the first three files, and every value it calculated was right. The pane was looked at in Edge with files of all four kinds; the Word file and the slides had been saved by LibreOffice.

**Surprises**
- The model can't see what its formulas give, and Muse filled the gap from its head: it told the user savings were 530 a month where the file's formula gives 1,530. The tool's answer now says not to state results that weren't calculated. After that, one of two budget replies still said 530, before it had written the file. Calculating formulas is in the backlog.
- Number formats by column weren't enough: a budget has its percentages in a row, and Muse went to Python for that. With formats for rows and ranges, the same request took one call and 14 seconds instead of seven and 51.
- Claude's built-in browser blocks the fully sandboxed frame, so the pane is blank there. Edge shows it.
- After a click inside a shown file, Ctrl+P goes to that file's page and doesn't open the file picker (HTML pages always did this). The pane's search button works.

Not tested: Excel itself (LibreOffice stood in for it), files saved by Microsoft Office or Google Docs, the pane in the desktop window, macOS and Linux.

## 2026-12-22: PDF, Word, Excel and PowerPoint files

A comparison of tools with OpenWork (its source, 0.18.82; not run) showed the app level with it on text and code, and behind on documents: `read_file` refused them. It now reads the four kinds, `search_files` finds text in them, and the message box takes them as attachments. PDF pages can be looked at as pictures.

Tried with Muse-Glimmer on a folder with a lease, a scanned letter, a chart, a workbook and slides: five questions, all answered right, among them what the scan says, the tallest bar of a chart that is only a picture, and a total that leaves out a month. The packaged program was built and answered three of them as well.

**Surprises**
- Muse asked for pages 1-4 of a PDF with one page, and got an error; it gets the pages there are now.
- It opened the lease as a zip to see which text a comment was about, so comments now quote it.

Not tested: real documents made by Office, Google Docs or LibreOffice (the samples came from Python libraries), a model that can't see images, macOS and Linux.

## 2026-12-22: Old edits make room too

When the context fills up, the texts of old `write_file` and `edit_file` calls are now replaced by a note, together with the old tool results. Before, they stayed, and the reply below that failed was stuck because of them. Its three refused requests, of 40,000 tokens each, come to about 29,000 now.

The coding job of the comparison below was run three more times with the same 40,000 tokens. All three finished: two without a miss, one with the miss opencode had (still offering `context`). No request was refused, but one of 41,900 tokens slipped past the test's own limit, which counts a little low; a real server would have refused it, and the app would have made more room and tried again.

**Surprises**
- The model does copy the note into new edits: 7 of 152 file calls. `write_file` and `edit_file` refuse a text with the note in it and say to read the file; no file got it, and the model went on by itself.

Not tested: any model but Muse-Glimmer. A job long enough still fills the context: the user's messages, the model's own text and other calls are never left out (see automatic compaction in the backlog).

## 2026-12-22: Long jobs in opencode and in this app

Three jobs of three or four messages each, in this app and in opencode 2.6.4, with Muse-Glimmer on the same server and everything inside the job's folder approved. A script checked the files afterwards. "Limits": a vague request in a small expense tracker, then a change of mind, an undo command and one more change. "Minutes": the decisions about 16 topics from a year of meeting notes, with later questions about them. "Search": new parameters for `search_files` in a copy of this app, with a change of course halfway. Minutes and search ran with a context of only 40,000 tokens, to see what happens when it fills up.

| Average | Runs each | Jobs without a miss, app / opencode | Seconds | Tokens written |
|---|---|---|---|---|
| Limits | 3 | 3 / 3 | 285 / 315 | 24,000 / 27,800 |
| Minutes, small context | 3 | 3 / 3 | 263 / 436 | 27,300 / 47,200 |
| Search, small context | 2 | 1 / 1 | 460 / 751 | 36,300 / 134,800 |

- **The app's miss**: the last reply of one search run stopped with "no longer fits in the model's context", with one test still failing. Every tool result that could go had been left out, but the texts of the model's own past edits, about 15,000 of the 40,000 tokens, are never left out. opencode finished both runs; it wrote a summary and went on in one of them.
- **opencode's miss**: told that `context` goes away, it still offered it to the model in one run.
- **README**: opencode added the new commands to the README in all three limits runs, unasked. The app never did, and mentioned it once: its prompt says not to add documentation nobody asked for. Not counted as a miss.

Four checks were corrected after reading the results, because they failed answers that were right: a quote without its full stop, a decision that repeated the old date, a function with "budget" in its name, and a change in `registry.py`. All runs were scored again with the corrected checks.

**Surprises**
- In a first try opencode left its job folder and edited three files of this repository: the prompt held a path to the repository's Python, and everything was approved. The files were restored and matched a fingerprint taken before. The runs above used a Python of their own, refused opencode's file tools anything outside the folder, and checked this repository around every message.

Not tested: any model but Muse-Glimmer, a full 500,000-token context, and search more than twice.

## 2026-12-22: The same jobs in opencode, and search patterns

Four jobs, three times each, in this app and in opencode 2.6.4 (the program inside its desktop app, with data of its own), with Muse-Glimmer on the same server and everything approved. A script checked the results: a bug fix and a feature in a small repository with house rules, a table of facts about this app's tools from its code, a sales report from CSV files with traps, and a new parameter for `search_files` in a copy of this app.

| Average of 3 | Checks passed, app / opencode | Seconds of model time | Context at the end, tokens |
|---|---|---|---|
| Fix and feature | all / all | 39 / 43 | 17,000 / 24,100 |
| Table of facts | all / all | 39 / 52 | 34,200 / 67,700 |
| Sales report | all / all | 30 / 29 | 29,700 / 32,200 |
| New parameter | all / all | 93 / 108 | 51,100 / 61,500 |

All 378 checks passed in each. So on jobs of this size the two do equally well; these jobs were too easy to show which is better. The app uses less context. About 3,500 tokens of opencode's are the user's own 19 skills, which it finds in the home folder; in the table job it read large files whole in two of three runs.

Before this, `search_files` took a query as plain text unless `regex` was set, and models wrote `stop|cancel` without it and found nothing. The query now matches as a regular expression or as it is written, and `regex` is gone.

**Surprises**
- opencode gave Muse no task list tool, and neither app's model used helpers or asked a question in these jobs.

Not tested: long jobs that fill the context, vague requests, changing course halfway, and any model but Muse-Glimmer.

## 2026-12-22: Questions and helpers

Two new tools in chats with a folder. With `question` the model asks the user something in the middle of its work, with options to click. With `task` it sends a helper, with a conversation of its own, to look something up in the folder and report back; helpers can only read.

Tried with Muse-Glimmer. It asked three fitting questions when told to find out what was wanted, and none on two clear jobs ("add an export command", a question about one function). One broad question about a copy of this app's backend, answered without and with three helpers: the chat held 53,000 tokens without and 17,000 to 24,000 with, but it took 89 s without and 200 to 256 s with (two runs). Stopping a reply stopped its helper at once.

**Surprises**
- Muse didn't use helpers by itself for that broad question, only when asked to. With its 524,000-token context and faster answers without them, that was a fair choice, so the prompt wasn't changed.
- Two of the three helpers' reports lost their end: the limit for web pages (12,000 characters) applied to them. They have their own limit now.

Not tested: any model but Muse-Glimmer, helpers with a small context, and whether the answers with helpers are better.

## 2026-12-22: Room in the context before it is full

The oldest tool results are now left out when a request would fill 80 % of the context, down to 60 %, and they stay out in later replies (`context_fit.py`). Before, nothing happened until the server refused a request; then every older result went at once, the model saw only the latest round's results for the rest of the reply, and the next reply started with a refused request again.

Tried with Muse-Glimmer and a proxy that imitates a small context, on jobs that read six or eight log files too big to fit together. The old code was refused twice in each of 4 runs, the new code never in 12.

**Surprises**
- The model can't know that results disappear. In one run it kept no notes, read the first files again when it had finished, which pushed out the last ones, and made up a line of those. The folder prompt now tells it to write down what it needs from a result. With that it read 7.8 files on average instead of 10.5 (4 runs each, 6 needed); all 8 runs gave the right lines.
- Tokens per character differ a lot: these logs have about 2 to 3 characters per token, not the usual 4. So the ratio is learned from the server's counts.

Not tested: a context that is really that small, Ollama, and any model but Muse-Glimmer.

## 2026-12-22: A live test of working in a folder, as whole jobs

Six jobs with Muse-Glimmer in throwaway folders, to see the features work together: a coding job in a Git repository, changing course halfway, a web page with the preview, a long session in a small context, things going wrong, and the desktop window. What it found, all fixed:

- **8 tool rounds was far too few** for a job in a folder: the first one was cut off after three files. Folder chats have their own limit now, 100. At the limit the model is told so; before, it went on calling tools and llama.cpp failed the reply.
- **A failed, stopped or interrupted reply was forgotten** by the model although its tools had changed files. Its tool rounds now stay in the conversation.
- **Closing the app in the middle of a reply lost all of it.** It is now saved round by round, and can be undone.
- **"Continue in a new chat" failed** with an empty summary when the model spent all its tokens thinking.
- **Made-up quotes after the context filled up:** 26 of 40 quoted log lines were wrong in detail (5 runs), as the model wrote from memory what had been left out. With a clearer note in place of the left-out results: 0 of 32 (4 runs).

**Surprises**
- The incident numbers in those log lines were all right; only a detail nobody asked for was wrong. The test's first check looked at the numbers only and passed.
- Asked to read files outside the folder, the model refused by itself, so that guard was only tested by the unit tests.

The native parts of the desktop window were tried in the real window: the folder dialog, the file dialog for a skill's zip, the save dialog for a backup (cancelled and saved), and zoom. The dialogs worked. Zoom didn't: Ctrl and +, - or 0 did nothing, because pywebview turns the browser's own shortcut keys off. The page now handles those keys and asks the window to zoom (`step_zoom`). Turning all the browser's keys on would also have brought reload and print. Settings also showed `todo_write`'s whole instructions for the model; it has a short text now.

Not tested: zooming with Ctrl and the wheel (the test tool may not hold Ctrl while it scrolls), macOS, and any model but Muse-Glimmer. The small context was imitated by a proxy that refuses long requests as llama.cpp does.

## 2026-12-22: Pick, edit and install skills

- `/name` at the start of a message uses that skill, with a list while typing. Its instructions go with the message, so it doesn't depend on the model choosing to load it.
- Settings makes, edits and deletes the app's skills, and installs them from a repository or a zip after showing every file.
- With Muse-Glimmer: two picked skills were followed at once, without a tool call. Installed from a zip in the app; anthropics/skills (20 skills), a folder of it, a GitLab and a Codeberg repository were downloaded and read.

**Surprises**
- Codeberg answers 403 to a download that looks like a browser and 200 to one that says it's a program, so these downloads don't use `fetch_page`'s browser headers.
- Windows won't delete read-only files, which a cloned repository has, so deleting a skill clears that first.
- The picked skill didn't show above the message until a reload: the live event only took over the files.

Not tested: macOS, and the desktop window.

## 2026-12-22: The chat header fits narrow windows

- With the sidebar open at 768px, a new chat's header was 223px too wide and the page scrolled sideways. The model button never shrank: its name could take 40% of the window, whatever the sidebar and the preview pane left.
- The header is now a size container and gives way by its own width: the endpoint's address first, then the labels of "Work in folder" and "Temporary chat", then the folder's name and the token count, and the model's name shortens. Tooltips have what's hidden.
- Measured from 720px (the desktop window's minimum) to 1600px, for new, temporary, saved and folder chats, and with the preview pane open: nothing overflows.

Not tested: the desktop window itself, only a stand-in for its zoom button.

## 2026-12-22: Git's read-only commands without asking

- Plain `git status`, `diff`, `log`, `show` and `branch` lists run without a click in chats with run_command, with a switch in Settings (on). Anything not known to be harmless asks as before (`tools/git_read.py`).
- Tested on real repositories set up to run a program through a filter, a textconv or diff driver, `diff.external`, fsmonitor, an included config, a hook and a nested repository. Each did with plain git, and none did here.
- With Muse-Glimmer: asked to review uncommitted changes, it ran five git commands without a click and found the planted bug; its `git add … && git commit` asked.

**Surprises**
- `ls` and `cat` were left out: the file tools do that without asking already.
- Git for Windows follows a junction put in place of a tracked folder, so `git diff` showed files outside the folder. It now asks when a tracked folder leads outside.
- A filter can't be turned off by an option, so the check of the repository's config is what stops it.
- A repository with submodules, or with the chat's folder being only a part of it, always asks.

Not tested: macOS, and the desktop window.

## 2026-12-22: Skills per chat

- Chat settings has a Skills list with a switch for each skill of the app and of the chat's folder. A chat keeps only the ones it changed; the others follow Settings.
- With Muse-Glimmer and the release-notes skill off in Settings: a chat that switched it on loaded and followed it, and the same request in another chat didn't load it.
- In a folder with two skills of its own, the list showed both as soon as the folder was set, the folder's release-notes in place of the app's. The model followed the folder's version, left a skill alone that was off, and used it from the next reply once it was switched on.
- A skill whose answer comes from its Python script, in a folder with a space in its name: Muse-Glimmer ran it with run_command in a folder chat and with run_python in a plain chat, with the right answer each time.

**Surprises**
- The model sees the file of a switched-off skill in the folder's listing. It left it alone, but considered reading it, so the prompt now names the folder's skills that are off. Asked again, it took the skill as off straight away.
- In the plain chat the model first searched its working directory for the script. The skill tool now says where the skill's folder is in plain words, and gives a file's full path when it reads one; three more tries all went straight to the script.

Not tested: the desktop window.

## 2026-12-21: Skills

- Skills in the Agent Skills format: the app's own in `<data dir>/skills/`, and in a chat with a folder that folder's (`.agents/skills`, `.claude/skills`, `.opencode/skills`). The prompt lists names and descriptions; the `skill` tool loads one, or another file of it. Settings lists the app's skills with switches and says why a folder isn't used.
- With Muse-Glimmer, a request for release notes loaded the release-notes skill, read its `template.md` as told, and followed both; an unrelated question loaded nothing.

**Surprises**
- PyYAML was only there through another package; it is now a direct dependency.
- SKILL.md files written on Windows have CRLF line ends, which reached the model; they are turned into LF.

Not tested: the desktop window.

## 2026-12-21: A shell tool

- `run_command` runs one shell command in the chat's folder: tests, builds, git. Off until turned on in Settings, asks before every run, and only in chats with a folder.
- Windows: PowerShell 7 if installed, else Windows PowerShell 5.1; Settings can pick Git Bash. macOS and Linux: bash. The folder prompt names the OS and the shell, with that shell's traps.
- A 2-minute limit (the model can ask for up to 10), no input, output kept to its start and end, and whatever it started is stopped when it ends.
- With Muse-Glimmer on PowerShell 5.1, the model ran the tests and git, joined commands with `;` (not `&&`), used `Select-Object -First 5` (not `head`) and found the bug without changing anything. With Git Bash chosen it wrote `wc -l *.py`.

**Surprises**
- PowerShell 5.1 run with `-Command` or `-EncodedCommand` writes its errors as CLIXML when its output goes to a pipe, which a model can't read. Running the command from a `.ps1` file gives plain errors.
- Python's `shutil.which("git")` inside Git Bash finds `mingw64\bin\git.exe`, but from Windows `cmd\git.exe`: Git Bash is found by walking up from either to `bin\bash.exe`. `which("bash")` on Windows can be WSL's, so it isn't used.
- A process the command left in the background keeps the output pipe open after the shell ends. Each command's processes go in a Windows job object, so all of them stop at the end, even those whose parent has already gone; `taskkill /T` can't find those.
- While a command waited for approval, its card labelled the code "sh": the shell is known only when it runs. A preview now gives the card the shell and folder before asking.
- PowerShell 7 from winget comes as an MSIX package, run through an app alias in `WindowsApps`. The shell joins the job object, but a packaged app starts its children outside any job, so a process it left behind kept running and kept the output open (a 2-second limit took 7). The tool now also stops every process descended from the shell, found by parent id (which outlives the parent), skipping any that started before its recorded parent (a reused id). With that, PowerShell 7.7.1 passes the same checks as 5.1, and the model used `&&` there (`python -m unittest discover -v && git log`, so the log didn't run when a test failed).

Not tested: PowerShell 7 from its MSI (outside `WindowsApps`), macOS, and the desktop window.

## 2026-12-21: Any file in the preview pane

- A file picker opens any file of the chat's folder in the preview pane: the eye button in the header, the pane's search button, or Ctrl+P. Typing part of a name (or its letters in order, or several words) narrows the list; arrows and Enter choose.
- It lists the folder as the file tools do, so `.gitignore`d files, `node_modules` and venvs stay out.

**Surprises**
- Ctrl+P is the browser's print. The app takes it only in a chat with a folder, and leaves it to the browser everywhere else.

Not tested: a folder near the 20,000-file limit; the desktop window.

## 2026-12-21: The preview pane

- A pane on the right shows a file of the chat's folder: HTML pages run, images, Markdown rendered, code highlighted. A file name in a reply, or the eye button on a file card, opens it, and it reloads when the file (or for a page, its CSS and scripts) changes.
- Pages the model wrote run sandboxed, with an origin of their own: they can load their own files but not the app's API, cookies or storage. Files are served from a keyed address outside `/api`, so relative links work.

**Surprises**
- The in-app browser used for testing refuses every iframe with a `sandbox` attribute (`ERR_BLOCKED_BY_CLIENT`), even `allow-scripts` alone, while the same frame without it loads. It's that browser's rule. HTML was checked in headless Chrome instead, with a probe page, both on its own and inside a frame sandboxed like the pane's: origin `null`, `/api` refused, cookies, storage and the parent window blocked, its own CSS loaded; the model's click-counter page showed with its styles.
- At first the pane took its full 560px and left the chat 220px wide. It now gives way, down to 320px, before the chat gets narrower than 420px.
- streamdown caps a code block at 400px with an inline style, so a file showed in a small box inside the pane. The pane lifts the cap.
- A file changed outside the app (appended from a shell) showed in the pane within about a second.

- In the desktop window (WebView2) the pane works as in a browser: the probe page showed the same results, the model's page ran (its button counted clicks), and editing a file on disk reloaded the pane. The window's `pywebview` bridge isn't in the page. WebView2 does give the frame `chrome.webview`, the channel pywebview's calls travel on, and pywebview's handler doesn't check which frame a message came from. But a message posted from the sandboxed frame never reached it (neither a printed `console` call nor an alert box): WebView2 raises the window's message event for the top-level page only.
- Dragging the pane's edge resizes it, up to where the chat would be narrower than 420px; double-clicking resets it to 560px. The width is kept.

Not tested: "open in a new tab" from the desktop window (it goes to the system browser, like other `target=_blank` links); a token on the LAN in a real browser (covered by tests).

## 2026-12-21: A task list

- In a folder, the model can keep a task list with `todo_write` (opencode's `todowrite`, ported with its notice). The latest list is pinned above the message box with what's done and what's in progress, and each update is a card in the reply.
- The list lives in the call that sent it, so it follows the branch shown and needs no table of its own.

**Surprises**
- With opencode's wording ("use it when a task has 3 or more steps"), the model never used it, even for a numbered five-step request: it went straight to the work. Telling it to write the list first, before the first step, made it write the list at once and mark each step as it went (0, 2, 3 of 5 done).
- That live run ended with llama.cpp's own error ("does not match the expected peg-native format") after the Python run: the server couldn't parse the model's next turn. Not this app's; the list stayed pinned at 3 of 5, so "continue" picks up from there.

- A list kept over three replies ("do step 1 and stop", "go on, step 2 only", "finish steps 3 and 4"): each reply sent the list on from where the last left it (1, 2, then 4 of 4 done), and the panel showed it between replies and hid once all was done. The light theme reads well: the panel, the cards and their marks.

Not tested: other models.

## 2026-12-21: Instructions as opencode handles them

- Compared with opencode's current source: it gives no file tree or README (ours stay: the model skipped its exploring call with them), but handles instruction files in three ways ours didn't. Now ours does too:
  - `CLAUDE.md` is read only where there's no `AGENTS.md`, so a folder with both doesn't send nearly the same instructions twice.
  - Reading a file in a subfolder brings that subfolder's `AGENTS.md` (and those between it and the top) with the result, once per chat.
  - When the top's `AGENTS.md` changes during the chat, a notice with the change goes with the next message. The system prompt stays as it was.
- opencode's global `AGENTS.md` wasn't taken: Settings' system prompt and each model's extra instructions do that here.

**Surprises**
- Live, asked whether `tools/helpers.py` follows the project's rules, the model cited `tools/AGENTS.md`'s rule, which came with the file. It had also asked for both `AGENTS.md` files in the same round, before it saw that. After the top's `AGENTS.md` changed to allow numpy, it answered "numpy is allowed" without tools: the notice was the only place it could have learnt that.

Not tested: a change to a subfolder's instructions (not followed, by design); many nested folders.

## 2026-12-21: The folder's context in the prompt

- A chat in a folder starts knowing the folder: the folder prompt ends with its file tree, its `AGENTS.md` and `CLAUDE.md` (as instructions to follow) and its README (as context).
- It is worked out once per chat and kept, so the system prompt stays the same for the whole chat and the server can reuse what it read. A tree that changed with each file written would make it read the whole conversation again.

**Surprises**
- With an `AGENTS.md` that asked for a closing line, the model added it and kept to the file's "standard library only" rule. But at first it listed the folder and read `AGENTS.md` again anyway: the prompt also says "don't guess what a file says: read it". Saying that the tree is current at the start and the files are given in full stopped the second read. In a fresh chat asked to add a method, it went straight to `read_file`, with no `list_files` first.

Not tested: big projects (only the 150-entry folding in the tests); models other than Muse-Glimmer.

## 2026-12-21: Undo per reply

- Before a reply's `write_file` or `edit_file` first changes a file, the file is copied into the chat's folder (`checkpoints/<reply id>/`). A reply that changed files has an undo button. It shows what undo will do, then puts the files back and deletes the ones the reply made.
- Undo goes back to here: undoing a reply also undoes later replies that changed the same files, listed in the dialog. A file changed since outside the chat is flagged: undo loses that change.
- The model is told about undone replies, so it doesn't go on as if its changes were there.
- A write that would replace a binary file says so on its card ("replaces a binary file", in red), since its diff can only show the new text. Undo puts such a file back byte for byte: tried live with a PNG.

**Surprises**
- Live, after undoing two replies (an edit each to `inventory.py`, and a new `NOTES.md`), the file had the same hash as before them, CRLF line ends included. Asked without tools whether `add_item` had its docstring, the model said it had been undone.

Not tested: undo on Linux or macOS through the app (the tests pass on Linux); files that are open in another program on Windows while undo puts them back; the light theme.

## 2026-12-21: Diffs in approvals

- A change by `write_file` or `edit_file` that waits for Run shows its diff in the card, collapsed: +added −removed in the header, and a click opens it (added lines green, removed red, 3 lines of context). Afterwards the card keeps the diff of what was written.
- Tools can have a `preview`, run before the question. An edit that can't be made now fails without asking; before, the user was asked to allow an edit that then failed.
- The diff is in the call's meta (`tool_status` gets `meta`), so it costs the model nothing.

Not tested: the light theme (the app's own theme setting kept the page dark); the desktop build.

## 2026-12-21: One folder prompt for every model

- The folder prompt is merged from all of opencode's agent prompts, not only the one it gives Muse models: about 1,200 words in seven sections. New in it: a question gets an answer, not a change; a request gets done in full, with the smallest change and nothing unasked (tests, docs); don't invent requirements; fix a mistake when the user points it out, and weigh a challenge on its merits; fit and reuse the code around a change, readable code, check that a library is there; existing tests rather than new ones; nothing destructive with Python or git unless asked; a short final answer that leads with the outcome, with path:line and any assumptions.
- No prompts per model family. A model's override in Settings can add extra instructions to the system prompt, for a habit that model shows.

**Surprises**
- Asked whether the code could crash, the model ran eight probes before answering, answered with path:line references, and said no files were changed. Asked to fix one crash, it made a three-line fix in the file's own style and checked it.

Not tested: models other than Muse-Glimmer; whether the longer prompt costs anything with small models.

## 2026-12-21: A prompt for working in a folder

- A chat with a folder gets a longer system prompt in sections (`folder_prompt.py`, about 700 words): the folder, the file tools, checking your work, how to work, reporting. Built from opencode's agent prompts with their MIT notice: the baseline, and `meta.txt`, which opencode gives Muse models (the live model is one). opencode's current prompts are short; most of what it does well is in its tool descriptions, already ported for `edit_file`. Chats without a folder get the same one paragraph as before.
- `run_python` can import the folder's own modules: it runs with `-I`, which leaves the working folder off `sys.path`, so `from inventory import Inventory` failed. The folder now goes first, as with plain `python`.
- `list_files` shows the folder itself as `./`. It showed its name (`edittest/`), and the model read `edittest/inventory.py` as a path.

**Surprises**
- Both bugs showed up only because the new prompt made the model check its work by running it. The model worked around the import itself (`sys.path.insert`), which hid the bug in its report.
- With the prompt the model read before editing, kept edits small, ran a check of its own after each change, and ended with what changed, that nothing else did, and what it checked.

Not tested: the desktop build; checked in dev in a browser tab against the live model. Whether the prompt helps on harder tasks than adding a method isn't known yet.

## 2026-12-21: A forgiving edit_file

- `edit_file` finds old_text even when the model copied it loosely: typographic quotes, dashes and spaces, spaces at line ends, indentation off by the same amount on every line, and `read_file`'s line numbers left in. Windows line ends match plain ones. When nothing matches, the error shows the closest lines. How it works is in [BRIEF.md](BRIEF.md#file-tools-toolsfilespy); the code is `tools/edit_match.py`.
- Ported from opencode's current edit tool (`packages/core/src/tool/plugin/edit.ts`; the repo moved to anomalyco/opencode), with its MIT notice. It has three tiers and guesses nothing. The indentation and line-number tiers are added here, for local models.
- Failed file cards say "Couldn't edit" (they said "Edited"). The folder field's hint mentions the file tools.

**Surprises**
- The live model's own edits matched exactly every time; the loose tiers only ran when it was told to copy badly.
- Told to send old_text with no indentation at all, nothing matched: the lines are indented 4 and 8 spaces, and only an even shift is forgiven. The error now says where the lines are and shows their indentation; the model then retried correctly on its own.

Not tested: the desktop build. Checked in dev in a browser tab against the live model, on a file with Windows line ends.

## 2026-12-21: File tools

- In chats with a folder the model gets `list_files`, `read_file`, `search_files`, `write_file` and `edit_file` (`tools/files.py`). Reading runs by itself; writing asks. They show under "Files" in the composer's Tools menu, and as one switch in Settings. How they behave is in [BRIEF.md](BRIEF.md#file-tools-toolsfilespy).
- `.gitignore` files are read with `pathspec`, a new dependency (small, pure Python): shelling out to git would miss folders that aren't repositories, and computers without git.
- Listing and searching follow no link out of the folder. The first version skipped only symlinked folders, so a Windows junction, or a symlinked file on any system, let `search_files` print lines of a file outside the folder (`read_file` refused it). Found by checking how the tools behave on each OS.
- Registry: tools can opt out of the reuse of identical calls (a read after an edit must see the edit) and of the app-wide result limit, and boolean arguments given as text are read as booleans (`"false"` was true before).

**Surprises**
- The live model (Muse-Glimmer 30B on llama.cpp) used the tools as meant on the first try: listed, searched, read three files, made two edits in one round, then read both files again to check them.

Not tested: the desktop build; checked in dev in a browser tab against the live model, with `run_python` off so it had to use the file tools. The backend tests also ran on Linux (WSL Ubuntu), where the symlink tests run; on Windows they are skipped without Developer Mode.

## 2026-12-21: Work in a folder

- A saved chat can be given a folder on the computer (`chats.work_dir`, a migration): "Work in folder" in the header of a new chat, or the chat settings at any time. The desktop window has a folder dialog; a browser tab takes a pasted path, which the backend checks (`POST /folders/check`) before the chat exists.
- `run_python` works in that folder, and the system prompt names it, says the files are the user's, and gives the attachments' folder. Without a folder nothing changed.
- Temporary and side chats can't have one. An import drops it; an export keeps it.
- Decided: a temporary chat can't work in a folder (it was an open question in the backlog).

Not tested: the desktop window's folder dialog; checked in dev in a browser tab with a fake model that runs Python in the folder.

## 2026-12-21: Adjacent tool calls on one line

- Two or more tool calls in a row, with no text or reasoning between them, now show as one "Used N tools" line with a summary (`web search ×2, page read`), the total time and any failures. It is closed by default and opens to the usual cards. Calls from consecutive rounds join the same line when the later round wrote nothing first. A single call keeps its own card.
- The line opens by itself while a call waits for Run, and images (draw, matplotlib, MCP) stay shown below it while it is closed.

Not tested: the desktop build; checked in dev with a fake model making three draw calls over two rounds.

## 2026-12-19: Dollar amounts aren't maths

- Two prices in one paragraph no longer turn the text between them into a formula. `lib/mathSyntax.ts` wraps the `$…$` tokenizer with Pandoc's rule (no space just inside either `$`, no digit after the closing one); `$ x $`, padded on both sides, still works. The view and "Copy as plain text" share it.
- Still ambiguous, and still read as maths: `$TSLA/$AAPL`.

## 2026-12-19: fetch_page tries a Firefox fingerprint

- When a page answers 401, 403 or 429 to the plain httpx reader, `fetch_page` asks once more with `primp` as Firefox, TLS and HTTP/2 fingerprint included. A refusal after that is respected, and other errors are not retried.
- The primp request goes through a local HTTP proxy (`GuardedProxy`) that resolves and pins every connection to a checked public IP, and redirects are followed by hand with the same check, so the SSRF guard stays in front of both paths.

**Surprises**
- Impersonation got past fingerprint-level refusals (IGN, Quora and Zillow went 403 to 200) but not serious bot filters (G2 403, WSJ 401, Bloomberg 403).
- Glassdoor went 200 then 403 after repeated hits from the same address, so even an impersonated fetch can be rate-limited.
- primp keeps pooled HTTP/2 connections open after its client exits, so the local proxy has to close its side; primp logs a harmless `h2 connection driver error` about a missing TLS close_notify when it does.

Not tested: the desktop build; live sites were tried in dev only.

## 2026-12-19: DuckDuckGo Lite and Bing engines

- Tier 1 of `web_search` is now `duckduckgo_lite, yahoo, bing`; tier 2 keeps `duckduckgo, mojeek, startpage`.
- `tools/ddgs_engines.py` adds DuckDuckGo Lite (its results link straight to the pages) and re-enables ddgs's disabled Bing engine, both with a pinned Firefox fingerprint instead of ddgs's random browser choice.

**Surprises**
- DuckDuckGo's HTML endpoint answered HTTP 202 to every fingerprint, but the Lite endpoint answered Firefox and Safari with real results while Chrome and Edge got the challenge.
- Bing answered Firefox with real results too; ddgs disables the engine, and its parser worked as it was.
- ddgs hides the status code: any non-200 becomes "No results found", so a 403, a 202 challenge and a captcha look the same.

Not tested: the desktop build; the live search test was run in dev.

## 2026-12-19: long tool runs

- `run_python`'s default limit is 30 min instead of 30 s, and can be set up to a day (was 10 min). MCP calls get 30 min instead of 2. Long work is normal; the limits are for code and servers that hang, and Stop ends a run at any time.
- The card of a running tool shows how long it has run, not counting the wait for Run.
- What a snippet printed before it was stopped at the limit now reaches the model; it was lost in Python's buffer.

## 2026-12-19: packages from a chat

- `run_python` takes `packages`, installed before the code runs. The card lists them, and one Run covers both. With "Always allow" or asking turned off, they install without asking, like the code.

**Surprise:** uv makes venvs without pip, so a model trying `pip install` from code failed and told the user the sandbox blocks it.

## 2026-12-19: a folder per chat

- Attached files, tools' images and `run_python`'s files are in `<data dir>/chats/<chat id>`, not in the database. Existing ones are moved at the first start, after the usual copy of the database before an upgrade.
- `run_python` works in that folder: later runs find earlier files, and it can open attachments.
- The daily database copies no longer contain attached files, so they don't protect them. Export does.

The database file doesn't shrink after the move; the space is used again.

## 2026-12-19: charts in replies

- matplotlib figures and image files from `run_python` show below its card, also when the card is closed. Click to enlarge or save. Images from MCP tools show the same way.

The matplotlib tests are skipped unless it is there: `uv run --with matplotlib pytest -k matplotlib`. Not tested: a real model, and saving an image in the desktop window.

## 2026-12-19: resetting run_python's environment

- Settings, Tools shows the folder of `run_python`'s venv, and Reset deletes it and makes it again with just the packages listed there. Refused while a snippet is running.

**Surprise:** Windows lets the venv's folder be renamed while a Python from it is running, so the app counts running snippets itself.

Tried in the browser with uv and one package (`six`), which also covers installing packages from Settings. Not tested: a computer without uv; the desktop build.

## 2026-12-19: PDFs, read from the web and attached

- `fetch_page` reads the text of PDFs with `pypdf`, up to 20 MB, and marks where each PDF page starts. PDFs are recognised by content, since some servers send them as `application/octet-stream`.
- Scans, password-protected and damaged files are refused with the reason.
- PDFs can be attached to a message. Only their text is kept, as a text attachment under the PDF's name, so storage, backups and the model's side needed no change; figures and the original file are lost.
- The composer shows a rough token count for text files and PDFs, and warns when they won't fit the context.

Tried on two arXiv papers (15 and 75 pages, about a second each). Not tested: the desktop build, and a real model with either.

## 2026-12-19: web search fallbacks

- When the search engines find almost nothing: Exa (with a key), Tavily (with or without one), then Wikipedia's full-text search and Grokipedia.
- Our own parser for Yahoo, the only engine that still answers.

**Surprises**
- ddgs reports a captcha as "No results found", and did the same for half of Yahoo's pages, whose second layout it can't read. It also ran Yahoo's results together and let ads through as results.
- Wikipedia answers 403 unless the client says where to reach its maker.
- Tavily's keyless access refused the very first request from here, then worked a minute later.

Not tested: Exa, or Tavily with a key; the desktop build.

## 2026-12-19: docs split

The implementation plan became [BRIEF.md](BRIEF.md) (the app as it is), this log and [BACKLOG.md](BACKLOG.md). Where the plan and the code disagreed, the brief follows the code.

## 2026-12-18 to 19: after M6

**Safety of the data and the app**
- Other websites can't call the API, and serving on the LAN needs a token (`guard.py`).
- Database copies, daily and before schema upgrades. Deleted chats are deleted from them too.
- One app per data folder. A window that shared another app's server keeps working when that app closes.

**Long and slow replies**
- Separate limits for the first token and between chunks, instead of one.
- Conversations that no longer fit are sent again without older tool results.
- Continue in a new chat, from a summary the model writes.
- Prompt progress for llama.cpp and TabbyAPI.

**Conveniences**
- Side questions about selected text.
- Regenerate with another model, pinned chats, copy as plain text, Ctrl+↑ to edit the last message.
- Sidebar dots, notifications and the taskbar flash for background replies.
- TabbyAPI is recognised, models that aren't loaded are marked, and endpoints name themselves.

**Running and building**
- `run`, `run-dev` and `build` scripts for Windows, macOS and Linux. `run-dev` follows code changes while the app stays open.
- Opt-in tests: end to end in a real browser, and live web search.

**Surprises**
- Search engines refuse scripts: DuckDuckGo answered HTTP 202 and Mojeek a captcha, while Startpage had no results. Asking engines as a group could drop the one that worked, so each is now asked separately, and the model is told when search isn't working. Google is gone from the tiers because ddgs disables it.
- TabbyAPI answers llama.cpp's `/props`, so it was taken for llama.cpp.
- The Think switch never sent Ollama its own field, because the request didn't know which server it was for.
- WebView2 refused the notification permission, and `document.hasFocus()` isn't reliable there. The window flashes its taskbar button instead, going by what Windows says is in front.
- Copying failed over plain http on the LAN: browsers offer the clipboard API on secure pages only.

## 2026-12-18: M6, desktop app

What it delivered:

- **Desktop window** (`desktop.py`, `yudus-chat --app`): the backend runs in a thread of the same process on a socket bound before the window opens (the given port when free, else any free port); the window loads it over HTTP like a tab. If the port already answers `/api/health` as Yudus Chat (browser mode, or a second launch), the window uses that server instead of starting another on the same data. Closing the window stops the server and waits for its lifespan (DB, MCP servers). WebView2 data is kept in `<data dir>/webview` (`private_mode=False`), so localStorage (theme, font, drafts) survives restarts. `--debug` enables DevTools.
- **External links** open in the system browser (`OPEN_EXTERNAL_LINKS_IN_BROWSER` for `target="_blank"`); a capture-phase click handler gives any other off-origin link `target="_blank"`, so the app is never replaced (also in browser mode).
- **Save dialogs**: the page talks to the window only for these, through `window.pywebview.api` (`frontend/src/lib/desktop.ts`): `save_text` (Markdown export) and `save_url` (backup: the backend streams `/api/export` straight to the chosen file, so a big backup doesn't pass through the page; only `/api/` paths are accepted). In a browser the same helpers download as before. Other downloads get pywebview's save dialog (`ALLOW_DOWNLOADS`).
- **Window state**: size, position and maximized in `<data dir>/window.json`, saved on close; bounds are tracked only while the window is in its normal state, so un-maximizing goes back to the right size; a position that is off every screen is dropped (centered instead).
- **CLI**: `--app` / `--browser`, `--open` (browser mode opens the default browser), `--debug`, `--version`. A process with no console (the windowed build) sends stdout/stderr to `<default data dir>/yudus-chat.log` (rotated at 1 MB).
- **Windows build** (`build.bat`, `packaging/`): `npm ci` + `npm run build`, then PyInstaller (`packaging/yudus-chat.spec`) makes `dist/Yudus Chat/` with two executables sharing one `_internal` folder: `yudus-chat.exe` (windowed: the standalone desktop app) and `yudus-chat-browser.exe` (console: serves the app for a browser tab, the usual command line). ~110 MB. No installer: the folder runs where it is and can be moved; data stays in the user data dir. App icon: `backend/yudus_chat/icon.ico`, drawn from the favicon by `packaging/make_icon.py`.
- `run_python` in the packaged app: the exe is not a Python, so the venv is made from an installed Python (`py -3`, `python3`, `python`, skipping the WindowsApps Store stub) or by uv; with neither, the tool says so.
- Tests: pytest 138 (`tests/test_desktop.py`: window state load/save/off-screen/garbage, maximize tracking, save dialogs incl. cancel and path checks, `/api/export` saved through a real server thread, busy-port fallback, CLI modes, log redirection, run_python without Python); Vitest 40 (desktop bridge vs browser download).
- Tried: the PyInstaller build serving the SPA and API, a tool reply through a fake model server (`fetch_page` with trafilatura works in the build), the window opening and closing cleanly with `window.json` written. Not tried: the save dialog by hand.
- Known: ddgs 9.16.1 disables its `google` engine ("backends do not exist or are disabled"), so tier 2 runs as yahoo + startpage; both tiers returned no results on the day of testing, in dev and in the build alike.

## 2026-12-18: M5, polish

Tested against llama.cpp serving Qwen4-35B-A3B (image and text file in one message, Think on / off, web search with Think off, context meter, model overrides, light theme, scan, export then import). What it delivered:

- **Detection** (`llm/discovery.py`): after `/v1/models`, each endpoint's server is asked for what it knows. llama.cpp `/props` (per-slot `n_ctx`, `modalities.vision`, `chat_template_caps.supports_tools`, thinking from the template; `/props?model=` per model in router mode), LM Studio `/api/v0/models` (type, loaded context, `tool_use`, load state), Ollama `/api/version` + `/api/show` per model (capabilities, context length, `num_ctx`), vLLM needs nothing extra. `kind: auto` starts from the `owned_by` hint, then tries llama.cpp, LM Studio, Ollama, and remembers what answered (in memory); a fixed kind asks only that server, `generic` asks nothing. Each endpoint card has a Server type select.
- **Overrides** (`model_store.py`, migration 4 `model_overrides`): `PUT /models/{endpoint_id}/{model_id}` (ids may contain `/`); hidden, context length, caps (tools / vision / reasoning), sampling, `extra_body` (merged into each request, never over `model`, `messages`, `tools`…) and `text_tool_calls` per model. `GET /models` returns each model merged, with `detected` and `override` beside it; an all-empty override is deleted. Sampling layers: app defaults < model < chat. A model marked "no tools" gets no `tools` (the composer greys the toggles); unknown tool support still counts as on. Settings › Models lists every model with a show/hide switch and an editor.
- **Think control**: per chat, kept as `params.think` (`on` / `off`; `auto` removes it and sends nothing). Qwen3-style templates get `chat_template_kwargs.enable_thinking`, gpt-oss `reasoning_effort` low / high, Ollama `reasoning_effort` none / high. If the server answers 400 / 422 before streaming, the request is sent again without those fields. The composer's Think pill (auto → on → off) shows unless the model is known not to reason.
- **Context meter**: each reply saves `context_tokens` (the last round's prompt + its completion); the header shows `used / context` with a ring that turns amber at 70 % and red at 90 %.
- **Attachments**: images (PNG, JPEG, WebP, GIF, ≤ 20 MB; scaled to 2048 px on the long side in the browser) and UTF-8 text files (≤ 2 MB, no NUL bytes), 10 per message, by the paperclip, drag and drop or paste. Uploaded first (`POST /chats/{id}/attachments`, base64 JSON, so no multipart dependency), then sent by id; the message keeps `{type: "attachment", id, name, mime, size}` parts and the bytes live in the `attachments` table (cascade, `secure_delete`, part of the delete transaction) or in memory for temporary chats (moved on Keep). Going to the model: images as `image_url` data URLs for vision models, a short note otherwise; text files inline as `<file name="…">` (cut at 200k chars); with no image the parts are joined into one string. `GET /chats/{id}/attachments/{aid}` serves them with `nosniff` and a sandbox CSP. Edit and resend keeps a message's files. (The plan said attachment *files*; a table is simpler and deletes atomically.)
- **Endpoint scan**: `POST /endpoints/scan` probes 127.0.0.1 on 8080, 1234, 11434, 8000, 5000, 5001, 8001, 8081 and marks servers already added; Settings › Endpoints › Scan localhost adds one with a click.
- **Export / import**: `GET /export` is one JSON file: settings, endpoints (no API keys), model overrides, MCP servers (env / header names kept, values left out), saved chats with messages and attachments (base64). `POST /import` only adds: endpoints matched by base URL (chat and override endpoint ids remapped), chats skipped when their id exists, MCP servers by name (disabled when they had secrets), settings validated like `PUT /settings`. In Settings › Appearance & data.
- **Appearance**: light theme (ivory, same roles; `data-theme` on `<html>`, set before first paint from localStorage; Tailwind's `dark:` follows it so Shiki switches github-light / github-dark), Dark / Light / System; reply font serif / sans and size 14–20 px with a live sample. Kept per browser (localStorage), not in the backend. Inter, Source Serif 4 and JetBrains Mono are bundled via `@fontsource-variable/*`, so no font is fetched at runtime.
- **Keyboard shortcuts** (`app/shortcuts.ts`, Ctrl+/ lists them; ⌘ on macOS): Ctrl+K new chat, Ctrl+Shift+K new temporary chat, Ctrl+Shift+F search chats, Ctrl+B sidebar, Ctrl+, settings, Shift+Esc focus the message box, Esc (in the box) stop, Ctrl+Shift+C copy the last reply, Ctrl+Shift+Backspace delete the chat.
- Tests: pytest 123 (`tests/test_m5.py`: probes for each server, generic kind, scan, overrides API and cascade, think fields and retry, params layering and `extra_body`, attachments through the API incl. no-vision note, rejected types, temporary → keep, context tokens, export → import into a fresh app and again); Vitest 38 (uploads then ids, edit keeps files, think in params, context used, file helpers, Markdown export).
- Not tried live: LM Studio, Ollama and vLLM (their probes are tested against recorded response shapes only), and the Ollama / gpt-oss think fields.

## 2026-12-18: M4, more tools

Tested against llama.cpp serving Qwen4-35B-A3B (Python runs approved, "Always allow" mid-reply, approval after a page reload, MCP calls run and skipped, per-tool policy change). What it delivered:

- **Approval flow**: a tool call that asks first emits `tool_status {status: needs_approval, arguments}` and waits on a future held by the running reply (`agent_loop.Approvals`); `POST /chats/{id}/tool-approval` answers it. Other calls of the round keep running meanwhile; the tool's timeout starts after the answer. Skip returns a "the user chose not to run this" result to the model (`status: skipped`). "Always allow in this chat" is stored per chat (`chats.allow_tools_json`, migration 3) and also answers the reply's other waiting calls of that tool; the chat settings panel lists and revokes them. Stop while waiting saves the call as cancelled; re-attaching after a reload replays the wait, so the buttons come back.
- **`run_python`**: off until turned on in Settings, asks by default (`tool_approval: {run_python: "ask" | "auto"}`). Runs `python -I -X utf8` in its own venv (`<data dir>/python-env`, made with `uv venv` when uv is on PATH, else `python -m venv`, on first use), in a fresh temp directory, with a minimal environment (nothing from the app's, so no API keys), a time limit (default 30 s, Settings) and 20k characters per stream. The last expression is printed like the REPL; tracebacks show the snippet's frames only. Stop kills the process tree. Packages: standard library by default, extras installed from Settings (`uv pip install` or pip).
- **MCP** (`mcp` SDK 2.x): `McpManager` keeps one task per enabled server holding a `Client` over `stdio_client` or `streamable_http_client` (headers via its own httpx2 client); tools go into the registry as `server__tool` and leave it when the server stops or fails. A global switch (`mcp_enabled`, off by default) and one per server; per-tool policy auto / ask (default) / off, applied without reconnecting. Connecting times out after 60 s; errors show with the tail of the server's stderr. Results: text for the model, images shown in the card. Env and header values are never sent back to the UI (`********`, which keeps the saved value on save).
- Frontend: `PythonCard` (code highlighted, output / errors / result) and a generic card for MCP tools (`server › tool`, arguments, result, images), both with Skip / Always allow in this chat / Run; the Tools menu groups MCP tools by server and marks the ones that ask; Settings › Tools has run_python's warning, ask switch, time limit and packages, and the MCP servers card (add form, paste JSON, edit, restart, remove, per-tool policy, status). The reply now follows content that grows after rendering (code highlighting), so the Run button stays in view.
- Tests: pytest 107 (approvals, run / skip / always / stop while waiting through the API, run_python output, tracebacks, timeout, cap, env stripping, kill on stop, MCP against a stdio test server in `tests/mcp_echo_server.py`: tools, policies, env, errors, bad command, the `/mcp-servers` API incl. masking); Vitest 32 (approval events and answering, skipped and still-waiting calls).
- Not tried live: installing extra packages into run_python's venv (the code path is the same `uv pip install` command), and a remote HTTP MCP server (only stdio was tried against a real server).

## 2026-12-18: M3, tools and web search

Tested against llama.cpp serving Qwen4-35B-A3B (multi-round search → read → paged read → cited answer; follow-ups; stop mid-tool). What it delivered:

- Backend: `tools/registry.py` (specs, JSON repair, alias mapping and type coercion, per-call timeout, result truncation, duplicate-call reuse within a reply), `tools/web_search.py`, `tools/fetch_page.py`, `agent_loop.py`; `GET /tools`; chat `tools` switches (`POST/PATCH /chats`); settings `tools_enabled`, `max_tool_rounds`, `tool_result_limit`, `search`, `text_tool_calls`. Tool calls stream in as deltas (`llm/client.py` accumulates them by index; Ollama-style whole calls and missing ids handled).
- **A reply is still one assistant message**, however many tool rounds it takes: each round that ended in tool calls is kept in `tool_calls_json` as `{content, reasoning, think_ms, calls}` (calls with arguments, result text, summary, UI meta, timing, status); the last round's text is the message's content. Going back to the model, rounds expand to `assistant(tool_calls)` + `tool` messages (with `reasoning_content` for the reply in progress only). This keeps the tree, regenerate and branches exactly as in M2.
- SSE adds `tool_call {round, call_id, name, arguments, think_ms}`, `tool_status`, `tool_result {call_id, ok, summary, meta, duration_ms, cached}`; there is one `message_start` per reply (not one per round, unlike §4's sketch). `usage` is totalled across rounds.
- `web_search`: tiers `duckduckgo, mojeek, wikipedia` then `google, yahoo, startpage`. **Brave is left out**: ddgs 9.16 returns its results as cloaked `search.brave.com/go/…` links. Wikipedia is skipped when the region is `wt-wt` (ddgs would ask `wt.wikipedia.org`). Results without an absolute http(s) URL are dropped. Search runs in a daemon thread with a 15 s budget; cached 10 min. **Results are numbered across the conversation**, so `[n]` in any reply points at one source and follow-ups can cite earlier searches.
- `fetch_page`: the SSRF guard is a custom httpcore network backend: every connection (first request and each redirect) resolves the host, refuses any non-public address (private, loopback, link-local, CGNAT, multicast, IPv4-mapped), and connects to the IP it checked, so DNS rebinding can't slip through; proxies are ignored. trafilatura Markdown with a plain-text fallback; pages end at a line break; untrusted-data note in each result.
- When tools are on, the system prompt gets today's date and a short note on citing `[n]` and treating web text as untrusted.
- Text tool-call fallback (`<tool_call>{json}</tool_call>`, held back from the streamed text): a global setting, off by default. Per-model comes with overrides in M5.
- Frontend: rounds rendered as reasoning → text → tool cards (`WebSearchCard` with numbered results, `FetchPageCard` with page n of m, generic JSON card); citation chips link to the result; composer Web search pill (web_search + fetch_page) and Tools menu (per chat, also before the chat exists); Settings › Tools (availability, results per search, region, safe search, max rounds, result limit, text fallback).
- Tests: pytest 88 (argument repair and aliases, streamed tool-call deltas, text fallback, search tiers/dedupe/numbering with a fake DDGS, SSRF guard incl. redirect to a private host, paging, loop: rounds, history, max-round cutoff, parallel/duplicate/unknown calls, chat switches, stop during a tool); Vitest 30 (rounds in the store, saved rounds, citation linking).
- The page reader sends the headers a browser sends (Chrome user agent, `Accept-Language`, `Sec-Ch-Ua*`, `Sec-Fetch-*`) and nothing more: it doesn't fake a browser's TLS fingerprint. Sites whose bot protection still refuses it (seen: IGN, Wikipedia 403; Reuters 401) get a clear "the site refused automated access; use another source" result.
- Known: on Windows, remote sites resetting connections log harmless `ConnectionResetError` noise from asyncio's proactor.

## 2026-12-18: M2, real chat app

Tested against llama.cpp serving Qwen4-35B-A3B. What it delivered:

- Backend: migration 2 adds `chats`, `messages` (tree), `settings` and an FTS5 index (`messages_fts`, with FTS5 `secure-delete` on, alongside `PRAGMA secure_delete`). `chat_store.py` has one interface over SQLite (saved) and an in-process dict (temporary, dropped after 2 h idle); routes in `routes/chats.py` and `routes/settings.py` as in §4. `/api/chat` from M1 is gone.
- Replies run as background tasks (`generation.py`), not inside the request: closing or reloading the tab doesn't stop them, `GET /chats/{id}/stream` re-attaches, and `/stop` cancels and saves the partial reply (`status: stopped`, `finish_reason: cancelled`). A reply left `streaming` by a crash reads back as "interrupted". Stats saved per reply: tokens, tok/s, think_ms, duration, status, error.
- Titles: the first message becomes a provisional title at once; after the first reply the model writes a 2–6 word title (non-streamed, `chat_template_kwargs.enable_thinking: false`, retried without it on HTTP 400/422). Skipped for temporary chats and renamed chats; on by default (Settings › Chat defaults).
- Frontend: routes `/`, `/chat/{id}`, `/settings` (history API); sidebar with Today / Yesterday / Previous 7 / 30 days / month groups, search (title substring + message words as prefixes), `⋯` menu (Rename inline, Export as Markdown, Delete), select mode (checkboxes, Shift range, Ctrl+click to enter, Select all = all matches, Esc); confirm dialogs; temporary chats (toggle on the new-chat screen, dashed composer, Keep this chat, leave confirm with "Don't ask again", deleted on leave / tab close); edit and resend, regenerate, `‹ n / m ›` on every message with siblings; chat settings panel (system prompt, sampling) that also works before the first message; Settings › Chat defaults and Appearance & data (Delete all chats, type-to-confirm). Shortcuts: Ctrl+K, Ctrl+Shift+Backspace.
- Tests: pytest 39 (tree, branching, edit, errors, search, delete cascade including deleted text gone from the DB file, temporary chats leave SQLite untouched, keep, stop saves partial, late subscribers, titles); Vitest 25 (store: create-on-first-message, branches, edit, stop, re-attach, temporary, drafts; tree helpers; grouping; export).
- Not done, by plan: attachments in messages (M5), tools (M3). Per-model overrides and the context meter are still M5.

## 2026-12-18: M1, talk to a model

Tested against llama.cpp serving Qwen4-35B-A3B. What it delivered:

- Backend: SQLite (`db.py`, migrations by `PRAGMA user_version`) with the `endpoints` table only; endpoints CRUD and `POST /endpoints/{id}/test`; `GET /models` (per-endpoint status, latency, detected server, models with context length and vision where `/v1/models` reports them, embedding/rerank models hidden; cached 60 s, `?refresh=1` bypasses). A base URL with no path gets `/v1`. API keys are never returned (`has_api_key` only).
- Streaming chat: `POST /api/chat` takes the whole conversation (no persistence yet) and streams the §4 events (`message_start`, `reasoning_delta`, `content_delta`, `usage`, `done`, `error`). `reasoning_content` / `reasoning` and `<think>` tags are split out already (`llm/reasoning.py`), since thinking models are the norm; tok/s comes from llama.cpp `timings` when present. Closing the stream (Stop) closes the upstream request, so the server stops generating. M2 replaces `/api/chat` with `/chats/{id}/messages` and keeps the same events.
- Frontend: TanStack Query for endpoints/models, zustand for the chat; model picker (grouped by endpoint, filter, keyboard navigation, refresh, context size); Settings › Endpoints (add, edit on blur, enable toggle, test, remove); composer (Enter / Shift+Enter, Stop); replies via `streamdown/core` (no raw HTML) with Shiki code blocks and KaTeX (`$…$`, `$$…$$`, and `\(…\)` / `\[…\]` rewritten); collapsible "Thought for Ns"; copy, retry, tok/s; auto-scroll with "Jump to latest"; deltas applied once per frame.
- Tests: pytest 21 (respx fake server), Vitest 14 (SSE parser, chat store, math delimiters).
- Not done yet, by plan: sidebar history (M2), think control, server-specific `/props` probes and the context meter (M5), bundled fonts (M5). The JS bundle is ~1.2 MB (Shiki + KaTeX); lazy-loading the Markdown renderer is an option if it matters.

## 2026-12-18: M0, scaffold

What it delivered:

- Backend: FastAPI app in `backend/yudus_chat/main.py` with `/api/health`, a JSON 404 for unknown `/api` paths, and the built SPA served with client-route fallback. CLI: `--host`, `--port` (default 8765), `--data-dir` (default from `platformdirs`); `--app` is reserved for M6.
- Frontend: React 19, Vite 8, TypeScript, Tailwind v4 with the theme tokens from §8. `npm run build` writes into `backend/yudus_chat/static/` (gitignored, shipped in the wheel); `npm run dev` proxies `/api` to the backend.
- Tooling: ruff, ESLint, Prettier; pytest (6 tests) and Vitest (2 tests). No CI: checks run locally (commands in `README.md`). `.gitattributes` keeps LF line endings.
