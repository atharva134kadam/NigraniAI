# Browser tests

`run.mjs` opens the dashboard in headless Chrome and checks it the way a person would see it. It needs no npm
packages: only Node (22 or later, or 20 with `--experimental-websocket`) and Chrome or Chromium.

```sh
cd dashboard
NIGRANI_URL=http://localhost:8090/ NIGRANI_EMAIL=<root user> NIGRANI_PASSWORD=<password> \
  node tests/browser/run.mjs            # every suite
node tests/browser/run.mjs phone keyboard   # some of them
```

| Suite | What it checks |
|---|---|
| `pages` | Every page in the navigation opens and has content, and shows what this copy's page plan says (a card when not available, a banner when limited, neither when full) |
| `plan` | With the made-up plan in `plans/limited.json`: navigation marks, Not available cards that make no data requests, Limited banners and their `pp-off-*` classes, Dashboard cards hidden |
| `phone` | Every page on a phone (390 px), a tablet (820 px) and a small laptop (1024 px): nothing is wider than the screen (wide tables inside a scrolling box are fine) and the page title stays on one line. The ☰ menu opens with every page and its name, reaches sign-out, blocks the page behind it, and closes on Escape with focus back on ☰; on the tablet and laptop the sidebar is a narrow icon rail. Screenshots go to `out/` |
| `keyboard` | The skip link comes first and moves focus to the page; every page in the navigation can be reached; every control on every page has a name and a visible focus ring; Escape closes the account menu |
| `wizard` | The Setup wizard on its demo answers (`?mock=setup`, `frontend/setup-fixtures/`), from Company to Review |
| `edit` | Edit setup on a copy that is set up: the steps, the locked template, the Versions tab. It reads only: nothing is saved or applied |

Every suite also fails on a script error or an `/api/` request that answers 4xx or 5xx.

**Test clients.** Run it once against each test client's copy (ShopSmart, the clinic, the hotel). The `pages`
suite reads that copy's own page plan, so the same test fits every client.

**Keyboard.** Headless Chrome doesn't deliver real key presses to the signed-in page reliably, so the
keyboard suite checks the page itself: Tab order, names, and focus rings with `:focus-visible` forced on
through DevTools. Try Tab by hand on a real browser before a release.

The password is read from the environment and never written anywhere. Screenshots (`out/`) are ignored by git.
