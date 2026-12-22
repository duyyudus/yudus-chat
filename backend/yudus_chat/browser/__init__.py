"""A browser the agent and the user share: an installed Chrome or Edge, run without a window.

`cdp.py` talks to it (the DevTools protocol), `page.js` reads pages as text, and
`session.py` has each chat's tabs. The tools are in `tools/browser.py`, the pane's connection in
`routes/browser.py`.
"""

from .session import BrowserError, Browsers, ChatBrowser, find_browser

__all__ = ["BrowserError", "Browsers", "ChatBrowser", "find_browser"]
