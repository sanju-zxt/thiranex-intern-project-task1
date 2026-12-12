/* app.js — bootstraps the dashboard: dataset list, loading, upload, export,
 * theme, keyboard shortcuts and the render pipeline. Charts, table and insights
 * belong to other modules and are always called defensively.
 *
 * Exposes window.TNX.app = { boot, refresh, refreshNow, loadDataset, loadDemo,
 *   toast, showEmpty, openUpload }.
 */
(function (global) {
  'use strict';

  var TNX = (global.TNX = global.TNX || {});

  var UPLOAD_EXT = ['.csv', '.xlsx', '.xls'];
  var MAX_UPLOAD_BYTES = 60 * 1024 * 1024;
  var TOAST_MS = 4000;

  var booted = false;
  var suppressRefresh = false;
  var lastSig = '';
  var seq = 0;
  var loadingDepth = 0;
  var pendingFile = null;
  var refreshDebounced = null;
  var closeUploadModal = null;
  var openUploadModal = null;

  /* --------------------------------------------------------------- helpers */

  function fmt() {
    return TNX.fmt || {};
  }

  function state() {
    return TNX.state;
  }

  function api() {
    return TNX.api || null;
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

  /** addEventListener that tolerates null targets. */
  function on(target, type, handler, options) {
    if (!target || typeof target.addEventListener !== 'function') return;
    target.addEventListener(type, handler, options);
  }

  function signature(st) {
    var id = st && st.dataset ? st.dataset.id : '';
    return id + '|' + JSON.stringify((st && st.filters) || {});
  }

  /** Human file size for upload feedback. */
  function formatBytes(bytes) {
    var n = Number(bytes) || 0;
    if (n >= 1024 * 1024) return (n / (1024 * 1024)).toFixed(1) + ' MB';
    if (n >= 1024) return Math.round(n / 1024) + ' KB';
    return n + ' B';
  }

  /* ---------------------------------------------------------------- toasts */

  var TOAST_CLASS = {
    success: 'toast-good',
    error: 'toast-bad',
    warn: 'toast-warn',
    info: 'toast-info'
  };

  /** Show a transient message in #toast (auto-dismiss after 4s). */
  function toast(message, variant) {
    var host = byId('toast');
    if (!host) return;
    var item = el('div', 'toast-item ' + (TOAST_CLASS[variant] || TOAST_CLASS.info));
    item.setAttribute('role', variant === 'error' ? 'alert' : 'status');
    var text = el('span', 'toast-msg', message || 'Something went wrong.');
    var close = el('button', 'toast-close', '\u00D7');
    close.type = 'button';
    close.setAttribute('aria-label', 'Dismiss message');
    item.appendChild(text);
    item.appendChild(close);
    host.appendChild(item);
    while (host.children.length > 4) host.removeChild(host.firstChild);
    var timer = setTimeout(remove, TOAST_MS);
    function remove() {
      clearTimeout(timer);
      if (item.parentNode) item.parentNode.removeChild(item);
    }
    close.addEventListener('click', remove);
  }

  /* --------------------------------------------------------------- overlays */

  /** Show/hide the loading overlay (nested calls are counted, not nested-visual). */
  function showLoading(active) {
    loadingDepth = Math.max(0, loadingDepth + (active ? 1 : -1));
    var overlay = byId('loading');
    if (!overlay) return;
    var visible = loadingDepth > 0;
    overlay.classList.toggle('active', visible);
    overlay.setAttribute('aria-hidden', visible ? 'false' : 'true');
  }

  /** Toggle the "no dataset" empty state. */
  function showEmpty(visible) {
    var node = byId('emptyState');
    if (!node) return;
    node.classList.toggle('visible', !!visible);
    node.setAttribute('aria-hidden', visible ? 'false' : 'true');
  }

  /* ------------------------------------------------------------- chrome sync */

  /** Reflect the active dataset in the select, meta pill and export button. */
  function syncChrome(st) {
    var select = byId('datasetSelect');
    if (select && st.dataset) {
      var found = false;
      for (var i = 0; i < select.options.length; i += 1) {
        if (select.options[i].value === st.dataset.id) {
          found = true;
          break;
        }
      }
      if (found && select.value !== st.dataset.id) select.value = st.dataset.id;
    }

    var nameNode = byId('metaDatasetNameText');
    if (nameNode) nameNode.textContent = st.dataset ? st.dataset.name : 'No dataset';
    var pill = byId('metaDatasetName');
    if (pill) pill.title = st.dataset ? st.dataset.name : 'No dataset';

    var exportBtn = byId('btnExport');
    if (exportBtn) {
      var disabled = !st.dataset;
      exportBtn.disabled = disabled;
      exportBtn.setAttribute('aria-disabled', disabled ? 'true' : 'false');
    }

    updateThemeButton(st.theme);
  }

  /** Label the theme button for the theme that clicking will switch to. */
  function updateThemeButton(theme) {
    var btn = byId('btnTheme');
    if (!btn) return;
    var light = theme === 'light';
    var next = light ? 'dark' : 'light';
    btn.setAttribute('aria-pressed', light ? 'true' : 'false');
    btn.setAttribute('aria-label', 'Switch to ' + next + ' theme');
    btn.title = 'Switch to ' + next + ' theme';
  }

  /** Fill #datasetSelect with "name · N rows" options. */
  function renderDatasetSelect(list) {
    var select = byId('datasetSelect');
    if (!select) return;
    select.textContent = '';
    if (!list.length) {
      var placeholder = document.createElement('option');
      placeholder.value = '';
      placeholder.textContent = 'No dataset loaded';
      select.appendChild(placeholder);
      select.disabled = true;
      return;
    }
    list.forEach(function (meta) {
      var option = document.createElement('option');
      option.value = meta.id;
      option.textContent = meta.name + ' \u00B7 ' + fmt().int(meta.row_count) + ' rows';
      select.appendChild(option);
    });
    select.disabled = false;
  }

  /** Enable/disable the filter controls that need a dataset. */
  function setControlsEnabled(enabled) {
    ['dateFrom', 'dateTo', 'productSearch', 'btnResetFilters'].forEach(function (id) {
      var node = byId(id);
      if (node) node.disabled = !enabled;
    });
    var buttons = document.querySelectorAll('#datePresets .preset, #granularity .gran');
    for (var i = 0; i < buttons.length; i += 1) buttons[i].disabled = !enabled;
  }

  /** The dataset meta already loaded in state, if any. */
  function findDataset(id) {
    var list = state().get().datasets || [];
    for (var i = 0; i < list.length; i += 1) {
      if (list[i].id === id) return list[i];
    }
    return null;
  }

  /* ------------------------------------------------------------- query cycle */

  /** Filter envelope for POST /query and GET /export. */
  function filtersBody(filters) {
    var f = filters || {};
    return {
      date_from: f.date_from || null,
      date_to: f.date_to || null,
      regions: f.regions || [],
      categories: f.categories || [],
      channels: f.channels || [],
      segments: f.segments || [],
      products: f.products || [],
      search: f.search || '',
      granularity: f.granularity || 'month'
    };
  }

  /** Call another module's renderer without letting it break the app. */
  function callModule(name, method) {
    var ns = TNX[name];
    if (!ns || typeof ns[method] !== 'function') return false;
    try {
      ns[method](state().get().payload, state().get());
      return true;
    } catch (err) {
      toast('The ' + name + ' panel could not render. ' +
        ((err && err.message) || ''), 'error');
      return false;
    }
  }

  /** Push the payload into the three rendering modules. */
  function renderAll(payload) {
    var st = state().get();
    if (typeof TNX.charts === 'undefined') {
      toast('The charts module did not load, so the dashboard cannot render.', 'error');
      return;
    }
    if (TNX.charts && typeof TNX.charts.renderAll === 'function') {
      try {
        TNX.charts.renderAll(payload, st);
      } catch (err) {
        toast('Charts could not render. ' + ((err && err.message) || ''), 'error');
      }
    }
    callModule('table', 'render');
    callModule('insights', 'render');
  }

  /** Fetch the dashboard payload for the current dataset + filters. */
  function refreshNow() {
    var st = state().get();
    var client = api();
    if (!st.dataset || !client || typeof client.query !== 'function') return Promise.resolve();
    var token = ++seq;
    showLoading(true);
    function release() {
      showLoading(false);
    }
    return client.query(st.dataset.id, filtersBody(st.filters)).then(function (payload) {
      if (token !== seq) {
        release();
        return;
      }
      if (!payload || typeof payload !== 'object') {
        toast('The server returned an unexpected response.', 'error');
        release();
        return;
      }
      state().set({ payload: payload });
      renderAll(payload);
      showEmpty(false);
      release();
    }, function (err) {
      if (token === seq) {
        toast((err && err.message) || 'Could not load the dashboard.', 'error');
      }
      release();
    });
  }

  /** Debounced refresh used by filter changes (150 ms). */
  function refresh() {
    if (refreshDebounced) refreshDebounced();
    else refreshNow();
  }

  /* -------------------------------------------------------------- datasets */

  /** Load the dataset list into state + the select control. */
  function loadDatasets() {
    var client = api();
    if (!client || typeof client.listDatasets !== 'function') {
      return Promise.reject(new Error('The API module did not load.'));
    }
    return client.listDatasets().then(function (body) {
      var list = (body && body.datasets) || [];
      state().set({ datasets: list });
      renderDatasetSelect(list);
      var hasData = list.length > 0;
      showEmpty(!hasData);
      setControlsEnabled(hasData);
      return list;
    });
  }

  /**
   * Make one dataset active: fetch its filter options, reset the filters to the
   * full date range and run the first query.
   */
  function loadDataset(id) {
    var client = api();
    if (!client || !id) return Promise.resolve();
    var st = state();
    var meta = findDataset(id);
    suppressRefresh = true;
    showLoading(true);
    var ready = meta ? Promise.resolve(meta) : client.getDataset(id);

    return ready.then(function (dataset) {
      if (!dataset || !dataset.id) throw new Error('That dataset is no longer available.');
      return client.filters(id).then(function (options) {
        st.setOptions(options || {});
        st.set({ dataset: dataset, payload: null });
        st.resetFilters();
        lastSig = signature(st.get());
        syncChrome(st.get());
        if (TNX.filters && typeof TNX.filters.sync === 'function') TNX.filters.sync();
        return refreshNow();
      });
    }).then(function () {
      suppressRefresh = false;
      showLoading(false);
      showEmpty(false);
      return state().get().dataset;
    }, function (err) {
      suppressRefresh = false;
      showLoading(false);
      toast((err && err.message) || 'Could not open that dataset.', 'error');
      syncChrome(state().get());
      return null;
    });
  }

  /** Load the bundled demo dataset and select it. */
  function loadDemo() {
    var client = api();
    if (!client || typeof client.loadDemo !== 'function') return Promise.resolve();
    var buttons = [byId('btnDemo'), byId('emptyDemoBtn')].filter(Boolean);
    buttons.forEach(function (btn) { btn.disabled = true; });
    showLoading(true);
    return client.loadDemo().then(function (meta) {
      if (!meta || !meta.id) throw new Error('The demo dataset could not be created.');
      return loadDatasets().then(function () {
        return loadDataset(meta.id);
      }).then(function () {
        toast('Demo dataset ready \u2014 ' + fmt().int(meta.row_count) + ' rows.', 'success');
      });
    }).catch(function (err) {
      toast((err && err.message) || 'Could not load the demo dataset.', 'error');
    }).then(function () {
      showLoading(false);
      buttons.forEach(function (btn) { btn.disabled = false; });
    });
  }

  /* ---------------------------------------------------------------- wiring */

  /** Theme toggle: persist through state, then repaint charts. */
  function wireTheme() {
    var btn = byId('btnTheme');
    on(btn, 'click', function () {
      var st = state().get();
      var next = st.theme === 'light' ? 'dark' : 'light';
      state().set({ theme: next });
      var charts = TNX.charts;
      if (st.payload && charts && typeof charts.renderAll === 'function') {
        try {
          charts.renderAll(st.payload, state().get());
        } catch (err) {
          /* a chart failure must not block the theme switch */
        }
      } else if (charts && typeof charts.resizeAll === 'function') {
        try {
          charts.resizeAll();
        } catch (err) {
          /* ignore */
        }
      }
    });
    updateThemeButton(state().get().theme);
  }

  /** Mobile filter rail drawer. */
  function wireRail() {
    var rail = byId('filterRail');
    var toggle = byId('btnFilters');
    var backdrop = byId('rail-backdrop');
    var close = byId('rail-close');
    if (!rail) return;
    function setRail(open) {
      rail.classList.toggle('open', open);
      if (backdrop) backdrop.classList.toggle('open', open);
      if (toggle) toggle.setAttribute('aria-expanded', open ? 'true' : 'false');
    }
    on(toggle, 'click', function () {
      setRail(!rail.classList.contains('open'));
    });
    on(close, 'click', function () { setRail(false); });
    on(backdrop, 'click', function () { setRail(false); });
  }

  /** Dataset picker. */
  function wireDatasetSelect() {
    var select = byId('datasetSelect');
    on(select, 'change', function () {
      if (select.value) loadDataset(select.value);
    });
  }

  /** Demo buttons (toolbar + empty state). */
  function wireDemo() {
    on(byId('btnDemo'), 'click', function (event) {
      event.preventDefault();
      loadDemo();
    });
    on(byId('emptyDemoBtn'), 'click', function (event) {
      event.preventDefault();
      loadDemo();
    });
  }

  /** Validate one file for upload; returns an error string or null. */
  function validateFile(file) {
    if (!file) return 'Choose a .csv, .xlsx or .xls file first.';
    var name = String(file.name || '').toLowerCase();
    var okExt = UPLOAD_EXT.some(function (ext) {
      return name.length > ext.length && name.slice(-ext.length) === ext;
    });
    if (!okExt) return 'Unsupported file type. Use .csv, .xlsx or .xls.';
    if (!file.size) return 'That file is empty.';
    if (file.size > MAX_UPLOAD_BYTES) {
      return 'That file is ' + formatBytes(file.size) + ' \u2014 the limit is 60 MB.';
    }
    return null;
  }

  /** Upload modal + drag/drop + submit. */
  function wireUpload() {
    var modal = byId('uploadModal');
    var form = byId('uploadForm');
    var input = byId('uploadFile');
    var drop = byId('uploadDrop');
    var closeBtn = byId('uploadClose');
    var status = byId('uploadStatus');
    var fileName = byId('uploadFileName');
    var nameInput = byId('uploadName');
    var submit = byId('uploadSubmitBtn');
    var cancel = byId('uploadCancelBtn');
    if (!modal) return;

    function setStatus(message, kind) {
      if (status) {
        status.textContent = message || '';
        status.classList.toggle('is-error', kind === 'error');
        status.classList.toggle('is-success', kind === 'success');
      }
      if (fileName) {
        fileName.classList.toggle('is-error', kind === 'error');
        fileName.classList.toggle('is-success', kind === 'success');
      }
    }

    function resetForm() {
      pendingFile = null;
      if (form) form.reset();
      if (fileName) fileName.textContent = '';
      if (drop) drop.classList.remove('dragover');
      setStatus('', '');
      if (submit) submit.disabled = false;
      if (cancel) cancel.disabled = false;
    }

    function setBusy(busy) {
      if (submit) submit.disabled = busy;
      if (cancel) cancel.disabled = busy;
      if (closeBtn) closeBtn.disabled = busy;
    }

    function open() {
      modal.classList.add('open');
      modal.setAttribute('aria-hidden', 'false');
      var focusTarget = nameInput || closeBtn || input;
      if (focusTarget && typeof focusTarget.focus === 'function') focusTarget.focus();
    }

    function close() {
      if (!modal.classList.contains('open')) return;
      modal.classList.remove('open');
      modal.setAttribute('aria-hidden', 'true');
      resetForm();
    }

    openUploadModal = open;
    closeUploadModal = close;

    /** Accept a picked/dropped file and show a readable status line. */
    function acceptFile(file) {
      var error = validateFile(file);
      if (fileName) fileName.textContent = file ? String(file.name || '') : '';
      if (error) {
        pendingFile = null;
        setStatus(error, 'error');
        return false;
      }
      pendingFile = file;
      setStatus('Ready to upload \u2014 ' + file.name + ' (' + formatBytes(file.size) + ').', 'success');
      return true;
    }

    var openBtn = byId('btnUpload');
    on(openBtn, 'click', function (event) {
      event.preventDefault();
      open();
    });

    // Any <label for="uploadFile"> (e.g. the empty-state button) opens the modal
    // instead of silently opening a file picker behind a closed dialog.
    var labels = document.querySelectorAll('label[for="uploadFile"]');
    for (var l = 0; l < labels.length; l += 1) {
      if (labels[l].id === 'uploadFile') continue;
      on(labels[l], 'click', function (event) {
        event.preventDefault();
        open();
      });
    }

    on(closeBtn, 'click', close);
    on(modal, 'click', function (event) {
      var target = event.target;
      if (target && target.closest && target.closest('[data-modal-close]')) close();
    });

    on(input, 'change', function () {
      if (!modal.classList.contains('open')) open();
      var files = input.files;
      if (files && files.length) acceptFile(files[0]);
    });

    if (drop) {
      on(drop, 'click', function (event) {
        var target = event.target;
        if (!input || !target) return;
        if (target === input) return;
        if (target.closest && target.closest('label, button, a')) return;
        input.click();
      });
      on(drop, 'keydown', function (event) {
        if ((event.key === 'Enter' || event.key === ' ') && input) {
          event.preventDefault();
          input.click();
        }
      });
      on(drop, 'dragover', function (event) {
        event.preventDefault();
        drop.classList.add('dragover');
      });
      on(drop, 'dragenter', function (event) {
        event.preventDefault();
        drop.classList.add('dragover');
      });
      on(drop, 'dragleave', function () {
        drop.classList.remove('dragover');
      });
      on(drop, 'drop', function (event) {
        event.preventDefault();
        drop.classList.remove('dragover');
        var dt = event.dataTransfer;
        if (dt && dt.files && dt.files.length) acceptFile(dt.files[0]);
      });
    }

    on(form, 'submit', function (event) {
      event.preventDefault();
      var client = api();
      if (!client || typeof client.upload !== 'function') {
        setStatus('The API module did not load.', 'error');
        return;
      }
      if (!pendingFile) {
        setStatus('Choose a .csv, .xlsx or .xls file first.', 'error');
        return;
      }
      var name = nameInput ? nameInput.value.trim() : '';
      var file = pendingFile;
      setBusy(true);
      setStatus('Uploading ' + file.name + ' \u2014 large files can take a minute\u2026', 'success');
      client.upload(file, name).then(function (meta) {
        if (!meta || !meta.id) throw new Error('The upload did not return a dataset.');
        close();
        toast('Imported \u201c' + meta.name + '\u201d \u2014 ' + fmt().int(meta.row_count) + ' rows.', 'success');
        return loadDatasets().then(function () {
          return loadDataset(meta.id);
        });
      }).catch(function (err) {
        setBusy(false);
        setStatus((err && err.message) || 'The upload failed.', 'error');
        toast((err && err.message) || 'The upload failed.', 'error');
      });
    });
  }

  /** CSV export of the current filter selection. */
  function wireExport() {
    var btn = byId('btnExport');
    on(btn, 'click', function (event) {
      event.preventDefault();
      var st = state().get();
      var client = api();
      if (!st.dataset || !client || typeof client.exportUrl !== 'function') return;
      var url = client.exportUrl(st.dataset.id, filtersBody(st.filters));
      toast('Preparing the CSV export\u2026', 'info');
      global.location.href = url;
    });
  }

  /** "/" focuses the search box; Escape closes modal, rail and dropdowns. */
  function wireKeys() {
    on(document, 'keydown', function (event) {
      if (event.key === 'Escape') {
        if (closeUploadModal) closeUploadModal();
        var rail = byId('filterRail');
        if (rail) rail.classList.remove('open');
        var backdrop = byId('rail-backdrop');
        if (backdrop) backdrop.classList.remove('open');
        if (TNX.filters && typeof TNX.filters.closeAll === 'function') TNX.filters.closeAll();
        return;
      }
      if (event.key !== '/' || event.ctrlKey || event.metaKey || event.altKey) return;
      var target = event.target;
      var typing = target && (target.tagName === 'INPUT' || target.tagName === 'TEXTAREA' ||
        target.tagName === 'SELECT' || target.isContentEditable);
      if (typing) return;
      var search = byId('productSearch');
      if (!search) return;
      event.preventDefault();
      search.focus();
      if (typeof search.select === 'function') search.select();
    });
  }

  /** React to store changes: refresh only when the active query actually changed. */
  function onStateChange(st) {
    var sig = signature(st);
    if (sig !== lastSig) {
      lastSig = sig;
      if (!suppressRefresh) refresh();
    }
    syncChrome(st);
  }

  /* ------------------------------------------------------------------ boot */

  /** First load: wire everything, then pick a dataset (or show the empty state). */
  function boot() {
    if (booted) return;
    if (typeof document === 'undefined') return;
    booted = true;

    if (fmt().debounce) refreshDebounced = fmt().debounce(refreshNow, 150);

    if (!TNX.state) {
      toast('The state module did not load, so the dashboard cannot start.', 'error');
      return;
    }

    if (TNX.filters && typeof TNX.filters.init === 'function') TNX.filters.init();
    wireTheme();
    wireRail();
    wireDatasetSelect();
    wireDemo();
    wireUpload();
    wireExport();
    wireKeys();
    state().subscribe(onStateChange);

    showEmpty(false);
    showLoading(true);
    loadDatasets().then(function (list) {
      showLoading(false);
      if (!list.length) {
        showEmpty(true);
        toast('No datasets yet \u2014 load the demo data or upload a file.', 'info');
        return null;
      }
      return loadDataset(list[0].id);
    }).catch(function (err) {
      showLoading(false);
      setControlsEnabled(false);
      showEmpty(true);
      toast((err && err.message) || 'Could not reach the API.', 'error');
    });
  }

  if (typeof document !== 'undefined') {
    if (document.readyState === 'loading') {
      document.addEventListener('DOMContentLoaded', boot, { once: true });
    } else {
      boot();
    }
  }

  TNX.app = {
    boot: boot,
    refresh: refresh,
    refreshNow: refreshNow,
    loadDataset: loadDataset,
    loadDemo: loadDemo,
    toast: toast,
    showEmpty: showEmpty,
    openUpload: function () { if (openUploadModal) openUploadModal(); }
  };
})(typeof window !== 'undefined' ? window : this);
