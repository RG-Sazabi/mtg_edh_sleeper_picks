# MTG EDH Sleeper Picks

A local Flask app for Commander deckbuilding. Search a commander (or partner
pairing), or paste an Archidekt deck URL, and get:

- **Slept On**: cards in the commander's colours that match what its decks
  over-use (Scryfall oracle tags, optionally card types) but that its players
  rarely run. Each card shows its **Fit** (how it compares with EDHRec's own
  list), honest EDHRec inclusion ("Not on EDHRec page" when there is no data),
  price and rarity. Filters: Pauper, price cap, underplayed threshold, cards per
  type, hide cards already in your deck.
- **EDHRec** and **Deck** tabs with the same Fit, and **Diagnostics** showing
  every feature weight; untick a feature to re-rank, or re-enable a
  non-functional tag (off by default).
- A **detail view** for any card (click it): large image, rules text, why it
  scored, "plays like" comparables, Scryfall and EDHRec links; arrow keys step
  through the grid.
- A **shortlist** tray: collect picks, see the total, copy them as a decklist
  (`1 Card Name` lines) for Archidekt or Moxfield. It is saved per commander
  and deck in your browser.

Scoring is a feature-lift model with a tag denylist, collapsing of duplicate
features, shrinkage and square-root length normalisation; every scoring change
is gated by a leave-one-out evaluation (`tools/eval_scoring.py`).

## Local Setup

```bash
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt     # macOS/Linux: .venv/bin/pip
```

## Run Locally

```bash
.venv\Scripts\python app.py                       # macOS/Linux: .venv/bin/python
```

Open http://localhost:5000. On first start the app downloads Scryfall's card
data (~87 MB) into `cache/` and refreshes it daily in the background; the footer
shows the date of the data in use. A commander page then needs one EDHRec
request plus local computation, and repeat visits are served from memory.

## Tests

```bash
.venv\Scripts\python -m pytest          # offline suite (~2 min)
.venv\Scripts\python -m pytest -m eval  # scoring gate on the real cache/ (~4 min)
.venv\Scripts\python -m pytest -m live  # canary against the real services
```
