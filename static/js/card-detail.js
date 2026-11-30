/*
 * Card detail overlay (Milestone 1, WP-5).
 *
 * Opens from any tile's `.js-detail` button (filters.js forwards a click
 * anywhere else on a tile to it) and shows the server-rendered fragment
 *   GET /commander/<slug>/card/<oracle_id>?<view query>&mute=..&allow=..
 * built by services/card_detail.py. The page's view query (body
 * data-view-query) and the current mute / allow lists (page URL) are sent, so
 * the breakdown matches the tile that was clicked.
 *
 * Behaviour:
 *   - A native <dialog> opened with showModal() (the page behind is inert),
 *     created here once; focus moves to the close button, Tab / Shift+Tab are
 *     trapped inside, Escape, the close button and a click on the backdrop
 *     dismiss it, and focus returns to the tile's Details button.
 *   - Loading state while the fragment is fetched; a readable error with Retry
 *     (and a Scryfall link) when it fails; every request aborts the previous
 *     one and a sequence number makes sure a stale response never lands.
 *   - Previous / Next (toolbar buttons, Left / Right arrow keys) walk the tiles
 *     of the grid the card was opened from. A "Plays like" name opens that
 *     card's detail in place.
 *   - "Copy name" and "Add to shortlist" trigger the tile's own `.js-copy-name`
 *     and `.js-shortlist-toggle` buttons, so their behaviour lives in one place
 *     (filters.js / shortlist.js); a card with no tile on the page is listed
 *     through window.SleeperShortlist. The button mirrors the shortlist on
 *     every `sleeper:shortlist-changed`.
 */
(function () {
  'use strict';

  const FOCUSABLE = [
    'a[href]', 'button:not([disabled])', 'input:not([disabled])', 'select:not([disabled])',
    'textarea:not([disabled])', 'summary', '[tabindex]:not([tabindex="-1"])',
  ].join(',');

  let dialog = null;
  let content = null;
  let prevBtn = null;
  let nextBtn = null;
  let closeBtn = null;
  let positionEl = null;

  let navTile = null;      // the tile prev / next walk from; focus returns to it
  let grid = null;         // that tile's grid
  let current = null;      // {id, name, scryfall} of the card on screen
  let seq = 0;
  let ctrl = null;

  function escapeHtml(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, c => ({
      '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
    }[c]));
  }

  // ── Dialog shell (created once, on first open) ──
  function ensureDialog() {
    if (dialog) return;
    dialog = document.createElement('dialog');
    dialog.className = 'cd-dialog';
    dialog.setAttribute('aria-labelledby', 'cd-title');
    dialog.innerHTML =
      '<div class="cd-shell">' +
        '<div class="cd-toolbar">' +
          '<button type="button" class="cd-tool js-cd-prev" aria-label="Previous card" title="Previous card (Left arrow)">&lsaquo; Prev</button>' +
          '<button type="button" class="cd-tool js-cd-next" aria-label="Next card" title="Next card (Right arrow)">Next &rsaquo;</button>' +
          '<span class="cd-position" aria-live="polite"></span>' +
          '<button type="button" class="cd-tool cd-close js-cd-close" aria-label="Close card details" title="Close (Esc)">&times; Close</button>' +
        '</div>' +
        '<div class="cd-content" aria-live="polite" aria-busy="false"></div>' +
      '</div>';
    document.body.appendChild(dialog);
    content = dialog.querySelector('.cd-content');
    prevBtn = dialog.querySelector('.js-cd-prev');
    nextBtn = dialog.querySelector('.js-cd-next');
    closeBtn = dialog.querySelector('.js-cd-close');
    positionEl = dialog.querySelector('.cd-position');

    closeBtn.addEventListener('click', closeDialog);
    prevBtn.addEventListener('click', () => step(-1));
    nextBtn.addEventListener('click', () => step(1));
    // Escape: the browser fires `cancel`; close our way so focus is restored.
    dialog.addEventListener('cancel', e => { e.preventDefault(); closeDialog(); });
    // A click on the backdrop targets the <dialog> itself (the shell fills it).
    dialog.addEventListener('click', e => { if (e.target === dialog) closeDialog(); });
    dialog.addEventListener('keydown', onKeydown);
    dialog.addEventListener('click', onContentClick);
  }

  function isOpen() { return !!(dialog && dialog.open); }

  // ── Open / close ──
  function openFromTile(tile) {
    const id = tile.dataset.oracleId;
    if (!id) return;
    ensureDialog();
    navTile = tile;
    grid = tile.closest('.card-grid');
    load({ id, name: tile.dataset.name || '', scryfall: tile.dataset.scryfallUri || '' });
    if (!dialog.open) {
      dialog.showModal();
      document.documentElement.classList.add('cd-open');
      closeBtn.focus();
    }
  }

  function closeDialog() {
    if (!dialog) return;
    seq++;
    if (ctrl) ctrl.abort();
    ctrl = null;
    if (dialog.open) dialog.close();
    document.documentElement.classList.remove('cd-open');
    const tile = liveTile(navTile, current && current.id);
    const target = tile && (tile.querySelector('.js-detail') || tile);
    if (target && typeof target.focus === 'function') target.focus();
  }

  // The tile itself if it is still on the page, else any tile for the card
  // (a panel refresh replaces tile elements).
  function liveTile(tile, id) {
    if (tile && tile.isConnected) return tile;
    const oid = id || (tile && tile.dataset.oracleId);
    if (!oid) return null;
    return document.querySelector(`.card-item[data-oracle-id="${CSS.escape(oid)}"]`);
  }

  // ── Fetching ──
  function detailUrl(id) {
    const body = document.body;
    const slug = encodeURIComponent(body.dataset.commanderSlug || '');
    const q = new URLSearchParams(body.dataset.viewQuery || '');
    const page = new URLSearchParams(window.location.search);
    ['mute', 'allow'].forEach(k => { if (page.get(k)) q.set(k, page.get(k)); });
    const qs = q.toString();
    return `/commander/${slug}/card/${encodeURIComponent(id)}${qs ? '?' + qs : ''}`;
  }

  async function load(card) {
    current = card;
    const mySeq = ++seq;
    if (ctrl) ctrl.abort();
    const myCtrl = new AbortController();
    ctrl = myCtrl;
    const hadFocus = content.contains(document.activeElement);
    content.setAttribute('aria-busy', 'true');
    content.innerHTML =
      '<div class="cd-loading">' +
        `<h2 id="cd-title" tabindex="-1">${escapeHtml(card.name || 'Card details')}</h2>` +
        '<p><span class="spinner" aria-hidden="true"></span> Loading card details…</p>' +
      '</div>';
    updateNav();
    if (hadFocus) focusTitle();
    let resp;
    let text;
    try {
      resp = await fetch(detailUrl(card.id), {
        signal: myCtrl.signal,
        headers: { Accept: 'text/html' },
        credentials: 'same-origin',
      });
      text = await resp.text();
    } catch (err) {
      if (err && err.name === 'AbortError') return;  // superseded or closed
      if (mySeq !== seq) return;
      showError(card, "The Sleeper Picks server didn't respond. Is it still running?");
      return;
    }
    if (mySeq !== seq) return;  // a newer request owns the dialog
    ctrl = null;
    const tpl = document.createElement('template');
    tpl.innerHTML = text.trim();
    const frag = tpl.content.querySelector('.cd-fragment');
    if (!resp.ok || !frag || frag.dataset.error) {
      const msg = frag && frag.dataset.error
        ? frag.dataset.error
        : `The server answered with status ${resp.status}.`;
      showError(card, msg);
      return;
    }
    const focusLost = content.contains(document.activeElement);
    content.replaceChildren(frag);
    content.setAttribute('aria-busy', 'false');
    const title = content.querySelector('#cd-title');
    if (title) title.setAttribute('tabindex', '-1');
    syncActions();
    updateNav();
    if (focusLost || !dialog.contains(document.activeElement)) focusTitle();
  }

  function showError(card, message) {
    content.setAttribute('aria-busy', 'false');
    const link = card.scryfall
      ? ` <a class="cd-link" href="${escapeHtml(card.scryfall)}" target="_blank" rel="noopener">Open on Scryfall</a>`
      : '';
    content.innerHTML =
      '<div class="cd-error" role="alert">' +
        `<h2 id="cd-title" tabindex="-1">Couldn't load details for ${escapeHtml(card.name || 'this card')}</h2>` +
        `<p>${escapeHtml(message)}</p>` +
        `<p><button type="button" class="cd-btn js-cd-retry">Retry</button>${link}</p>` +
      '</div>';
    updateNav();
    if (!dialog.contains(document.activeElement)) focusTitle();
  }

  function focusTitle() {
    const title = content.querySelector('#cd-title');
    if (title) title.focus({ preventScroll: true });
    dialog.scrollTop = 0;
  }

  // ── Previous / next within the grid ──
  function gridTiles() {
    if (!grid || !grid.isConnected) return [];
    return Array.from(grid.querySelectorAll('.card-item')).filter(t => t.querySelector('.js-detail'));
  }

  function updateNav() {
    const tiles = gridTiles();
    const i = navTile ? tiles.indexOf(navTile) : -1;
    prevBtn.disabled = i <= 0;
    nextBtn.disabled = i < 0 || i >= tiles.length - 1;
    // The position is only shown while the card on screen is that tile (not
    // after opening a "Plays like" card; prev / next still walk the grid).
    const onTile = i >= 0 && current && navTile.dataset.oracleId === current.id;
    positionEl.textContent = onTile ? `${i + 1} of ${tiles.length}` : '';
  }

  function step(delta) {
    const tiles = gridTiles();
    const i = navTile ? tiles.indexOf(navTile) : -1;
    const next = i >= 0 ? tiles[i + delta] : null;
    if (!next) return;
    navTile = next;
    load({ id: next.dataset.oracleId, name: next.dataset.name || '', scryfall: next.dataset.scryfallUri || '' });
  }

  // ── Keyboard: focus trap, arrows ──
  function onKeydown(e) {
    if (e.key === 'Tab') {
      const items = Array.from(dialog.querySelectorAll(FOCUSABLE))
        .filter(el => !el.closest('[hidden]') && el.getClientRects().length);
      if (!items.length) { e.preventDefault(); return; }
      const first = items[0];
      const last = items[items.length - 1];
      const active = document.activeElement;
      if (e.shiftKey && (active === first || !dialog.contains(active) || active === dialog.querySelector('#cd-title'))) {
        e.preventDefault();
        last.focus();
      } else if (!e.shiftKey && (active === last || !dialog.contains(active))) {
        e.preventDefault();
        first.focus();
      }
      return;
    }
    if ((e.key === 'ArrowLeft' || e.key === 'ArrowRight') && !e.altKey && !e.ctrlKey && !e.metaKey) {
      if (e.target.closest('input, textarea, select')) return;
      e.preventDefault();
      step(e.key === 'ArrowLeft' ? -1 : 1);
    }
  }

  // ── Buttons inside the fragment ──
  function clickTileButton(selector) {
    const tile = liveTile(navTile && navTile.dataset.oracleId === current.id ? navTile : null, current.id);
    const btn = tile && tile.querySelector(selector);
    if (!btn) return null;
    // dispatchEvent rather than click(): the page behind a modal dialog is inert.
    btn.dispatchEvent(new MouseEvent('click', { bubbles: true, cancelable: true, view: window }));
    return btn;
  }

  function flash(btn, text) {
    const original = btn.dataset.label || btn.textContent;
    btn.dataset.label = original;
    btn.textContent = text;
    clearTimeout(btn._cdTimer);
    btn._cdTimer = setTimeout(() => { btn.textContent = original; }, 1200);
  }

  // The card on screen as a shortlist item (from the fragment's data-*), so a
  // card that has no tile on the page (a "Plays like" card) can be listed too.
  function shortlistCard() {
    const frag = content && content.querySelector('.cd-fragment[data-oracle-id]');
    if (!frag) return null;
    const d = frag.dataset;
    return {
      oracle_id: d.oracleId, name: d.name, price_usd: d.price,
      scryfall_uri: d.scryfallUri, fit_pct: d.fit,
    };
  }

  function syncActions() {
    if (!content) return;
    const shortlist = content.querySelector('.js-cd-shortlist');
    if (!shortlist) return;
    const api = window.SleeperShortlist;
    const card = shortlistCard();
    let pressed;
    if (api && card) {
      pressed = api.has(api.idOf(card));
    } else {
      const tile = current && liveTile(null, current.id);
      const tileBtn = tile && tile.querySelector('.js-shortlist-toggle');
      if (!tileBtn) {
        shortlist.disabled = true;
        shortlist.title = 'This card is not shown in a list on this page';
        return;
      }
      pressed = tileBtn.getAttribute('aria-pressed') === 'true';
    }
    shortlist.disabled = false;
    shortlist.removeAttribute('title');
    shortlist.setAttribute('aria-pressed', pressed ? 'true' : 'false');
    shortlist.textContent = pressed ? 'Remove from shortlist' : 'Add to shortlist';
  }

  function onContentClick(e) {
    const t = e.target;
    if (t.closest('.js-cd-copy')) {
      const btn = t.closest('.js-cd-copy');
      if (!clickTileButton('.js-copy-name') && window.SleeperUI && current) {
        window.SleeperUI.copyText(current.name);
      }
      flash(btn, 'Copied');
      return;
    }
    if (t.closest('.js-cd-shortlist')) {
      // The tile's own button when the card has one (same announcement as a
      // tile click), else the shortlist API directly; the shortlist's change
      // event re-syncs this button either way.
      if (!clickTileButton('.js-shortlist-toggle')) {
        const api = window.SleeperShortlist;
        const card = shortlistCard();
        if (api && card) api.toggle(card);
      }
      setTimeout(syncActions, 0);
      return;
    }
    if (t.closest('.js-cd-flip')) {
      const btn = t.closest('.js-cd-flip');
      const showBack = btn.getAttribute('aria-pressed') !== 'true';
      content.querySelectorAll('.cd-image[data-face]').forEach(img => {
        img.hidden = (img.dataset.face === 'back') !== showBack;
      });
      btn.setAttribute('aria-pressed', showBack ? 'true' : 'false');
      btn.textContent = showBack ? 'Show front face' : 'Show back face';
      return;
    }
    if (t.closest('.js-cd-retry')) {
      if (current) load(current);
      return;
    }
    const open = t.closest('.js-cd-open[data-oracle-id]');
    if (open) {
      const tile = liveTile(null, open.dataset.oracleId);
      load({
        id: open.dataset.oracleId,
        name: open.dataset.name || '',
        scryfall: tile ? tile.dataset.scryfallUri || '' : '',
      });
    }
  }

  // ── Entry point: every tile's Details button (delegated) ──
  document.addEventListener('click', e => {
    const btn = e.target.closest('.js-detail');
    if (!btn || (dialog && dialog.contains(btn))) return;
    const tile = btn.closest('.card-item');
    if (!tile) return;
    e.preventDefault();
    openFromTile(tile);
  });

  // A panel swap while the dialog is open (e.g. a shortlist change elsewhere)
  // can detach the grid: keep the navigation honest.
  document.addEventListener('sleeper:panel-updated', () => {
    if (!isOpen()) return;
    if (navTile && !navTile.isConnected) {
      const fresh = liveTile(navTile, current && current.id);
      navTile = fresh;
      grid = fresh ? fresh.closest('.card-grid') : null;
    }
    updateNav();
    syncActions();
  });

  // The shortlist changed (tile, tray, another browser tab): mirror it.
  document.addEventListener('sleeper:shortlist-changed', () => {
    if (isOpen()) syncActions();
  });
})();
