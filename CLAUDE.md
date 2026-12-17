# clixon-ui

Web UI for the [Clixon controller](https://clixon-docs.readthedocs.io/) built on NiceGUI. It talks to the
controller **only over RESTCONF** (httpx). The controller URL is a command-line argument.

## Run, test

```
uv run clixon-ui https://localhost:1443 -k          # -k = accept the self-signed certificate
uv run clixon-ui https://localhost:1443 -k --reload # dev: restart + browser reload on .py changes
uv run pytest -q
```

- Cached models: the controller's YANG is on disk per controller under `~/.cache/clixon-ui/<hash>/` as `name@revision.yang` (a module is identified by name+revision, so a new revision is fetched and old files are deleted). `service_views.get_schema()` compares the controller's module list with the one the schema was built from at most once a minute and reloads when it differs. YANG edited without a new revision is only picked up by the "Reload YANG" button on `/services` (or by deleting the cache directory). The device RPC index (`rpcschema.RpcIndex`) keeps parsed modules per (name, revision) on disk (`.../rpc/`), re-compares a device's module list every 10 minutes, and `refresh=True` (the RPC page's refresh button) ignores all caches for that device.
- Transactions: polling uses `transactions(summary=True)` (`?depth=3`, no per-device results); `wait_transaction` polls one transaction (`transactions/transaction=<tid>`), never the whole list. Use `client.transaction(tid)` for details. `depth=3` on transactions is verified against the demo controller only (it ignores depth).
- `--debug-http` (or `CLIXON_UI_DEBUG_HTTP=1`) prints every request to the controller on stderr (method, path, `X-Forwarded-User`, status, ms) plus a per-minute summary of the most frequent calls: use it to see what the UI sends and how much load it makes (`httpdebug.py`).
- Defaults: `127.0.0.1:8080`; `--port`, `--host`; URL can come from `CLIXON_URL`. No authentication yet.
- Python 3.14, dependencies via `uv`. `--reload` re-execs into `src/clixon_ui/_dev.py` because NiceGUI's
  reloader needs a plain script (not an entry point or `python -m`).
- `.nicegui/` holds NiceGUI per-browser session storage written at runtime. It is not source; do not stage it.
- Never leave test servers running (port 8080 is the user's). Stop anything you start.

## Layout (`src/clixon_ui/`)

| File | Role |
|---|---|
| `__init__.py` | CLI entry (`main`), startup schema preload |
| `shell.py` | The only real page: header + menu once, `ui.sub_pages(ROUTES)` for the content; the route table lives here |
| `client.py` | `ClixonClient`: all RESTCONF calls. GET retries 502/503; readable errors |
| `dashboard.py` / `stats.py` | Landing page `/` (stat cards, devices/services/transactions panels, inventory buttons pinned at the bottom; refreshes every 10 s only when data changed) / pure numbers for it |
| `views.py` | `frame()` (header + foldable menu), Devices (now `/devices`), Diff/Commit, Transactions pages; grouped `MENU`, `reload_page()` |
| `service_views.py` | Services overview, instance table, create/edit/duplicate form, "commit diff" dialog |
| `device_views.py` | Device configuration viewer (`/devices/<name>`) |
| `rpc_views.py` | RPC page: Run (templates/custom), Available RPCs, CLI tabs |
| `guide.py` / `guide_runner.py` / `guide_exec.py` / `guides.py` | Guides: pure format + validation + check rules / pure run state machine / controller calls + server-side `RunController` / DB access |
| `guide_views.py` / `guide_run_views.py` / `guide_edit_views.py` | Guides UI: list + run history + import/export / runner page / editor (admins) |
| `rpcrun.py` | `run_on_targets` (one device RPC on devices/groups, at most 4 parallel); shared by the RPC page, the map and guides |
| `actor.py` | ContextVar naming the user a background run acts for (user header, view-only guard) |
| `network.py` | Pure: discovery sources (`SOURCES`), `Adjacency`, `build_graph`, `filter_graph`, `group_links`, `radial_positions` |
| `network_views.py` | Network page: user-triggered discovery, ECharts map, links table |
| `schema.py` | Loads the controller's YANG (`get-schema`), parses with pyang into `Node`/`YType` |
| `formdata.py` | Pure: RESTCONF JSON <-> form dict, validation, leafref lookup (RFC 7951 naming) |
| `forms.py` | Renders a form for a YANG node (containers, lists, choices, leaf-lists, leafrefs) |
| `confview.py` | Pure: device config JSON -> Junos-style text, outline tree |
| `rpcschema.py` | Index of RPCs a device offers, parsed from its YANG (`get-device-schema`) |
| `rpcutil.py` | Pure: template variables, read-only checks, CLI command -> RPC request |
| `diffview.py` | Pure parser + renderer for per-device diffs |
| `tables.py` | `data_table()` shared table style; `page_column()`; row-rail expressions |
| `demo/` | `--demo` mode: fake controller in-process (`controller.py`, `netconf.py`, `seed.py`, real controller YANG in `yang/`); see `DEMO.md` |
| `theme.py` | The whole look ("Daylight"): CSS variables + Quasar overrides. `style.py`: button sizes |

Pure modules (`formdata`, `confview`, `rpcutil`, `diffview`, `rpcschema.parse_module`) have unit tests in `tests/`.
Keep logic pure and testable; keep NiceGUI calls in the `*_views.py` / `forms.py` files.

## Controller / RESTCONF facts learned the hard way

- Operations: `POST /restconf/operations/clixon-controller:<rpc>` with `{"clixon-controller:input": {...}}`.
  `ClixonClient.rpc(name, **params)` takes `name` positionally, so an RPC input called `name` needs its own method
  (see `device_schemas`).
- RPCs return a `tid`; poll `/data/clixon-controller:transactions/transaction=<tid>` until `state == DONE`
  (`wait_transaction`). Results of device RPCs come from `device-rpc-result`. Streams: see "Progress stream" below.
- The controller's nginx answers **502 above ~15 parallel requests**. Cap concurrency (we use 4) and keep the retry.
- Candidate datastore is **readable** at `/restconf/ds/ietf-datastores:candidate/...`. Do **not write** there: the RESTCONF
  daemon sends `edit-config cl:autocommit="true"`, so every PUT/DELETE is committed at once (services re-run). Writes go
  through `client.edit_config()` = `POST /operations/ietf-netconf:edit-config` (target candidate, no autocommit) with an
  **XML** body (`netconfxml.py`; JSON cannot carry `nc:operation`). Replacing a list entry = `Op("replace", entry)` (like PUT:
  the hidden controller-managed `created` container must be sent back, `preserved` in the form page), removing = `Op("remove",
  {keys})`; delete callers need the list's key leaf names (`svc.keys`). Then `local_commit()` = bare `<commit/>` = CLI `commit local`.
- `connection-change` (and `config-pull`, `controller-commit`) take a wildcard in `device` (`"*"`; `device-group` likewise) and handle every match inside ONE controller transaction (checked in `controller_rpc.c`). Separate calls for separate devices are separate transactions and upset the controller, so "all devices" is one call with `"*"`, any other selection one device at a time. OPEN only opens enabled devices that are closed (open ones untouched, disabled skipped); CLOSE closes open ones; RECONNECT closes and reopens every enabled device. A device that fails to start aborts the rest of that call.
- Listing a whole list path (e.g. `.../services/l2c:l2c`) fails: lists need a key. Read the parent container.
- Service JSON: top-level list key is `module:name`; submodules map to their belongs-to module (`bgp`, not
  `bgp-customer`). Numbers: int64/uint64/decimal64 are strings in RFC 7951 JSON.
- **commit diff** = `controller-commit` with `actions=CHANGE|FORCE, push=NONE`, then `datastore-diff` of device
  `RUNNING` vs `ACTIONS`. `CHANGE` only runs services whose config changed; for an unchanged instance use `FORCE`
  with `service-instance=name[service-name='KEY']` (other syntaxes are rejected). Closed devices give no diff.
- A device's full config is ~32 MB (`get-device-config`, whole-device GET). Browse lazily: `device=X?depth=7&content=config`
  for the outline, then per-section paths **without** `depth` (`.../config/<root>/<module:section>/<list>=<key>`).
  `policy-options` alone is ~35 MB; the viewer refuses nodes over 4 MB and asks for a single entry.
- Network map: `get-lldp-interface-neighbors` with no arguments returns *all* LLDP neighbours of a device
  (`lldp-neighbors-information/lldp-neighbor-information[]`). Remote system names are FQDNs (`ptx-ac-2.sunet.se`):
  match managed devices on the first label. A link is seen from both ends; `build_graph` merges them
  ("confirmed") or keeps a "one side" link. Neighbours may announce a wrong/duplicate system name or only a
  chassis MAC, and lab loops show up as device-to-itself links, so loops and management ports are hidden by default.
- To support another vendor or RPC for the map, add a `DiscoverySource` to `network.SOURCES` (RPC body + parser to
  `Adjacency`); the page and graph code do not change. Discovery must stay user-triggered (never poll).
- Protocol data on the map is an *overlay* (`network.OVERLAYS`): a set of RPC bodies sent to every device plus a parser
  to `PortMetric`; `apply_overlay` attaches it to both ends of each LLDP link (a LAG member is matched through its
  aggregate, `Link.a_parent/b_parent`). IS-IS (Juniper): `get-isis-interface-information` (`metric-one` = level 1,
  `metric-two` = level 2; use the level the interface runs / the adjacency uses) + `get-isis-adjacency-information`
  (a single adjacency arrives as a dict, not a list). Link status: up / differs (the two ends disagree on the metric)
  / down / **unknown** (an adjacency query failed: never report that as "down") / none. To add another protocol, add an
  `Overlay`; the colouring in `network_views.graph_option` keys off the status names.
- Never run two discoveries at once while testing: overlapping RPCs on the same device make the controller answer
  errors, which looks like a bug in the overlay.
- NiceGUI `ui.echart(on_point_click=...)` raises `KeyError: 'value'` unless every node and edge in the series has a
  `value`. Theme colours for chart text are JS expressions (`':color'` keys) so they follow light/dark.
- Device RPC templates: `device-template-apply` with `type=RPC` and either `template` or `inline: {config: {...}}`.
  Junos CLI works as an inline RPC `{"command": "show version"}`; reply is structured data.
- Device RPC list: `get-device-schema` (detail=true per module). Junos has ~170 `junos-rpc-*` modules (~15 MB,
  ~6,400 RPCs). `get-*` RPCs are read-only, everything else asks for confirmation.

## Progress stream (`progress.py`, `polling.follow`)

- Clixon's native RESTCONF serves SSE at `<url>/streams/controller-transaction-progress` (not under `/restconf`, XML only, no replay). One notification per transaction-state or device conn-state change: `tid`, `state` (INIT/ACTIONS/RESOLVED/DONE), devices with `conn-state` and `result` once they left the transaction. A lagging snapshot: the transaction itself stays authoritative.
- `client.progress` (`ProgressHub`) keeps ONE stream open while anyone listens and fans out; it retries with backoff and `connected` is False when the stream is unavailable. Demo mode has none (in-process ASGI cannot stream), so it polls.
- `wait_transaction` reads the transaction at the start, when the stream reports RESOLVED/DONE, and every 10 s as a safety net; without the stream it polls every `interval`. `on_progress(Progress)` feeds the toast in `views.run_many`.
- Devices and Dashboard use `polling.follow(client, refresh, on_event)`: Devices patches `conn-state` in place per event, both refresh once when a transaction ends, every 60 s as a safety net (a device dropping its session sends no event), and fall back to the old 5 s / 10 s poll when there is no stream.
- Verified against a fake SSE server (`tests/test_progress.py`, httpx streaming) only, not a live controller.

## Single-page structure (read before adding a page)

- Navigation is client-side: `shell.py` builds the header/menu once and a `ui.sub_pages` container swaps only the
  content. A menu click must never reload the browser page (test it: set `window.__marker` in JS, click, read it back).
- A page is a plain builder function (sync or async) registered in `shell.ROUTES`; **no** `@ui.page`, **no** `frame()`.
  Arguments are filled **by name** from path parameters (`/services/{qname}`) and query parameters (`?key=`).
  Path parameters arrive URL-encoded (`l2c%3Al2c`): `unquote()` them. Query parameters are already decoded.
- To add a menu entry add it to `views.MENU` (grouped by purpose) and to `shell.ROUTES`; `views.menu_route()` maps a
  URL to the highlighted entry.
- Use `ui.navigate.to("/path")` (client-side here). Never `ui.navigate.reload()`: use `views.reload_page()`, which
  rebuilds only the content. Background tasks that touch the UI need `context=client`.
- Elements created by a page (including `ui.timer`) are deleted when you leave it, so polling stops (verified).
- `app.add_static_files` must run **before** the catch-all page is registered (it is in `shell.py`), otherwise
  `/static/...` is answered by the page and returns 404.
- The sub-pages container is made full width in `theme.py` (`.nicegui-sub-pages`); keep it, or pages shrink to content.

## Service properties

- `services/properties` is an empty container in the controller YANG; service modules augment it (`bgp-peer`, `customer` list, ...). pyang does not always copy those augments into it (unprefixed `properties` step), so `Schema.properties()` reads the `augment` statements directly.
- Pages: cards under "Properties" on `/services`, form at `/service-properties/{qname}` (`service_views.property_form_page`). Container property = one PUT; list property = one PUT/DELETE per entry (`.../properties/mod:list=key`). Save goes to the candidate only; no commit button (services pick the values up on the next commit). Verified against a fake controller only.

## Access control (NACM, `nacm_views.py`)

- `/nacm` (menu "Access control"): one form for the whole `ietf-netconf-acm:nacm` container (`Schema.nacm()`). Save = PUT of the whole container to the candidate (`client.put_nacm`); Review/Commit reuse the inventory flows (`diff_datastores`, local commit, confirm dialog with a lock-out warning). Verified against the fake controller only.
- `formdata.validate` only checks mandatory leaves of the *selected* choice case (NACM `rule` has `path` mandatory in one case).

## Account page (`auth_views.py`)

- One page, `/account` (header user link): everyone sees "Your account" (password, sign out); admins get a second tab "Users" (`?tab=users`) for user administration. `/admin` is only a redirect to that tab. There is no separate Admin header button.

## Guides (step-by-step procedures, `guide*.py`)

- `/guides` is a grid of equal-size cards with live search (every word must match the name, description, step titles or commands; cards are hidden/shown in place) and an All / Only reads / Changes things filter; the run history tab is a normal data table.
- Menu "Guides" (`/guides`, `?tab=history`), editor `/guides/{gid}/edit` (`new`), runner `/guide-runs/{rid}`. **Admins author, everyone runs**; view-only users only run guides whose steps are all read-only (`Guide.read_only`, set on save).
- A guide is JSON (`schema_version` 1, export/import as a file). Steps: text, confirm, input (sets `{{var}}`), rpc, check (a read-only RPC + rules on the reply, all targets must pass), wait (seconds, or poll a check until it passes, max 1800 s), connection (`connection-change`), pull (`config-pull`). Variables only come from input steps; targets are fixed or `{{var}}`. `guide.validate` is the single source of truth for what is allowed.
- **Writes are always confirmed** (`guide.needs_confirmation`: non-read-only rpc, connection, pull). The author cannot turn that off. Nothing is sent before the operator clicks "Run this step" (tested).
- A run lives in a `guide_exec.RunController` (registry `_active`), runs steps in an asyncio task, and **keeps going when the page is closed**. State is stored in `guide_runs` after every change, together with a copy of the guide. After a UI restart a run that was `running` becomes `failed` ("check the device, then retry or skip"): never repeat a write automatically. The page polls `controller.rev` once a second and redraws only on change.
- The controller client reads the acting user from `actor.acting` when there is no browser session; `auth_views.current_user/current_username` honour it, so the user header and the view-only guard work for background runs.
- Editor has a Form / JSON switch. The JSON view is the Export format; it is read back (`guide.complete_step` fills in keys a hand-written step leaves out, an unreadable text keeps you in the JSON view with the reason) when you switch to Form or press Save, which then runs the normal `guide.validate`.
- Editor "Try it": an author runs a step's RPC once on a connected device (**read-only RPCs only**, `guide.inline_is_read_only`; `{{variables}}` are asked for that try and not saved) and clicks a value in the reply (`guide.leaf_paths`): in an rpc step it is added to `show` (fields), in a check or wait-until it becomes a rule. `show` is rendered by the runner as a summary table (`guide.summary`, built at run time from the full reply and stored in the result) above a folded "Full reply". Fields that go through a list become table columns and gaps stay aligned (`guide.column`). A label that also has a placeholder needs the `stack-label` prop, otherwise they overlap.
- Success and failure of an rpc step: optional `success` rules (all must hold in every target's reply) and `failure` rules (the step fails as soon as one holds, shown as "Failed if: ..."). Without either, an rpc step succeeds when the device answers without an error. A check step is the same idea with required `rules` and its reply folded away (`fold` in the result entry).
- Results are shown by `guide_run_views.show_results`: CLI replies (`{"output": "..."}`) as the device printed them, structured replies as config-style text (`guide.reply_lines`), each with a Text/JSON toggle; open for RPC steps, folded under the rules for checks. RPC output is kept at 64 KB per target in the log (`guide.clip_output`). Abort stops waiting but cannot recall a controller transaction already under way (logged).
- `--demo` without `--database-url` uses its own file (`clixon-ui-demo.db`), so a demo never adds guides or users to the real database.
- Demo: `demo/guides.py` seeds two example guides (an upgrade with writes, a read-only health check); at every demo start the ones missing by name are added (existing ones are never overwritten). The demo `guest` is not an admin, so demo visitors can run but not edit. To look at the editor, start `--demo --database-url sqlite:///x.db` and set `is_admin` on `guest` in that file first.
- Verified against the demo controller only, not a live controller.

## Dashboard layout (`dashboard_layout.py`, `dashboard_edit_views.py`)

- The dashboard is built from a layout the **admins** set for everyone (`/dashboard/layout`, "Customize" button on the dashboard; one row in `dashboard_layout`, none = the default that looks like the old fixed page). Per widget: shown or not, order, width (small ¼ / medium ⅓ / large ½ / full: 3, 4, 6, 12 of 12 columns), height (panels only) and "pin to bottom" (stays below the scrolling part). A preview shows the grid while editing.
- Admins can also add **labels** (up to 20): plain text placed anywhere in the layout, styled as Heading, Text, Info, Warning or Alert box (`label-<n>` entries in the same layout). Always plain text with line breaks, never HTML or markdown.
- To add a widget: add it to `dashboard_layout.WIDGETS` (an older stored layout gets it appended automatically, `normalize`) and draw it in `dashboard._widget`. Widgets only draw what is in the summary `s`; a widget whose data is missing draws nothing.
- Below 1100 px small and medium widgets take half the row, below 700 px every widget is full width (`.dash-cell` rules in `theme.py`).
- The "Guides" widget (start a guide, continue your unfinished runs) is off by default.

## Pending changes panel (`pending.py`)

- All committing happens here. Edit pages (services, inventory, NACM) only **save to the candidate**; their "Save & review" button saves and opens `pending.open_panel()`. Other entry points: "Review & commit" on `/services/<type>` and the dashboard's "uncommitted changes" alert. There is deliberately no header button or polling.
- The panel shows the candidate diff, then (if services changed, or an `instance` was given) the dry-run device diff (`commit_diff`). Commit stays disabled until that diff is shown. The last dry run is cached by candidate-diff text, so reopening an unchanged candidate does not rerun services; "Recompute" forces it.
- Commit kind: one `instance` -> `commit_service(instance)` (FORCE, row rocket icon on the services page); changed services -> `commit_service(None)` (CHANGE); nothing service-related -> `local_commit()`.
- The older description below (`commit_flow`, `commit_diff_dialog`) is gone; only `_run_commit`, `_progress`, `delete_flow` remain. The Open/Reconnect offer after a device commit was dropped with them.

## Service commit / delete flows (`service_views.py`)

- **Commit** = `controller-commit source=candidate push=COMMIT` with `actions=FORCE` + `service-instance` for one
  instance, or `actions=CHANGE` for "all changed services". The controller commits the *whole candidate* afterwards, so
  `commit_flow` first runs the dry run (same as Commit diff), shows the per-device diff, and warns about other
  uncommitted service edits (`servicechanges.changed_instances`, candidate vs running). Nothing is sent without the
  user's confirmation; a pending form edit is applied to the candidate only for the dry run and reverted, and saved
  for real only after confirming.
- **Delete** offers "from candidate" (staged) or "Delete & commit" (`actions=DELETE` removes the service **and** its
  device configuration; asks a second time). There is **no undeploy** in the controller YANG: DELETE removes both the
  service and its device data, nothing removes device data while keeping the service committed.
- Handlers that await dialogs must capture `client = ui.context.client` first and call `views.reload_page(client)` /
  `views.navigate_to(path, client)` afterwards: their own slot may belong to a deleted dialog by then.
- Flows `await` their result dialog (so the page is not rebuilt under it) and `_dispose()` closed dialogs shortly after;
  a closed dialog left in the page can keep a click-blocking backdrop.
- Testing these needs a fake controller (never the real one): record `controller-commit` calls and assert that Cancel
  sends nothing and a confirmed commit sends exactly one with the right `actions`/`service-instance`.

## UI conventions (the user cares about these)

- **Every button with a label has a border** (`theme.py`: a flat button is drawn like an outline one). Use `outline` for Cancel and other secondary buttons; icon-only buttons stay borderless.
- **Buttons shown together have the same size.** Use `BTN` / `BTN_TOOLBAR` / `BTN_SM` from `style.py` via `.classes(...)`
  and `no-caps no-wrap`. Never hard-code widths. Icon-only buttons are exempt.
- **Cards in a grid are the same size** (fixed height, clamp long text).
- **All data tables look the same**: build them with `tables.data_table()` inside `page_column()`. They fill the page
  height, only the body scrolls, header sticky, 52 px rows, coloured rail on the left edge, rows updated in place.
- Polling pages use `polling.poll(interval, refresh)` (never a bare `ui.timer`): it pauses while the browser tab is hidden and refreshes once when it comes back. Polled reads call the client with `cached=True` (`devices`, `transactions`, `candidate_services`, `running_services`, `inventory`): all tabs share one answer for 3 s (30 s for services/inventory). Any write (non-GET) and any new/changed transaction clears the cache; screens that decide what gets committed (`pending.open_panel`) call `client.invalidate()` first. Never pass `cached=True` for forms that write back what they read.
- Pages that poll (`POLL_SECONDS` = 5) must update table rows in place and only when data changed. Never rebuild the
  table (scroll position must survive).
- No hard-coded colours in views: use the CSS variables / helper classes from `theme.py` (`mut`, `err-tx`, `warn-tx`,
  `err-box`, `line`, `bg-page`, pills). Icons are the outlined Material set (filled only for the selected menu item).
- Fonts are bundled (`static/fonts`): Manrope for UI, JetBrains Mono for data. The app must work offline.
- Slot templates inside tables emit with `$parent.$emit(...)`. With `virtual=True` tables (only the RPC list) the slot
  is one level deeper: `$parent.$parent.$emit(...)`. Avoid native event names (`copy`, `click`) as custom event names.
- Header height is one variable, `--header-h` in `theme.py`. Anything sized to the viewport must use
  `calc(100vh - var(--header-h) - ...)` (see `tables.FILL_HEIGHT`), never a hard-coded pixel offset.
- Menu icons/hamburger sit on one centre line (x = 28 px) expanded and folded; keep that when touching the drawer CSS.
- **Light and dark follow the system** (`prefers-color-scheme`): `theme.py` has one `:root` token set and a dark
  override block; `ui.dark_mode(None)` lets Quasar components follow too. Never hard-code a colour: add a token
  to both sets. Quasar utility classes with `!important` (`bg-white`, `text-dark`) beat our own `!important`
  rules, so avoid them (e.g. toggles use `color=transparent`) instead of fighting them.
- When editing the CSS string in `theme.py`, replace unique, complete rules, never slices found with `index()` on a
  selector fragment (that once deleted half the stylesheet). After editing, check `{` and `}` counts are equal and
  look at screenshots of both schemes.
- Primary/negative buttons are *tonal* (pale tint + coloured text, tokens `--acc`/`--dan`). Their rules live in `@layer overrides{}` in `theme.py`: NiceGUI puts Quasar's `!important` utilities in a later layer, and unlayered `!important` rules lose to them (that is why plain overrides silently did nothing).
- **Phones (< 700 px, `views.PHONE_PX` = `breakpoint` of the drawer)**: `theme.PHONE_CSS` holds every phone rule. The menu is an overlay (burger opens it, choosing a page closes it; `views.frame` asks the browser for the width), the header shows icons only (labels hidden, demo pill shortened), fixed widths (`w-96` ...) get `max-width:100%`. Use `--vh100` (dynamic viewport height), not `100vh`. Helper classes: `hide-phone`, `phone-only`, `wrap-phone` (a `no-wrap` row that wraps), `stack-phone` (two columns become one, the second child first). CSS that must beat Quasar's `!important` utilities (`.block`, `.hidden`, `.no-wrap`) goes in `@layer overrides{}` (also inside the media query). A new page is done when its `document.documentElement.scrollWidth` is 390 in a 390 px viewport (screenshot both widths; wide tables scroll inside their own box, never the page). Text fields are 16 px on phones so iPhones do not zoom into them. Buttons are 44 px tall on phones (36 on desktop). Tables keep their normal layout; `tables.phone_hide(columns, "since", ...)` leaves secondary columns out on phones (Devices, Transactions, guide history, service instances, inventory lists), cells are tighter and text wraps.
- Do not add numbered step markers, all-caps labels or decorative gradients.

## Working agreements

- **Do not change live controller state without being asked.** Reading is fine. Writing the candidate, pulling,
  opening devices, committing/pushing and running non-`get-` RPCs/CLI all need the user's go-ahead. If a test must
  write, restore the exact previous content and verify (compare JSON before/after).
- Verify UI changes with screenshots: headless Chrome via Playwright (`uv run --with playwright python ...`,
  `channel="chrome"`), not by reading code. A small fake RESTCONF server (FastAPI) is handy when the real controller
  is down; serve `/restconf/data/clixon-controller:devices`, `...:transactions`, the YANG library and the candidate
  services snapshot.
- The controller is shared with other people: candidate/transactions may change while you work, and unrelated
  transactions or `ssh-users` edits are not yours.
- Scratch files go to the session scratchpad, not the repo.

## Not done / ideas

- Authentication (basic or client certificate) towards the controller and for the UI itself.
- Config templates (`device-template-apply` type CONFIG, the `deploy-*` templates) are not exposed.
- Service forms don't offer device-group names for leafrefs (the lookup tree only has devices), so those are free
  text. `ClixonClient.device_groups()` already reads them (`devices?content=config&depth=3`); wire it into
  `_load_lookup` in `service_views.py`.
- A README for end users (the file is empty).

## Inventory (devices, groups, profiles, templates, RPC templates)
- `inventory_views.py`: list pages (`/groups`, `/profiles`, `/templates?tab=rpc`), shared YANG form at `/inventory/{kind}/form?key=|copy=`, `delete_flow`. Devices page has Add device + row menu Edit/Duplicate/Delete.
- Writes go to the candidate (`client.inventory_put/delete`); take effect via `client.local_commit()` (`ietf-netconf:commit`, nothing pushed to devices). Always confirm with `diff_datastores()` first.
- Never PUT an existing device (wipes mounted `config`): `client.device_update` PUTs/DELETEs one top-level setting at a time. Read device entries with `depth=3`.
- After a device commit the UI offers Open/Reconnect.
- Verified only against the fake controller; not yet against a live controller.

## Demo mode (`--demo`, see DEMO.md)

- The UI only talks RESTCONF, so demo mode swaps the transport: `ClixonClient(..., transport=ASGITransport(fake_app))`. No page code knows about it; keep it that way.
- The fake controller is a RESTCONF subset made to fit what `client.py` calls. A new client call needs a matching handler in `demo/controller.py` (and a test in `tests/test_demo.py`).
- Login ignores the credentials and signs in as `guest`; no admin account is seeded. Data is shared, in memory, reset every 30 min.
- `demo/yang/` = the controller's own YANG (Clixon + IETF, see `demo/NOTICE.md`) plus our own `demo-*` service modules. Do not add SUNET's or any vendor's proprietary YANG there. Third-party files only if their licence is verified (Apache-2.0 at repo root: OpenConfig, Arista, Juniper/yang, Clixon; but Juniper's per-file headers say "All rights reserved", so nothing from there is bundled). Cisco and Nokia are not Apache. SONiC was dropped on purpose: no Clixon support.
- Demo devices speak OpenConfig-shaped JSON (several top-level containers, no single root): `device_views` and `confview.outline` handle that. `demo/network_sources.py` replaces the Juniper map sources in demo mode; the RPC names it uses (`get-lldp-neighbors`, `get-isis-state`) exist only on the demo devices and are not verified against a real controller.
- `access.READ_OPERATIONS` has `get-schema`: without it a cold schema cache makes the startup preload fail with "You are not signed in".
