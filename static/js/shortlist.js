/*
 * Shortlist tray: STUB landed by WP-3, replaced wholesale by WP-6.
 *
 * Contract (PRD 5.7):
 *   - Every tile has <button class="js-shortlist-toggle" aria-pressed="false">;
 *     bind a delegated click on document. Reflect membership by setting
 *     aria-pressed (and the label) on every tile for that card.
 *   - Re-apply membership after each panel swap: listen for
 *     `sleeper:panel-updated` on document (detail = {panel, root}); it also fires
 *     once per panel on load. Register listeners at script top level.
 *   - Tile data: data-oracle-id, data-name, data-price ("" when unknown),
 *     data-fit. Page data on <body>: data-commander-slug, data-deck-id.
 *   - window.SleeperUI = {toast(message), copyText(text)} for confirmation and
 *     "Copy as decklist".
 *
 * Stub behaviour: say the feature is coming; never changes state.
 */
(function () {
  'use strict';
  document.addEventListener('click', e => {
    if (!e.target.closest('.js-shortlist-toggle')) return;
    if (window.SleeperUI) window.SleeperUI.toast('The shortlist is coming in the next update');
  });
})();
