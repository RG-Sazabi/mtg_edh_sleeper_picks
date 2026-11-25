# Plan: M1 WP-6 — Shortlist tray and export

Source: `.agents/PRDs/prd-m1-trustworthy-picks.md`, "WP-6 — Shortlist tray and export",
sections 5.7, 5.8, 8 and 10.0. Branch `m1/wp6-shortlist` (from `m1/trustworthy-picks`:
WP-0, WP-1, WP-2a, WP-3). Client only: no route, template or server change.

Files owned: `static/js/shortlist.js`, `static/css/shortlist.css`,
`tests/test_shortlist_assets.py`, this plan. Everything else is read-only (WP-4 and WP-5
run in parallel and edit templates, `filters.js`, `style.css`, `card-detail.*`).

## Contract used (landed by WP-3)

- Tile: `.card-item[data-oracle-id][data-name][data-price][data-fit][data-scryfall-uri]`
  with `button.js-shortlist-toggle[aria-pressed]` (text "+ List") and `.js-detail`.
- `<body data-commander-slug data-deck-id>`; `data-commander-key` arrives from a parallel
  package (one key per commander / pairing) and is preferred when present.
- `sleeper:panel-updated` on `document` (`detail = {panel, root}`) once per panel on load
  and after every swap. `window.SleeperUI = {toast, copyText}`.
- Existing z-order: autocomplete 50, `#copy-toast` 100, score tooltip 200. The tray sits
  at 90 so a detail modal (WP-5, expected far above 200) always covers it.

## Storage

- Key `sleeper:shortlist:v1:<commander key>:<deck id or "none">`.
- Value `{"v": 1, "items": [item, ...]}`; item
  `{"oracle_id", "name", "price_usd", "scryfall_uri", "fit_pct", "added_at", "cut": null}`.
  Identity = `oracle_id`, or `"name:" + name` for live-fallback tiles without one.
- Every mutation is read-modify-write against storage, and the `storage` event re-reads
  the list, so two tabs on one commander merge instead of overwriting.
- `localStorage` missing / throwing / full -> in-memory list for the session, one notice.
- Corrupt JSON or an unknown version -> start empty, no error; not overwritten until the
  user changes the list.

## Task 1 — store, tile toggle, public API (one commit)

`shortlist.js`: storage layer, delegated click on `.js-shortlist-toggle`, pressed state
(aria-pressed, aria-label, title, visible text "✓ Listed") on every copy of the card,
re-applied on `sleeper:panel-updated` and on `storage`; price drift (stored price updated
quietly from a tile's `data-price`); `window.SleeperShortlist = {has, add, remove, toggle,
items, clear, undoClear, toDecklist, key, persistent}` and `sleeper:shortlist-changed`.

## Task 2 — tray, export, clear + undo (one commit)

Tray built by the script (fixed, bottom-right, z-index 90): collapsed button with count and
total ("$12.40 + 2 unpriced"); expands to the list (name links to the tile's detail view
when the tile is on the page, else Scryfall; price; remove), "Copy as decklist", "Clear
list" (clears at once, Undo offered in the tray for 10 s). Empty state: one line. The page
gets bottom padding so the last row and footer can scroll clear of the collapsed tray; the
padding is added before first paint and the tray is `position: fixed`, so nothing shifts.
Esc collapses. Works at 700 px wide and 600 px tall (panel height capped, list scrolls).

Decklist: one `1 <full name>` line per item in list order, `\n`-joined, no header, no
trailing newline. DFC names: see the report (Archidekt's own oracle names keep ` // `).

## Task 3 — asset test (one commit)

`tests/test_shortlist_assets.py`: the commander page links `css/shortlist.css` and
`js/shortlist.js`; every tile on the page and in a panel fragment has
`.js-shortlist-toggle[aria-pressed]` plus the data attributes the script reads; body hooks;
`filters.js` still dispatches `sleeper:panel-updated` and defines `SleeperUI`.

## Verification (every commit)

`flake8 .`, `pytest` (venv interpreter, worktree cwd). Browser before behavioural commits:
app on port 5006, Playwright + system Edge (scratch venv), scripts and screenshots under
`scratchpad/wp6/`. Final matrix: Atraxa, The Ur-Dragon, Thrasios + Tymna, with and without
`?deck=1727139` (see the task brief for the full list).
