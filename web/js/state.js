/* state.js — the single source of truth for the dashboard (no framework).
 *
 * Exposes window.TNX.state:
 *   get()            live state object (do not mutate it, call set/setFilters)
 *   set(patch)       shallow-merge top-level keys and notify listeners
 *   setFilters(patch) merge into state.filters and notify
 *   resetFilters()   back to "all data" defaults derived from state.options
 *   setOptions(opts) store the /filters option lists for this dataset
 *   subscribe(fn)    immediate call + on every change; returns an unsubscribe fn
 *
 * State shape: {datasets, dataset, filters, options, payload, theme}
 */
(function (global) {
  'use strict';

  var TNX = (global.TNX = global.TNX || {});
  var THEME_KEY = 'tnx-theme';

  var MULTI_KEYS = ['regions', 'categories', 'channels', 'segments', 'products'];

  /** Deep-ish copy of the filter envelope (arrays copied, scalars kept). */
  function copyFilters(source) {
    var src = source || {};
    var out = {
      date_from: src.date_from || null,
      date_to: src.date_to || null,
      search: typeof src.search === 'string' ? src.search : '',
      granularity: src.granularity || 'month'
    };
    MULTI_KEYS.forEach(function (key) {
      out[key] = Array.isArray(src[key]) ? src[key].slice() : [];
    });
    return out;
  }

  /** Read the persisted theme, defaulting to dark. */
  function readTheme() {
    try {
      var stored = global.localStorage && global.localStorage.getItem(THEME_KEY);
      if (stored === 'light' || stored === 'dark') return stored;
    } catch (err) {
      /* storage blocked — fall through to the default */
    }
    return 'dark';
  }

  /** Paint the theme on <html> and persist it. */
  function applyTheme(theme) {
    var next = theme === 'light' ? 'light' : 'dark';
    if (typeof document !== 'undefined' && document.documentElement) {
      document.documentElement.dataset.theme = next;
      document.documentElement.style.colorScheme = next;
    }
    try {
      if (global.localStorage) global.localStorage.setItem(THEME_KEY, next);
    } catch (err) {
      /* storage blocked — the theme still applies for this session */
    }
    return next;
  }

  var state = {
    datasets: [],
    dataset: null,
    filters: copyFilters(null),
    options: {
      date_min: null,
      date_max: null,
      regions: [],
      categories: [],
      channels: [],
      segments: [],
      products: []
    },
    payload: null,
    theme: applyTheme(readTheme())
  };

  var listeners = [];

  /** Notify every subscriber of the current state. */
  function notify() {
    var snapshot = state;
    for (var i = 0; i < listeners.length; i += 1) {
      try {
        listeners[i](snapshot);
      } catch (err) {
        /* one bad subscriber must not break the rest */
      }
    }
  }

  /** The live state object. */
  function get() {
    return state;
  }

  /** Shallow-merge top-level keys, then notify. */
  function set(patch) {
    if (!patch) return state;
    if (Object.prototype.hasOwnProperty.call(patch, 'theme')) {
      patch = Object.assign({}, patch, { theme: applyTheme(patch.theme) });
    }
    if (Object.prototype.hasOwnProperty.call(patch, 'filters') && patch.filters) {
      patch = Object.assign({}, patch, { filters: copyFilters(patch.filters) });
    }
    Object.keys(patch).forEach(function (key) {
      state[key] = patch[key];
    });
    notify();
    return state;
  }

  /** Merge a filter patch (arrays are copied, unknowns ignored). */
  function setFilters(patch) {
    if (!patch) return state.filters;
    var next = copyFilters(state.filters);
    Object.keys(patch).forEach(function (key) {
      if (!Object.prototype.hasOwnProperty.call(next, key)) return;
      var value = patch[key];
      if (MULTI_KEYS.indexOf(key) !== -1) {
        next[key] = Array.isArray(value) ? value.slice() : [];
      } else if (key === 'date_from' || key === 'date_to') {
        next[key] = value ? String(value).slice(0, 10) : null;
      } else if (key === 'search') {
        next[key] = value == null ? '' : String(value);
      } else if (key === 'granularity') {
        next[key] = value || 'month';
      }
    });
    state.filters = next;
    notify();
    return state.filters;
  }

  /** Reset every filter to the full range of the active dataset. */
  function resetFilters() {
    var opts = state.options || {};
    state.filters = copyFilters({
      date_from: opts.date_min || null,
      date_to: opts.date_max || null
    });
    notify();
    return state.filters;
  }

  /** Store the option lists from GET /datasets/{id}/filters. */
  function setOptions(options) {
    var src = options || {};
    var next = {
      date_min: src.date_min || null,
      date_max: src.date_max || null
    };
    MULTI_KEYS.forEach(function (key) {
      next[key] = Array.isArray(src[key]) ? src[key].slice() : [];
    });
    state.options = next;
    notify();
    return next;
  }

  /** Subscribe to changes; the callback fires immediately with current state. */
  function subscribe(fn) {
    if (typeof fn !== 'function') return function () {};
    listeners.push(fn);
    try {
      fn(state);
    } catch (err) {
      /* ignored — a broken initial call must not stop the app */
    }
    return function unsubscribe() {
      var index = listeners.indexOf(fn);
      if (index !== -1) listeners.splice(index, 1);
    };
  }

  TNX.state = {
    get: get,
    set: set,
    setFilters: setFilters,
    resetFilters: resetFilters,
    setOptions: setOptions,
    subscribe: subscribe
  };
})(typeof window !== 'undefined' ? window : this);
