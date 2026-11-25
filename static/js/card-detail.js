/*
 * Card detail view: STUB landed by WP-3, replaced wholesale by WP-5.
 *
 * Contract (PRD 5.7):
 *   - Every tile with an oracle id has a <button class="js-detail">; filters.js
 *     forwards a click anywhere else on the tile to that button, so binding a
 *     delegated click on `.js-detail` covers mouse, tap and keyboard.
 *   - Tile data: data-oracle-id, data-name, data-scryfall-uri, data-fit,
 *     data-fit-rank, data-score, data-contrib, data-price, data-in-deck.
 *   - Page data on <body>: data-commander-slug, data-deck-id, data-view-query.
 *     Current mute / allow lists are in the page URL (location.search).
 *   - `sleeper:panel-updated` on document (detail = {panel, root}) after every
 *     panel swap and once per panel on load.
 *   - window.SleeperUI.toast(message) shows the shared toast.
 *
 * Stub behaviour: open the card's Scryfall page in a new tab (non-destructive).
 */
(function () {
  'use strict';
  document.addEventListener('click', e => {
    const btn = e.target.closest('.js-detail');
    if (!btn) return;
    const card = btn.closest('.card-item');
    if (!card) return;
    const uri = card.dataset.scryfallUri;
    if (uri) {
      window.open(uri, '_blank', 'noopener');
    } else if (window.SleeperUI) {
      window.SleeperUI.toast('No details available for this card yet');
    }
  });
})();
