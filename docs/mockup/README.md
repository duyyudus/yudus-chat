# UI mockup (reference for implementation)

The original design of the interface described in [`../BRIEF.md`](../BRIEF.md). Match the layout, spacing, colors and copy; don't copy the markup structure literally.

| Screenshot | Source | Shows |
|---|---|---|
| `01-conversation-select-mode.png` | `Main.dc.html` | Conversation: sidebar (here in multi-select mode), model picker, reasoning toggle, web search card, read-page step, answer with citations and code block, message actions, composer with Web search / Tools / Think controls |
| `02-new-chat.png` | `NewChat.dc.html` | Empty state with the Temporary chat toggle (top right) |
| `03-settings-endpoints.png` | `Settings.dc.html` | Settings, Endpoints tab. The same file also has Models, Tools, Chat defaults and Appearance & data tabs |

## About the `.dc.html` files
- They are HTML from a design tool, not runnable on their own (they need that tool's runtime script).
- Read them for exact values: every color, size, radius and font is inline in `style="..."`, and the SVG icons are inline.
- `{{ name }}` is a template hole, `<sc-if>` is a conditional and `<sc-for>` is a loop; their data and interaction logic is in the `class Component` script at the bottom of each file (e.g. model list, select-mode behavior, delete dialog text).
- States not visible in the screenshots, all in `Main.dc.html`: model picker dropdown open, reasoning expanded, chat row `⋯` menu (Rename / Export as Markdown / Delete), delete confirm dialog (single and bulk), collapsed sidebar.

Theme tokens and fonts are also listed in the brief, §8.
