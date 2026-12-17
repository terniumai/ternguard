# Operator frontend

The operator dashboard is a React app. Python builds a JSON view for each
screen (`ternguard/ui/*_view.py`); the app in this folder renders it. The
built bundle is committed under `ternguard/static/operator/`, so running or
installing ternguard needs no Node.js.

## Develop

From the repository root:

```bash
cd web
nvm install
nvm use
npm ci
npm run dev
```

The Vite workbench at `/workbench.html` renders screens from the shared JSON
fixtures. Run the frontend checks and build from `web/`.

```bash
npm run typecheck
npm test
npm run build
npx playwright install chromium
npm run test:e2e
```

The browser test uses the repository's `.venv/bin/python` by default. Set
`PYTHON` to a different interpreter if needed. Restart a running dashboard
after rebuilding so it serves the new bundle.

Commit the rebuilt bundle with any frontend change that affects it. A frontend
dependency bump must rebuild the bundle in the same pull request. Create
frontend files, styles, text and assets for ternguard from scratch; do not copy them
from other projects.

## Conventions

- **One view model per screen.** A Python route builds a JSON view in a pure
  builder in `ternguard/ui/<screen>_view.py`: the handler reads the stores and
  passes the results in; the builder reads nothing itself. The page mounts it
  with `ui/page_mount.py:mount()`, and the same URL with
  `Accept: application/json` returns it. `web/src/screens.tsx` maps each
  screen name to its component.
- **The view carries the words and the links.** Every data-dependent string and
  every href (titles, explainers, empty states, back links, form actions,
  option lists, Previous/Next labels) comes from the view. React builds no URL
  and holds no URL state. Fixed UI wording lives in `web/src/vocabulary.ts`.
- **No HTML in a view.** Carry plain strings plus explicit fields (for example
  a setting name to show as code); React renders stored text as text, and
  `dangerouslySetInnerHTML` stays banned.
- **Native forms.** Filters are GET forms. Writes are `<form method="post">`
  through `PostForm`, which adds the CSRF token, then a 303 redirect. A POST
  that fails validation mounts the screen again with `form.values` and
  `form.errors`, and never polls.
- **Controls that cannot be used** are shown disabled with a reason:
  `{enabled, reason}`.
- **Every page is a React screen.** Python writes no markup for operator
  pages: the page is the document head, the mount, the view and the shell data
  (`ui/shell_view.py`), and `AppShell` draws the header, menu and footer.
  `tests/test_no_server_html.py` keeps HTML out of `app.py` and `ui/`, except
  the page document, the brand pictures and the guide parser.
- **Styles** are `op-*` classes in `ternguard/static/operator.css`, using the
  tokens in `ternguard/static/tokens.css` (no color literals). There is no CSS
  in `web/`.
- **Contract.** Types are hand-written in `web/src/contract.ts`. Each screen
  state has a golden fixture in `tests/fixtures/operator_views/` written
  through the real stores (`python -m tests.operator_view_fixtures`), pinned
  in Python and imported with its type in `web/src/contract.fixtures.ts`, and
  the workbench renders it.

## Shared components

In `web/src/components/`:

| Component | Use |
|---|---|
| `PageHeader` | The page's one `h1` and explainer |
| `Section` | An `h2` section with optional description, count and actions |
| `Card` | A framed block, labelled by its title or a heading inside it |
| `Button` | Variants primary, secondary; sizes default, compact, dense; `href` renders a link |
| `PostForm` | POST form with the CSRF token and hidden fields |
| `Field`, `FormActions` | Label, hint, error and required mark around one native control; the form's buttons |
| `FiltersRow` | Server-defined GET filters, More filters, and removable chips |
| `DataTable` | Server-defined columns that stack into cards on a phone |
| `AssertionTable` | A recorded run's assertion results on `DataTable`, each row with its detail |
| `Pagination` | Numbered pages with a rows-per-page form |
| `Badge`, `LevelBadge` | A status word in color; a risk level or "Not recorded" |
| `Notice` | Status (info, warning) or alert (error) message |
| `EmptyState` | What an empty list means and the way forward |
| `Disclosure` | Native `<details>`; can start open and opens when the address targets its id or anything inside it |
| `AppShell` | Skip link, logo, menu with the current page, main landmark and footer, from the shell data |
| `CodeBlock`, `When` | Copyable command; a timestamp in the viewer's zone |
| `ExchangeCard`, `ExchangeStrip` | One exchange of a conversation; risk by exchange |

Add a shared component only when a second screen needs it; a piece one screen
uses stays in that screen's folder (`web/src/<screen>/`). Extend a shared
component with an optional prop rather than writing its markup by hand. The
workbench's components page (`npm run dev`, no `?fixture=`) shows every shared
component and variant.

## Design rules

- **Structure.** Every screen has the same frame: header with the logo and
  menu (current entry marked), page title with one sentence on how to read the
  page and its main action, then two to four key facts where they help, then
  the content, then the footer. Spacing and type sizes come from one scale in
  `tokens.css`. Lists and conversations use the wide layout; reading pages
  (Get started, Integrate) the narrow one.
- **Colour.** Brand orange marks what matters (main button, current menu
  entry, highlights) and is never used for body-size text; links are dark text
  with an orange underline. Risk levels and PASS / STEER / BLOCK have their own
  colours (`--tg-risk-*`) and always carry their word, so colour is never the
  only signal.
- **Logo and type.** Logo files in `ternguard/static/brand/` are used as
  supplied, light or dark to match the viewer's setting. Text is set in the
  bundled Raleway (`ternguard/static/fonts/`); nothing is fetched from another
  site.
- **States.** A running action says so and how long it usually takes. An empty
  list says what will appear and links to what fills it, or offers to clear
  the filter that emptied it. Failures say what failed and what to do next in
  plain words. Missing information reads "check failed", "not recorded" or
  "not yet", never "safe".
- **Small screens and access.** The page never scrolls sideways: the menu
  becomes one scrolling row and tables stack into cards. Everything works from
  the keyboard with a visible focus outline, contrast meets WCAG AA, and screen
  readers hear when a run finishes or a live page updates.
- **Levels of detail.** The outcome, risk now and highest, and the risk strip
  come first; each exchange's checks and the run setup are one click deeper.
