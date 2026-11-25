/*
 * Commander page controller (Milestone 1, WP-3).
 *
 * The server owns selection: scoring, ranking and every filter run in
 * services/pipeline.py + services/selection.py. This file only
 *   - reads the controls and builds the selection query,
 *   - fetches server-filtered panel fragments
 *     (GET /commander/<slug>/panel/<slept-on|edhrec|deck>) and swaps them in,
 *     with a 150 ms debounce, abort of in-flight requests and a stale-response guard,
 *   - keeps the state in the URL (history.replaceState) and remembers the filters
 *     in the `sleeper_prefs` cookie (read by the server on the next page),
 *   - handles tabs, the card tooltip (content from server-rendered markup: the
 *     stat lines' data-tip and the tile's data-contrib; no number is computed here),
 *     the Diagnostics checkboxes (sent as mute / allow), and the copy-name toast.
 *
 * Contract for card-detail.js / shortlist.js (PRD 5.7): bind by event delegation
 * on document, and to the `sleeper:panel-updated` event, dispatched on document
 * with detail = {panel, root} once per panel on load and after every swap.
 * Register listeners at script top level (all three scripts load at the end of
 * <body>, before DOMContentLoaded). window.SleeperUI = {toast, copyText}.
 */
(function () {
  'use strict';

  const PANEL_EVENT = 'sleeper:panel-updated';
  const DEBOUNCE_MS = 150;
  const PREFS_COOKIE = 'sleeper_prefs';
  const PREFS_MAX_AGE = 60 * 60 * 24 * 365;
  const TAB_KEY = 'activeTab';
  const SCROLL_KEY = 'sleptOnScrollY';
  // Selection params each panel's output depends on (PRD 5.4: EDHRec applies
  // Pauper + price only; the Deck tab applies no filter; mutes move every score).
  const PANEL_DEPS = {
    'slept-on': ['n', 'price_max', 'pauper', 'incl_cap', 'hide_in_deck', 'mute', 'allow'],
    edhrec: ['price_max', 'pauper', 'mute', 'allow'],
    deck: ['mute', 'allow'],
  };
  const FILTER_KEYS = ['n', 'price_max', 'pauper', 'incl_cap', 'hide_in_deck'];
  // Feature-id lists are dropped on a reload that changes the feature set.
  const RESETS_MUTES = new Set(['level', 'include_types']);

  // ── Shared UI helpers (also used by card-detail.js and shortlist.js) ──
  let toastTimer = null;
  function toast(message) {
    const el = document.getElementById('copy-toast');
    if (!el) return;
    el.textContent = message;
    el.classList.add('show');
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => el.classList.remove('show'), 1400);
  }

  async function copyText(text) {
    try {
      await navigator.clipboard.writeText(text);
    } catch (e) {
      // Fallback for non-secure contexts / older browsers.
      const ta = document.createElement('textarea');
      ta.value = text;
      ta.style.position = 'fixed';
      ta.style.opacity = '0';
      document.body.appendChild(ta);
      ta.select();
      try { document.execCommand('copy'); } catch (_) { /* give up silently */ }
      document.body.removeChild(ta);
    }
  }

  window.SleeperUI = { toast, copyText };

  document.addEventListener('DOMContentLoaded', init);

  function init() {
    const body = document.body;
    const nSlider = document.getElementById('n-slider');
    if (!nSlider || !body.dataset.commanderSlug) return;  // not the commander page

    const nLabel = document.getElementById('n-label');
    const inclSlider = document.getElementById('inclusion-cap');
    const inclLabel = document.getElementById('inclusion-label');
    const priceInput = document.getElementById('price-cap');
    const pauperToggle = document.getElementById('pauper-toggle');
    const hideInDeckToggle = document.getElementById('hide-in-deck-toggle');
    const featureToggles = Array.from(document.querySelectorAll('.feature-toggle'));

    // Mutes / allows start from the URL (the server rendered the Diagnostics
    // checkboxes from the same lists). Ids this model doesn't weight are kept,
    // so a mute survives a theme that lacks the feature and applies again when
    // the user switches back; the server ignores unknown ids.
    const urlParams = new URLSearchParams(window.location.search);
    const idList = name => (urlParams.get(name) || '').split(',').map(s => s.trim()).filter(Boolean);
    const mute = new Set(idList('mute'));
    const allow = new Set(idList('allow'));

    // ── State -> query ──
    function params() {
      const p = {
        n: String(parseInt(nSlider.value, 10) || 50),
        price_max: priceInput.value.trim(),
        pauper: pauperToggle.checked ? '1' : '0',
        incl_cap: String(parseInt(inclSlider.value, 10) || 0),
        mute: Array.from(mute).sort().join(','),
        allow: Array.from(allow).sort().join(','),
      };
      if (hideInDeckToggle) p.hide_in_deck = hideInDeckToggle.checked ? '1' : '0';
      return p;
    }

    function queryFor(keys, p) {
      const q = new URLSearchParams();
      keys.forEach(k => {
        if (!(k in p)) return;
        if ((k === 'mute' || k === 'allow') && !p[k]) return;
        q.set(k, p[k]);
      });
      return q.toString();
    }

    function depsKey(panel, p) { return queryFor(PANEL_DEPS[panel], p || params()); }

    function panelUrl(panel, p) {
      const view = body.dataset.viewQuery || '';
      const sel = queryFor(PANEL_DEPS['slept-on'], p);
      const slug = encodeURIComponent(body.dataset.commanderSlug);
      return `/commander/${slug}/panel/${panel}?${view}${view && sel ? '&' : ''}${sel}`;
    }

    // What each panel's current DOM was rendered with: the page's first paint
    // renders every panel under the full selection (the EDHRec tab with Pauper
    // + price applied, as its fragment would), so nothing is stale on load.
    const initial = params();
    const applied = {
      'slept-on': depsKey('slept-on', initial),
      edhrec: depsKey('edhrec', initial),
      deck: depsKey('deck', initial),
    };
    const seqs = { 'slept-on': 0, edhrec: 0, deck: 0 };
    const controllers = {};
    const inflight = {};

    // ── URL + cookie ──
    function syncUrl() {
      const p = params();
      const url = new URL(window.location.href);
      FILTER_KEYS.concat(['mute', 'allow']).forEach(k => url.searchParams.delete(k));
      url.searchParams.delete('refresh');
      new URLSearchParams(queryFor(FILTER_KEYS.concat(['mute', 'allow']), p))
        .forEach((v, k) => url.searchParams.set(k, v));
      if (url.toString() !== window.location.href) {
        history.replaceState(history.state, '', url.toString());
      }
      return p;
    }

    function writePrefsCookie(p) {
      const value = encodeURIComponent(queryFor(FILTER_KEYS, p));
      document.cookie = `${PREFS_COOKIE}=${value}; Path=/; Max-Age=${PREFS_MAX_AGE}; SameSite=Lax`;
    }

    // ── Panel refresh ──
    function sectionOf(panel) {
      return document.querySelector(`[data-panel-section="${panel}"]`);
    }

    function setStatus(section, html, kind) {
      const status = section.querySelector('.panel-status');
      if (!status) return;
      status.className = 'panel-status' + (kind ? ' ' + kind : '');
      status.innerHTML = html;
      status.hidden = !html;
    }

    function escapeHtml(s) {
      return String(s).replace(/[&<>"']/g, c => ({
        '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
      }[c]));
    }

    function setBusy(section, busy) {
      section.classList.toggle('is-loading', busy);
      section.setAttribute('aria-busy', busy ? 'true' : 'false');
      if (busy) setStatus(section, '<span class="spinner" aria-hidden="true"></span> Updating…', 'loading');
    }

    function showError(section, panel, message) {
      setBusy(section, false);
      setStatus(
        section,
        `<strong>Couldn't update this list.</strong> ${escapeHtml(message)} ` +
        `<button type="button" class="retry-btn" data-retry="${panel}">Retry</button>`,
        'error'
      );
    }

    async function refresh(panel, force) {
      const section = sectionOf(panel);
      if (!section) return;
      const p = params();
      const key = depsKey(panel, p);
      if (!force && controllers[panel] && inflight[panel] === key) return;  // already on its way
      if (!force && key === applied[panel]) {
        // Back to what is on screen: cancel any request for another state.
        if (controllers[panel]) controllers[panel].abort();
        controllers[panel] = null;
        seqs[panel]++;
        setBusy(section, false);
        setStatus(section, '', '');
        return;
      }
      const seq = ++seqs[panel];
      if (controllers[panel]) controllers[panel].abort();
      const ctrl = new AbortController();
      controllers[panel] = ctrl;
      inflight[panel] = key;
      setBusy(section, true);
      let resp;
      let text;
      try {
        resp = await fetch(panelUrl(panel, p), {
          signal: ctrl.signal,
          headers: { Accept: 'text/html' },
          credentials: 'same-origin',
        });
        text = await resp.text();
      } catch (err) {
        if (err && err.name === 'AbortError') return;  // superseded by a newer request
        if (seq !== seqs[panel]) return;
        controllers[panel] = null;
        showError(section, panel, "The Sleeper Picks server didn't respond. Is it still running?");
        return;
      }
      if (seq !== seqs[panel]) return;  // a newer request owns this panel
      controllers[panel] = null;
      const tpl = document.createElement('template');
      tpl.innerHTML = text.trim();
      const fresh = tpl.content.querySelector('.panel-body');
      if (!resp.ok || !fresh || fresh.dataset.error) {
        const msg = fresh && fresh.dataset.error
          ? fresh.dataset.error
          : `The server answered with status ${resp.status}.`;
        showError(section, panel, msg);
        return;
      }
      const old = section.querySelector('.panel-body');
      const y = window.scrollY;
      hideTip();
      old.replaceWith(fresh);
      if (window.scrollY !== y) window.scrollTo(0, y);
      applied[panel] = key;
      setBusy(section, false);
      setStatus(section, '', '');
      dispatchUpdated(panel, fresh);
    }

    function dispatchUpdated(panel, root) {
      document.dispatchEvent(new CustomEvent(PANEL_EVENT, { detail: { panel, root } }));
    }

    function activePanel() {
      const active = document.querySelector('.tab-panel.active');
      return active ? active.dataset.panelSection : null;
    }

    // Slept On refreshes at once; EDHRec and Deck when shown (or now, if shown).
    function refreshVisible() {
      refresh('slept-on');
      const panel = activePanel();
      if (panel && panel !== 'slept-on') refresh(panel);
    }

    let debounceTimer = null;
    function scheduleRefresh() {
      clearTimeout(debounceTimer);
      debounceTimer = setTimeout(flush, DEBOUNCE_MS);
    }
    function flush() {
      clearTimeout(debounceTimer);
      debounceTimer = null;
      const p = syncUrl();
      writePrefsCookie(p);
      refreshVisible();
    }

    document.addEventListener('click', e => {
      const retry = e.target.closest('.retry-btn[data-retry]');
      if (retry) refresh(retry.dataset.retry, true);
    });

    // ── Filter controls ──
    nSlider.addEventListener('input', () => { nLabel.textContent = nSlider.value; scheduleRefresh(); });
    // Same wording as the server-rendered label in commander.html.
    function inclusionLabel(pct) {
      return pct === 0
        ? 'off: unplayed cards only'
        : `on-page cards in up to ${pct}% of decks, plus every unplayed card`;
    }
    inclSlider.addEventListener('input', () => {
      inclLabel.textContent = inclusionLabel(parseInt(inclSlider.value, 10) || 0);
      scheduleRefresh();
    });
    priceInput.addEventListener('input', scheduleRefresh);
    pauperToggle.addEventListener('change', scheduleRefresh);
    if (hideInDeckToggle) hideInDeckToggle.addEventListener('change', scheduleRefresh);

    // ── Diagnostics: unticking a row mutes it, ticking a denied row allows it.
    //    A row can be a collapsed group: mutes act per member on the server, so
    //    every member id is sent (data-members; data-denied-members are the
    //    members that are off by default) ──
    const idsOf = s => (s || '').split(',').map(x => x.trim()).filter(Boolean);
    featureToggles.forEach(cb => {
      cb.addEventListener('change', () => {
        const members = idsOf(cb.dataset.members);
        if (!members.length) members.push(cb.dataset.feature);
        const denied = new Set(idsOf(cb.dataset.deniedMembers));
        const rowDenied = cb.dataset.denied === '1';
        members.forEach(f => {
          if (cb.checked) {
            mute.delete(f);
            if (rowDenied) allow.add(f);
          } else if (denied.has(f)) {
            allow.delete(f);  // back to off by default
          } else {
            mute.add(f);
          }
        });
        const row = cb.closest('tr');
        if (row) row.classList.toggle('muted', !cb.checked);
        scheduleRefresh();
      });
    });

    // ── Scope selectors: reload with every filter carried in the URL ──
    function saveScroll() { sessionStorage.setItem(SCROLL_KEY, String(window.scrollY)); }
    function reloadWith(name, value) {
      if (debounceTimer) flush(); else syncUrl();
      const url = new URL(window.location.href);
      if (value) url.searchParams.set(name, value); else url.searchParams.delete(name);
      if (RESETS_MUTES.has(name)) {
        url.searchParams.delete('mute');
        url.searchParams.delete('allow');
      }
      writePrefsCookie(params());
      saveScroll();
      window.location.assign(url.toString());
    }
    document.querySelectorAll('select[data-param]').forEach(sel => {
      sel.addEventListener('change', () => reloadWith(sel.dataset.param, sel.value));
    });
    const includeTypesToggle = document.getElementById('include-types-toggle');
    if (includeTypesToggle) {
      includeTypesToggle.addEventListener('change', () => {
        reloadWith('include_types', includeTypesToggle.checked ? 'true' : '');
      });
    }

    // ── Tabs (remembered in sessionStorage across scope reloads) ──
    const tabButtons = document.querySelectorAll('.tab-btn');
    const tabPanels = document.querySelectorAll('.tab-panel');
    function activateTab(tabId) {
      const target = document.getElementById(tabId);
      const btn = document.querySelector(`.tab-btn[data-tab="${tabId}"]`);
      if (!target || !btn) return;
      tabButtons.forEach(b => { b.classList.remove('active'); b.setAttribute('aria-selected', 'false'); });
      tabPanels.forEach(p => p.classList.remove('active'));
      btn.classList.add('active');
      btn.setAttribute('aria-selected', 'true');
      target.classList.add('active');
      if (target.dataset.panelSection) refresh(target.dataset.panelSection);
    }
    tabButtons.forEach(btn => {
      btn.addEventListener('click', () => {
        if (!document.getElementById(btn.dataset.tab)) return;
        sessionStorage.setItem(TAB_KEY, btn.dataset.tab);
        activateTab(btn.dataset.tab);
      });
    });

    // ── Card tooltip: the stat lines' facts (data-tip on .stat-fit and
    //    .stat-inclusion, from templates/_stats.html: rank, percentile, share
    //    of EDHRec's list, raw score, deck counts) and the top contributors
    //    from data-contrib, "top 5 of N features" ──
    const tip = document.createElement('div');
    tip.className = 'score-tooltip';
    tip.setAttribute('role', 'tooltip');
    document.body.appendChild(tip);
    let tipCard = null;

    function featureLabel(f) {  // "otag:ramp" -> {kind: "otag", name: "ramp"}
      const i = f.indexOf(':');
      return { kind: f.slice(0, i), name: f.slice(i + 1) };
    }
    function tipLines(el) {
      if (!el || !el.dataset.tip) return '';
      return el.dataset.tip.split('\n').filter(Boolean)
        .map(line => `<span class="tip-line">${escapeHtml(line)}</span>`).join('');
    }
    function tooltipHTML(card) {
      const fitEl = card.querySelector('.stat-fit');
      const head = tipLines(fitEl) + tipLines(card.querySelector('.stat-inclusion'));
      const headHTML = head ? `<div class="tip-head">${head}</div>` : '';
      let rows = [];
      try { rows = JSON.parse(card.dataset.contrib || '[]'); } catch (_) { rows = []; }
      if (!rows.length) return headHTML + '<em>No positive contributors</em>';
      const total = parseInt((fitEl && fitEl.dataset.featureCount) || '', 10);
      const title = total > rows.length
        ? `Top ${rows.length} of ${total} features`
        : (rows.length === 1 ? 'Its only feature' : `All ${rows.length} features`);
      // Under square-root normalisation the weights do not add up to the score.
      const count = total || rows.length;
      const norm = card.dataset.norm === 'sqrt'
        ? `<span class="tip-note">Raw score = sum of all ${count} weights ÷ √${count}</span>`
        : '';
      return headHTML + `<strong>${title}</strong>` + norm + rows.map(([f, w]) => {
        const { kind, name } = featureLabel(f);
        return `<span class="tip-row"><span class="kind kind-${escapeHtml(kind)}">${escapeHtml(kind)}</span>`
             + `${escapeHtml(name)}<span class="tip-val">${w >= 0 ? '+' : ''}${Number(w).toFixed(3)}</span></span>`;
      }).join('');
    }
    // Float beside the card, flipping left near the viewport edge, clamped vertically.
    function positionTip(card) {
      const r = card.getBoundingClientRect();
      const gap = 8;
      let left = r.right + gap;
      if (left + tip.offsetWidth > window.innerWidth - gap) left = r.left - gap - tip.offsetWidth;
      if (left < gap) left = gap;
      let top = Math.min(r.top, window.innerHeight - gap - tip.offsetHeight);
      if (top < gap) top = gap;
      tip.style.left = left + 'px';
      tip.style.top = top + 'px';
    }
    function showTip(card) {
      tipCard = card;
      tip.innerHTML = tooltipHTML(card);
      tip.classList.add('visible');  // display:block before measuring
      positionTip(card);
    }
    function hideTip() {
      tipCard = null;
      tip.classList.remove('visible');
    }
    document.addEventListener('mouseover', e => {
      const card = e.target.closest('.card-item[data-contrib]');
      if (card && card !== tipCard) showTip(card);
    });
    document.addEventListener('mouseout', e => {
      if (!tipCard || !tipCard.contains(e.target)) return;
      if (e.relatedTarget && tipCard.contains(e.relatedTarget)) return;
      hideTip();
    });
    document.addEventListener('focusin', e => {
      const card = e.target.closest('.card-item[data-contrib]');
      if (card) showTip(card); else if (tipCard) hideTip();
    });
    window.addEventListener('scroll', () => { if (tipCard) hideTip(); }, { passive: true });

    // ── Tile controls: copy-name here; a click elsewhere on a tile opens the
    //    detail view by clicking its .js-detail button (card-detail.js) ──
    document.addEventListener('click', e => {
      const copyBtn = e.target.closest('.js-copy-name');
      if (copyBtn) {
        const card = copyBtn.closest('.card-item');
        const name = card && card.dataset.name;
        if (name) { copyText(name); toast(`Copied "${name}"`); }
        return;
      }
      if (e.target.closest('button, a, input, select, label, textarea')) return;
      const card = e.target.closest('.card-item');
      if (!card) return;
      const detail = card.querySelector('.js-detail');
      if (detail) detail.click();
    });

    // ── Restore after a reload: tab, then scroll ──
    const savedTab = sessionStorage.getItem(TAB_KEY);
    if (savedTab && document.getElementById(savedTab)) activateTab(savedTab);
    else refresh(activePanel() || 'slept-on');
    const savedScroll = sessionStorage.getItem(SCROLL_KEY);
    if (savedScroll !== null) {
      sessionStorage.removeItem(SCROLL_KEY);
      window.scrollTo(0, parseInt(savedScroll, 10) || 0);
    }

    // The URL carries the effective filters from the first paint on, so a
    // reload or bookmark reproduces the view even if the cookie changes later.
    syncUrl();

    document.querySelectorAll('.panel-body[data-panel]').forEach(root => {
      dispatchUpdated(root.dataset.panel, root);
    });
  }
})();
