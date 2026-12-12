/* filters.js — the left rail: date range, presets, granularity, search and the
 * four multi-select dropdowns. Owns only DOM inside the frozen IDs; all reads
 * and writes of filter state go through TNX.state.
 *
 * Markup follows the classes defined in css/styles.css:
 *   .dropdown > .dropdown-toggle > (.dropdown-label + .dropdown-count)
 *   .dropdown-panel > (.dropdown-search + .dropdown-list + .dropdown-actions)
 *   .dropdown-item  (checkbox + .dropdown-item-label)
 *
 * Exposes window.TNX.filters = { init, sync, closeAll, destroy }.
 * init() is idempotent and every lookup is null-safe, so a missing element can
 * never break the dashboard.
 */
(function (global) {
  'use strict';

  var TNX = (global.TNX = global.TNX || {});

  var SELECTS = [
    { key: 'regions', mount: 'filterRegions' },
    { key: 'categories', mount: 'filterCategories' },
    { key: 'channels', mount: 'filterChannels' },
    { key: 'segments', mount: 'filterSegments' }
  ];

  var GRANULARITIES = ['day', 'week', 'month', 'quarter', 'year'];
  var SEARCH_THRESHOLD = 8;

  var dropdowns = [];
  var inited = false;
  var bound = [];
  var lastOptions = null;
  var pendingSearch = null;

  /** formatter namespace, resolved lazily so script order cannot matter. */
  function fmt() {
    return TNX.fmt || {};
  }

  function byId(id) {
    return typeof document === 'undefined' ? null : document.getElementById(id);
  }

  /** Create an element with a class and optional text (text is never HTML). */
  function el(tag, className, text) {
    var node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  /** addEventListener + remember it for destroy(). */
  function on(target, type, handler, options) {
    if (!target || typeof target.addEventListener !== 'function') return;
    target.addEventListener(type, handler, options);
    bound.push({ target: target, type: type, handler: handler, options: options });
  }

  function state() {
    return TNX.state;
  }

  function currentFilters() {
    var st = state();
    return (st && st.get().filters) || {};
  }

  function currentOptions() {
    var st = state();
    return (st && st.get().options) || {};
  }

  function activeDataset() {
    var st = state();
    return (st && st.get().dataset) || null;
  }

  /* ------------------------------------------------------------------ dates */

  /** Parse "YYYY-MM-DD" to a UTC timestamp (avoids local timezone drift). */
  function parseDay(iso) {
    var match = /^(\d{4})-(\d{2})-(\d{2})/.exec(String(iso || ''));
    if (!match) return null;
    return Date.UTC(parseInt(match[1], 10), parseInt(match[2], 10) - 1, parseInt(match[3], 10));
  }

  /** UTC timestamp back to "YYYY-MM-DD". */
  function isoDay(ms) {
    var d = new Date(ms);
    var month = String(d.getUTCMonth() + 1);
    var day = String(d.getUTCDate());
    return d.getUTCFullYear() + '-' + (month.length < 2 ? '0' + month : month) +
      '-' + (day.length < 2 ? '0' + day : day);
  }

  /** The date window a preset stands for, clamped to the dataset range. */
  function presetRange(days) {
    var opts = currentOptions();
    var maxMs = parseDay(opts.date_max);
    var minMs = parseDay(opts.date_min);
    if (maxMs === null) return null;
    if (!days) return { from: minMs === null ? null : isoDay(minMs), to: isoDay(maxMs) };
    var startMs = maxMs - (days - 1) * 86400000;
    if (minMs !== null && startMs < minMs) startMs = minMs;
    return { from: isoDay(startMs), to: isoDay(maxMs) };
  }

  /* ------------------------------------------------------------- dropdowns */

  /** Open or close one dropdown (CSS drives visibility through .open). */
  function setOpen(dd, open) {
    if (!dd || !dd.root) return;
    dd.root.classList.toggle('open', !!open);
    if (dd.trigger) dd.trigger.setAttribute('aria-expanded', open ? 'true' : 'false');
  }

  /** Close every dropdown (outside click, Escape, opening another one). */
  function closeAll() {
    for (var i = 0; i < dropdowns.length; i += 1) setOpen(dropdowns[i], false);
  }

  /** Is any dropdown currently open? */
  function anyOpen() {
    for (var i = 0; i < dropdowns.length; i += 1) {
      if (dropdowns[i].root.classList.contains('open')) return true;
    }
    return false;
  }

  /** Selected values for a key (always a fresh array). */
  function selectedValues(key) {
    var values = currentFilters()[key];
    return Array.isArray(values) ? values.slice() : [];
  }

  /** Update label + count badge for one dropdown. */
  function renderTrigger(dd) {
    if (!dd.trigger) return;
    var selected = selectedValues(dd.key);
    var text = selected.length ? selected.join(', ') : dd.defaultLabel;
    dd.label.textContent = text;
    dd.label.classList.toggle('is-placeholder', selected.length === 0);
    dd.count.textContent = String(selected.length);
    dd.count.classList.toggle('is-hidden', selected.length === 0);
    dd.trigger.title = selected.length
      ? selected.length + ' selected: ' + selected.join(', ')
      : dd.defaultLabel;
    dd.trigger.classList.toggle('has-value', selected.length > 0);
  }

  /** Re-render the checkbox list for one dropdown from state.options. */
  function renderOptions(dd) {
    if (!dd.list) return;
    var all = currentOptions()[dd.key];
    var options = Array.isArray(all) ? all : [];
    dd.entries = [];
    dd.list.textContent = '';

    var needsSearch = options.length > SEARCH_THRESHOLD;
    if (needsSearch && !dd.search) attachSearch(dd);
    if (!needsSearch && dd.search) detachSearch(dd);

    if (!options.length) {
      dd.list.appendChild(el('p', 'dropdown-empty', 'No options for this dataset'));
      dd.trigger.disabled = true;
      return;
    }
    dd.trigger.disabled = false;

    var wanted = {};
    selectedValues(dd.key).forEach(function (value) { wanted[value] = true; });

    options.forEach(function (option) {
      var value = String(option);
      var item = el('label', 'dropdown-item');
      var input = document.createElement('input');
      input.type = 'checkbox';
      input.value = value;
      input.checked = !!wanted[value];
      item.appendChild(input);
      item.appendChild(el('span', 'dropdown-item-label', value));
      dd.list.appendChild(item);
      dd.entries.push({ value: value, root: item, input: input });
    });

    if (dd.search) applyDropdownSearch(dd, dd.search.value);
  }

  /** Add the search field for long option lists. */
  function attachSearch(dd) {
    dd.search = document.createElement('input');
    dd.search.type = 'search';
    dd.search.className = 'input';
    dd.search.placeholder = 'Search\u2026';
    dd.search.setAttribute('autocomplete', 'off');
    dd.search.setAttribute('spellcheck', 'false');
    dd.searchWrap = el('div', 'dropdown-search');
    dd.searchWrap.appendChild(dd.search);
    dd.panel.insertBefore(dd.searchWrap, dd.list);
    on(dd.search, 'input', function (event) {
      applyDropdownSearch(dd, event.target.value);
    });
  }

  /** Remove the search field when the list got short. */
  function detachSearch(dd) {
    if (dd.searchWrap && dd.searchWrap.parentNode) {
      dd.searchWrap.parentNode.removeChild(dd.searchWrap);
    }
    dd.search = null;
    dd.searchWrap = null;
  }

  /** Hide rows that do not match the panel search term. */
  function applyDropdownSearch(dd, term) {
    var needle = String(term || '').trim().toLowerCase();
    (dd.entries || []).forEach(function (entry) {
      var visible = !needle || entry.value.toLowerCase().indexOf(needle) !== -1;
      entry.root.style.display = visible ? '' : 'none';
    });
  }

  /** Read the checked boxes and push them into state. */
  function commitDropdown(dd) {
    var values = [];
    (dd.entries || []).forEach(function (entry) {
      if (entry.input.checked) values.push(entry.value);
    });
    var patch = {};
    patch[dd.key] = values;
    state().setFilters(patch);
    renderTrigger(dd);
  }

  /** Build one dropdown inside its mount point. */
  function buildDropdown(cfg) {
    var mount = byId(cfg.mount);
    if (!mount) return null;

    var existing = mount.querySelector('.dropdown');
    if (existing && existing.parentNode) existing.parentNode.removeChild(existing);
    mount.textContent = '';

    var dd = {
      key: cfg.key,
      defaultLabel: mount.dataset.label || 'All ' + cfg.key,
      entries: []
    };

    dd.root = el('div', 'dropdown');
    dd.root.dataset.key = cfg.key;

    dd.trigger = el('button', 'dropdown-toggle');
    dd.trigger.type = 'button';
    dd.trigger.setAttribute('aria-expanded', 'false');
    dd.trigger.setAttribute('aria-haspopup', 'true');
    dd.label = el('span', 'dropdown-label is-placeholder', dd.defaultLabel);
    dd.count = el('span', 'dropdown-count is-hidden', '0');
    dd.count.setAttribute('aria-hidden', 'true');
    dd.trigger.appendChild(dd.label);
    dd.trigger.appendChild(dd.count);

    dd.panel = el('div', 'dropdown-panel');
    dd.list = el('div', 'dropdown-list');
    dd.actions = el('div', 'dropdown-actions');
    var all = el('button', 'dropdown-action', 'Select all');
    all.type = 'button';
    all.dataset.act = 'all';
    var clear = el('button', 'dropdown-action', 'Clear');
    clear.type = 'button';
    clear.dataset.act = 'clear';
    dd.actions.appendChild(all);
    dd.actions.appendChild(clear);

    dd.panel.appendChild(dd.list);
    dd.panel.appendChild(dd.actions);
    dd.root.appendChild(dd.trigger);
    dd.root.appendChild(dd.panel);
    mount.appendChild(dd.root);

    on(dd.trigger, 'click', function (event) {
      event.preventDefault();
      var willOpen = !dd.root.classList.contains('open');
      closeAll();
      setOpen(dd, willOpen);
      if (willOpen && dd.search) dd.search.focus();
    });

    on(dd.panel, 'change', function (event) {
      if (event.target && event.target.type === 'checkbox') commitDropdown(dd);
    });

    on(dd.panel, 'click', function (event) {
      var button = event.target.closest ? event.target.closest('[data-act]') : null;
      if (!button) return;
      event.preventDefault();
      var act = button.dataset.act;
      (dd.entries || []).forEach(function (entry) {
        var hidden = entry.root.style.display === 'none';
        if (act === 'clear') entry.input.checked = false;
        else if (!hidden) entry.input.checked = true;
      });
      commitDropdown(dd);
      if (dd.search) applyDropdownSearch(dd, dd.search.value);
    });

    renderOptions(dd);
    renderTrigger(dd);
    return dd;
  }

  /* ------------------------------------------------------------ rail pieces */

  /** Push the current state into every rail control (one-way, fires no events). */
  function sync() {
    var filters = currentFilters();
    var opts = currentOptions();

    var from = byId('dateFrom');
    var to = byId('dateTo');
    if (from && document.activeElement !== from) from.value = filters.date_from || '';
    if (to && document.activeElement !== to) to.value = filters.date_to || '';

    var presets = document.querySelectorAll('#datePresets .preset[data-days]');
    for (var i = 0; i < presets.length; i += 1) {
      var days = parseInt(presets[i].getAttribute('data-days'), 10) || 0;
      var range = presetRange(days);
      var match = !!(range && opts.date_max && filters.date_from === range.from &&
        filters.date_to === range.to);
      presets[i].classList.toggle('active', match);
      presets[i].setAttribute('aria-pressed', match ? 'true' : 'false');
    }

    var grans = document.querySelectorAll('#granularity .gran[data-gran]');
    var current = filters.granularity || 'month';
    for (var g = 0; g < grans.length; g += 1) {
      var isActive = grans[g].getAttribute('data-gran') === current;
      grans[g].classList.toggle('active', isActive);
      grans[g].setAttribute('aria-pressed', isActive ? 'true' : 'false');
    }

    var search = byId('productSearch');
    if (search && document.activeElement !== search && search.value !== (filters.search || '')) {
      search.value = filters.search || '';
    }

    dropdowns.forEach(function (dd) {
      var selected = selectedValues(dd.key);
      (dd.entries || []).forEach(function (entry) {
        var checked = selected.indexOf(entry.value) !== -1;
        if (entry.input.checked !== checked) entry.input.checked = checked;
      });
      renderTrigger(dd);
    });

    renderSummary();
  }

  /** "{shown} of {total} rows · 01 Jan 2024 → 31 Dec 2025" */
  function renderSummary() {
    var node = byId('filterSummary');
    if (!node) return;
    var fmtNs = fmt();
    var st = state().get();
    var dataset = st.dataset;
    if (!dataset) {
      node.textContent = 'No dataset loaded';
      return;
    }
    var total = Number(dataset.row_count) || 0;
    var shown = st.payload && typeof st.payload.row_count === 'number'
      ? st.payload.row_count
      : total;
    var filters = st.filters || {};
    var dateFrom = filters.date_from || dataset.date_min;
    var dateTo = filters.date_to || dataset.date_max;
    var text = (fmtNs.int ? fmtNs.int(shown) : String(shown)) + ' of ' +
      (fmtNs.int ? fmtNs.int(total) : String(total)) + ' rows';
    if (dateFrom && dateTo) {
      text += ' \u00B7 ' + (fmtNs.date ? fmtNs.date(dateFrom) : dateFrom) +
        ' \u2192 ' + (fmtNs.date ? fmtNs.date(dateTo) : dateTo);
    }
    node.textContent = text;
  }

  /** Rebuild every option list (dataset switch). */
  function rebuildLists() {
    dropdowns.forEach(renderOptions);
    sync();
  }

  /* ---------------------------------------------------------------- wiring */

  /** Date inputs: keep the window ordered, then push to state. */
  function onDateInput(which) {
    var from = byId('dateFrom');
    var to = byId('dateTo');
    if (!from || !to) return;
    var start = from.value || null;
    var end = to.value || null;
    if (start && end && start > end) {
      if (which === 'from') end = start;
      else start = end;
    }
    state().setFilters({ date_from: start, date_to: end });
    sync();
  }

  /** Apply a preset window (0 = all time). */
  function applyPreset(button) {
    var days = parseInt(button.getAttribute('data-days'), 10);
    if (isNaN(days)) return;
    var range = presetRange(days);
    if (!range) return;
    state().setFilters({ date_from: range.from, date_to: range.to });
    sync();
  }

  /** Apply a granularity button. */
  function applyGranularity(button) {
    var value = button.getAttribute('data-gran');
    if (GRANULARITIES.indexOf(value) === -1) return;
    state().setFilters({ granularity: value });
    sync();
  }

  /** Reset every filter back to "all data, monthly". */
  function resetAll() {
    if (pendingSearch) pendingSearch.cancel();
    state().resetFilters();
    var search = byId('productSearch');
    if (search) search.value = '';
    sync();
  }

  /** Outside click / Escape close the panels. */
  function onDocumentClick(event) {
    if (!anyOpen()) return;
    var target = event.target;
    for (var i = 0; i < dropdowns.length; i += 1) {
      if (dropdowns[i].root && dropdowns[i].root.contains(target)) return;
    }
    closeAll();
  }

  function onDocumentKeydown(event) {
    if (event.key === 'Escape') closeAll();
  }

  /** Wire the rail. Safe to call twice — the second call is a no-op. */
  function init() {
    if (inited) return TNX.filters;
    if (typeof document === 'undefined' || !state()) return TNX.filters;
    inited = true;

    var from = byId('dateFrom');
    var to = byId('dateTo');
    var presets = byId('datePresets');
    var grans = byId('granularity');
    var search = byId('productSearch');
    var reset = byId('btnResetFilters');

    on(from, 'change', function () { onDateInput('from'); });
    on(to, 'change', function () { onDateInput('to'); });

    on(presets, 'click', function (event) {
      var button = event.target.closest ? event.target.closest('.preset[data-days]') : null;
      if (button) applyPreset(button);
    });

    on(grans, 'click', function (event) {
      var button = event.target.closest ? event.target.closest('.gran[data-gran]') : null;
      if (button) applyGranularity(button);
    });

    if (search) {
      pendingSearch = fmt().debounce(function () {
        state().setFilters({ search: search.value.trim() });
      }, 300);
      on(search, 'input', pendingSearch);
      on(search, 'change', function () {
        pendingSearch.cancel();
        state().setFilters({ search: search.value.trim() });
      });
      on(search, 'keydown', function (event) {
        if (event.key === 'Enter') {
          pendingSearch.cancel();
          state().setFilters({ search: search.value.trim() });
        }
      });
    }

    on(reset, 'click', function (event) {
      event.preventDefault();
      resetAll();
    });

    SELECTS.forEach(function (cfg) {
      var dd = buildDropdown(cfg);
      if (dd) dropdowns.push(dd);
    });

    on(document, 'click', onDocumentClick);
    on(document, 'keydown', onDocumentKeydown);

    state().subscribe(function (st) {
      var optsChanged = st.options !== lastOptions;
      lastOptions = st.options;
      if (optsChanged) rebuildLists();
      sync();
    });

    return TNX.filters;
  }

  /** Remove every listener this module added (used by tests / hot reload). */
  function destroy() {
    bound.forEach(function (entry) {
      try {
        entry.target.removeEventListener(entry.type, entry.handler, entry.options);
      } catch (err) {
        /* nothing to do */
      }
    });
    bound = [];
    dropdowns = [];
    lastOptions = null;
    if (pendingSearch) pendingSearch.cancel();
    pendingSearch = null;
    inited = false;
  }

  TNX.filters = {
    init: init,
    sync: sync,
    closeAll: closeAll,
    destroy: destroy
  };
})(typeof window !== 'undefined' ? window : this);
