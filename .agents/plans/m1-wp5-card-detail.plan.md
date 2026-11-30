# Plan: M1 WP-5 — Card detail and "plays like"

Source: `.agents/PRDs/prd-m1-trustworthy-picks.md`, "WP-5 — Card detail and 'plays like'",
sections 5.7, 8 and 10.0. Branch `m1/wp5-card-detail` (from `m1/trustworthy-picks`:
WP-0, WP-1, WP-2a, WP-3). Runs in parallel with WP-2b (scoring), WP-4 (honest numbers)
and WP-6 (shortlist), so only these files change: `app.py` (one route + imports),
`services/card_detail.py`, `templates/_card_detail.html`, `static/js/card-detail.js`,
`static/css/card-detail.css`, `tests/test_card_detail.py`, this plan.

Baseline: `pytest` 686 passed / 7 deselected (~56 s), flake8 clean.

## Design

- **Route** `GET /commander/<slug>/card/<oracle_id>`: the panel endpoint's view params
  (`tag`, `budget`, `bracket`, `level`, `include_types`, `deck`) and selection params
  (only `mute` / `allow` matter; others are parsed and clamped like the panels).
  `pipeline.resolve(view, sel)` (cached pages + pool) then
  `card_detail.build_detail(resolved, oracle_id)`. 200 fragment; unknown card -> 404 error
  fragment; `ViewError` -> its status (404 / 502). `Cache-Control: no-store`, `data-ms`.
- **Card dict** is built the way a Slept On tile's is (bulk record ->
  `scryfall._details_from_record`, inclusion joined from `resolved.incl_index`, scored by
  `resolved.score_display_card` on the pool's model under the effective inactive set), so
  the total, Fit and contributors equal the tile's on every tab. Works for cards outside
  the colour pool too (Fit is still against the pool).
- **Breakdown**: every weighted feature the card carries (`model.canonical(raw)`), active
  ones first by |weight| (same order as the tile tooltip), then inactive ones, each with
  weight, sign, state (`active` / `muted` / `off by default`), Diagnostics deny category
  when the stats row has one (WP-2b), and `bulk.tag_description` for otags. Total =
  `model.score_features(...)` (so a WP-2b normalisation is respected; the template notes
  when the total differs from the plain sum). Unweighted features listed separately.
- **comparables(card_feats, reference_cards, model, inactive, n=3, exclude=())**: pure;
  similarity = sum of positive active weights shared; ties -> higher inclusion, then name;
  never the card itself; empty when nothing is shared. M1 passes `resolved.edhrec_cards`.
- **Faces**: rules text split on the `\n//\n` line, names / costs / type lines on ` // `.
  Back image for `transform` / `modal_dfc` / `battle` / `reversible_card` derived from the
  Scryfall image URL (`/front/` -> `/back/`); other multi-face layouts are one image.
- **Links**: `scryfall_uri`; EDHRec card page `https://edhrec.com/cards/<slugify(name)>`
  (verified: equals the cardview `url` for all 1,238 cardviews in the fixtures, so the
  cardview url is not needed); commander page. New tab, `rel="noopener"`.
- **Modal** (`card-detail.js` creates it): native `<dialog>` + `showModal()` (inert page),
  own Tab trap, Escape / close button / backdrop click, focus back to the tile; loading
  state; error with Retry; AbortController + sequence guard; Prev / Next (buttons and
  arrow keys) across the origin tile's grid; comparables open their own detail in place;
  "Copy name" / "Add to shortlist" click the tile's own buttons.

## Tasks (one commit each)

1. `services/card_detail.py` + pure tests (breakdown, comparables: ordering, ties, mutes,
   empty case, never self, faces, back image, links).
2. Route + `templates/_card_detail.html` + route tests (200 sections, mutes honoured,
   totals equal tile scores, 404s, clamped params, DFC rules text).
3. `card-detail.js` + `card-detail.css`; browser verification with Playwright + Edge on
   real data (Atraxa, The Ur-Dragon, Thrasios + Tymna `?deck=1727139`).
