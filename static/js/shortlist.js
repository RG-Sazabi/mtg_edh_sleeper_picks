/*
 * Shortlist (Milestone 1, WP-6): collect picks per commander + deck and take
 * them to a deckbuilder as a plain decklist. Client only; no server state.
 *
 * Page contract (PRD 5.7, landed by WP-3):
 *   - Tiles: .card-item[data-oracle-id][data-name][data-price][data-fit]
 *     [data-scryfall-uri] with <button class="js-shortlist-toggle"
 *     aria-pressed>. The same card can be on the page several times (grids,
 *     tabs); every copy shows the same state.
 *   - `sleeper:panel-updated` on document (detail = {panel, root}) once per
 *     panel on load and after every panel swap: pressed state is re-applied.
 *   - <body data-commander-key> (one key per commander or partner pairing;
 *     falls back to data-commander-slug) and data-deck-id ("" = no deck).
 *   - window.SleeperUI = {toast, copyText} (filters.js).
 *
 * Storage: localStorage key
 *     "sleeper:shortlist:v1:<commander key>:<deck id or 'none'>"
 * holding {"v": 1, "items": [item, ...]} in the order added, where item is
 *     {"oracle_id": str|null, "name": str, "price_usd": number|null,
 *      "scryfall_uri": str|null, "fit_pct": number|null,
 *      "added_at": unix seconds, "cut": null}
 * `cut` is reserved for Milestone 2 ("this pick replaces <deck card>").
 * A card's identity is its oracle id, or "name:<name>" for the rare tile
 * without one (live-fallback cards).
 *
 * Every change is read-modify-write against storage and the `storage` event
 * re-reads the list, so two tabs on the same commander merge rather than
 * overwrite each other. If localStorage is missing, throws or is full, the
 * list lives in memory for this tab and the user is told once.
 *
 * Public API (for the card detail view and Milestone 2):
 *   window.SleeperShortlist = {
 *     has(id) -> bool               id = oracle id (or "name:<name>")
 *     items() -> item[]             a copy, in list order
 *     add(card) / remove(id)        card = .card-item element or
 *                                   {oracle_id, name, price_usd, scryfall_uri, fit_pct}
 *     toggle(card) -> bool          new membership
 *     clear() -> item[]             removes everything; undoClear() restores it
 *     undoClear() -> bool
 *     toDecklist(items?) -> string  pure: "1 Name" lines, "\n"-joined
 *     idOf(card) -> string
 *     key, persistent               storage key; false when memory-only
 *   }
 *   document event `sleeper:shortlist-changed`, detail =
 *     {reason: "add"|"remove"|"clear"|"undo"|"price"|"sync", items, key}
 */
(function () {
  'use strict';

  const body = document.body;
  const commanderKey = body && (body.dataset.commanderKey || body.dataset.commanderSlug);
  if (!commanderKey) return;  // not a commander page

  const VERSION = 1;
  const KEY = `sleeper:shortlist:v${VERSION}:${commanderKey}:${body.dataset.deckId || 'none'}`;
  const CHANGED_EVENT = 'sleeper:shortlist-changed';
  const PANEL_EVENT = 'sleeper:panel-updated';

  // ── Storage (localStorage, else memory for this tab) ──
  let storage = null;
  try {
    storage = window.localStorage;
    const probe = KEY + ':probe';
    storage.setItem(probe, '1');
    storage.removeItem(probe);
  } catch (e) {
    storage = null;
  }
  let memoryValue = null;  // serialized list while memory-only
  let warnedMemory = false;

  function say(message) {
    if (window.SleeperUI) window.SleeperUI.toast(message);
  }

  function warnMemoryOnce() {
    if (warnedMemory) return;
    warnedMemory = true;
    const msg = "This browser won't save the shortlist: it lasts until you close this tab";
    // SleeperUI exists once filters.js ran; it loads first, but stay safe.
    if (window.SleeperUI) say(msg);
    else document.addEventListener('DOMContentLoaded', () => say(msg));
  }
  if (!storage) warnMemoryOnce();

  function readRaw() {
    if (storage) {
      try { return storage.getItem(KEY); } catch (e) { /* fall through */ }
    }
    return memoryValue;
  }

  function writeRaw(text) {
    memoryValue = text;
    if (!storage) return;
    try {
      storage.setItem(KEY, text);
    } catch (e) {
      // Full or revoked: keep going in memory for the rest of the session.
      storage = null;
      warnMemoryOnce();
    }
  }

  function num(v) {
    if (v === null || v === undefined || v === '') return null;
    const n = Number(v);
    return Number.isFinite(n) ? n : null;
  }

  function cleanItem(raw) {
    if (!raw || typeof raw !== 'object' || typeof raw.name !== 'string' || !raw.name) return null;
    return {
      oracle_id: typeof raw.oracle_id === 'string' && raw.oracle_id ? raw.oracle_id : null,
      name: raw.name,
      price_usd: num(raw.price_usd),
      scryfall_uri: typeof raw.scryfall_uri === 'string' && raw.scryfall_uri ? raw.scryfall_uri : null,
      fit_pct: num(raw.fit_pct),
      added_at: num(raw.added_at) || Math.floor(Date.now() / 1000),
      cut: raw.cut === undefined ? null : raw.cut,
    };
  }

  // Parse a stored value; anything unreadable (corrupt JSON, unknown version)
  // reads as an empty list. Future versions migrate here.
  function parse(text) {
    if (!text) return [];
    let data;
    try { data = JSON.parse(text); } catch (e) { return []; }
    if (!data || data.v !== VERSION || !Array.isArray(data.items)) return [];
    const seen = new Set();
    const out = [];
    data.items.forEach(raw => {
      const item = cleanItem(raw);
      if (!item || seen.has(idOf(item))) return;
      seen.add(idOf(item));
      out.push(item);
    });
    return out;
  }

  let list = parse(readRaw());

  function save(items) {
    list = items;
    writeRaw(JSON.stringify({ v: VERSION, items }));
  }

  // ── Identity and tile data ──
  function idOf(card) {
    if (!card) return '';
    if (card.nodeType === 1) {
      return card.dataset.oracleId || (card.dataset.name ? 'name:' + card.dataset.name : '');
    }
    return card.oracle_id || (card.name ? 'name:' + card.name : '');
  }

  function itemFrom(card) {
    if (card && card.nodeType === 1) {
      const d = card.dataset;
      return cleanItem({
        oracle_id: d.oracleId, name: d.name, price_usd: d.price,
        scryfall_uri: d.scryfallUri, fit_pct: d.fit, cut: null,
        added_at: Math.floor(Date.now() / 1000),
      });
    }
    const item = cleanItem(Object.assign({}, card, { added_at: Math.floor(Date.now() / 1000) }));
    if (item && card && card.cut === undefined) item.cut = null;
    return item;
  }

  function has(id) { return list.some(it => idOf(it) === id); }

  function emit(reason) {
    renderAll();
    document.dispatchEvent(new CustomEvent(CHANGED_EVENT, {
      detail: { reason, items: items(), key: KEY },
    }));
  }

  function items() { return list.map(it => Object.assign({}, it)); }

  // Read-modify-write: start from what storage holds now (another tab may
  // have changed it), apply the change, write back.
  function mutate(reason, fn) {
    const current = parse(readRaw());
    const next = fn(current);
    if (next === null) { list = current; return false; }
    save(next);
    emit(reason);
    return true;
  }

  function add(card) {
    const item = itemFrom(card);
    if (!item) return false;
    const id = idOf(item);
    return mutate('add', cur => (cur.some(it => idOf(it) === id) ? null : cur.concat([item])));
  }

  function remove(id) {
    if (id && typeof id === 'object') id = idOf(id);
    return mutate('remove', cur => {
      const next = cur.filter(it => idOf(it) !== id);
      return next.length === cur.length ? null : next;
    });
  }

  function toggle(card) {
    const id = idOf(card);
    if (!id) return false;
    if (parse(readRaw()).some(it => idOf(it) === id)) {
      remove(id);
      return false;
    }
    add(card);
    return true;
  }

  let lastCleared = null;
  function clear() {
    const removed = parse(readRaw());
    if (!removed.length) return [];
    lastCleared = removed;
    save([]);
    emit('clear');
    return removed.map(it => Object.assign({}, it));
  }

  // Restore the last cleared list, keeping anything added since (after it).
  function undoClear() {
    if (!lastCleared) return false;
    const restored = lastCleared;
    lastCleared = null;
    return mutate('undo', cur => {
      const ids = new Set(restored.map(idOf));
      return restored.concat(cur.filter(it => !ids.has(idOf(it))));
    });
  }

  // Pure: one "1 Name" line per item, list order, no header, no trailing newline.
  // Full oracle names are kept (double-faced and split cards include " // "),
  // which is how Archidekt stores card names and what deckbuilders' text
  // importers resolve unambiguously.
  function toDecklist(source) {
    return (source || list).map(it => `1 ${it.name}`).join('\n');
  }

  // ── Tile buttons ──
  function setPressed(btn, on, name) {
    const want = on ? 'true' : 'false';
    if (btn.getAttribute('aria-pressed') === want) return;
    btn.setAttribute('aria-pressed', want);
    btn.setAttribute('aria-label', on ? `Remove ${name} from shortlist` : `Add ${name} to shortlist`);
    btn.title = on ? 'On your shortlist: click to remove' : 'Add to shortlist';
    btn.textContent = on ? '✓ Listed' : '+ List';
  }

  function applyPressed(root) {
    const ids = new Set(list.map(idOf));
    (root || document).querySelectorAll('.js-shortlist-toggle').forEach(btn => {
      const card = btn.closest('.card-item');
      if (!card) return;
      setPressed(btn, ids.has(idOf(card)), card.dataset.name || 'card');
    });
  }

  // Prices drift: the stored price is a snapshot. When a listed card is on the
  // page with a different price, keep the newer one (quietly).
  function refreshPrices(root) {
    const seen = new Map();
    (root || document).querySelectorAll('.card-item').forEach(card => {
      const id = idOf(card);
      if (id && !seen.has(id)) seen.set(id, num(card.dataset.price));
    });
    const stale = list.filter(it => seen.has(idOf(it)) && seen.get(idOf(it)) !== it.price_usd);
    if (!stale.length) return;
    mutate('price', cur => {
      let changed = false;
      const next = cur.map(it => {
        const id = idOf(it);
        if (!seen.has(id) || seen.get(id) === it.price_usd) return it;
        changed = true;
        return Object.assign({}, it, { price_usd: seen.get(id) });
      });
      return changed ? next : null;
    });
  }

  // Hook for the tray (task 2) to re-render alongside the tiles.
  const renderers = [];
  function renderAll() {
    applyPressed(document);
    renderers.forEach(fn => fn());
  }

  document.addEventListener('click', e => {
    const btn = e.target.closest('.js-shortlist-toggle');
    if (!btn) return;
    const card = btn.closest('.card-item');
    if (!card) return;
    toggle(card);
  });

  document.addEventListener(PANEL_EVENT, e => {
    const root = (e.detail && e.detail.root) || document;
    applyPressed(root);
    refreshPrices(root);
  });

  // Another tab changed this list: adopt it.
  window.addEventListener('storage', e => {
    if (e.key !== KEY && e.key !== null) return;
    const next = parse(readRaw());
    if (JSON.stringify(next) === JSON.stringify(list)) return;
    list = next;
    emit('sync');
  });

  window.SleeperShortlist = {
    has, add, remove, toggle, items, clear, undoClear, toDecklist, idOf,
    key: KEY,
    get persistent() { return storage !== null; },
  };

  applyPressed(document);
})();
