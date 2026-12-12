/* api.js — the only place in the frontend that talks to the backend.
 *
 * Exposes window.TNX.api (see CONTRACT.md). Every failure becomes an Error with
 * a human-readable .message and an HTTP .status so callers can just show it.
 */
(function (global) {
  'use strict';

  var TNX = (global.TNX = global.TNX || {});

  var BASE = '/api';
  var TIMEOUT_MS = 30000;

  /** Best-effort message out of an error body: FastAPI's detail wins. */
  function detailMessage(body) {
    if (!body) return '';
    var detail = body.detail;
    if (typeof detail === 'string' && detail.trim()) return detail.trim();
    if (Array.isArray(detail)) {
      var parts = [];
      for (var i = 0; i < detail.length; i += 1) {
        var item = detail[i];
        if (!item) continue;
        if (typeof item === 'string') parts.push(item);
        else if (item.msg) parts.push(String(item.msg));
        else parts.push(JSON.stringify(item));
      }
      if (parts.length) return parts.join('; ');
    }
    if (detail && typeof detail === 'object') return JSON.stringify(detail);
    if (typeof body.message === 'string' && body.message.trim()) return body.message.trim();
    if (typeof body.error === 'string' && body.error.trim()) return body.error.trim();
    return '';
  }

  /** Error with an attached HTTP status (0 for network/timeout failures). */
  function apiError(message, status, cause) {
    var err = new Error(message);
    err.status = status || 0;
    if (cause) err.cause = cause;
    return err;
  }

  /** Parse a response body as JSON, tolerating empty or non-JSON payloads. */
  function readBody(response) {
    return response.text().then(function (text) {
      if (!text) return null;
      try {
        return JSON.parse(text);
      } catch (err) {
        return { __text: text };
      }
    });
  }

  /**
   * Single fetch wrapper: JSON in, JSON out, 30s timeout, readable errors.
   * @param {string} path absolute API path (already starts with /api)
   * @param {{method?:string, body?:*, headers?:object}} options
   */
  function request(path, options) {
    var opts = options || {};
    var init = {
      method: opts.method || 'GET',
      headers: { Accept: 'application/json' },
      cache: 'no-store',
      credentials: 'same-origin'
    };

    if (opts.headers) {
      Object.keys(opts.headers).forEach(function (key) {
        init.headers[key] = opts.headers[key];
      });
    }

    if (opts.body !== undefined && opts.body !== null) {
      if (typeof FormData !== 'undefined' && opts.body instanceof FormData) {
        init.body = opts.body; // let the browser set the multipart boundary
      } else {
        init.headers['Content-Type'] = 'application/json';
        init.body = JSON.stringify(opts.body);
      }
    }

    if (typeof AbortSignal !== 'undefined' && typeof AbortSignal.timeout === 'function') {
      init.signal = AbortSignal.timeout(TIMEOUT_MS);
    }

    return fetch(BASE + path, init).then(function (response) {
      return readBody(response).then(function (body) {
        if (!response.ok) {
          var fallback = response.statusText || ('Request failed (HTTP ' + response.status + ')');
          var message = detailMessage(body);
          if (!message && body && body.__text) {
            message = String(body.__text).slice(0, 200);
          }
          throw apiError(message || fallback, response.status);
        }
        return body;
      });
    }).catch(function (err) {
      if (err && typeof err.status === 'number') throw err;
      var name = err && err.name;
      if (name === 'TimeoutError' || name === 'AbortError') {
        throw apiError('The server took too long to respond. Try again.', 0, err);
      }
      throw apiError('Could not reach the server. Is the app still running?', 0, err);
    });
  }

  /** Path builder with encoded segments. */
  function datasetPath(id) {
    return '/datasets/' + encodeURIComponent(String(id == null ? '' : id));
  }

  /** GET /api/health */
  function health() {
    return request('/health');
  }

  /** GET /api/datasets -> {datasets:[DatasetMeta]} */
  function listDatasets() {
    return request('/datasets');
  }

  /** GET /api/datasets/{id} -> DatasetMeta */
  function getDataset(id) {
    return request(datasetPath(id));
  }

  /** DELETE /api/datasets/{id} */
  function deleteDataset(id) {
    return request(datasetPath(id), { method: 'DELETE' });
  }

  /** POST /api/datasets/upload (multipart: field "file", optional "name"). */
  function upload(file, name) {
    var form = new FormData();
    form.append('file', file);
    if (name) form.append('name', name);
    return request('/datasets/upload', { method: 'POST', body: form });
  }

  /** POST /api/datasets/import (sqlite / postgres / mysql). */
  function importDb(body) {
    return request('/datasets/import', { method: 'POST', body: body });
  }

  /** POST /api/datasets/demo -> DatasetMeta */
  function loadDemo() {
    return request('/datasets/demo', { method: 'POST' });
  }

  /** GET /api/datasets/{id}/filters -> FilterOptions */
  function filters(id) {
    return request(datasetPath(id) + '/filters');
  }

  /** POST /api/datasets/{id}/query -> the whole dashboard payload. */
  function query(id, body) {
    return request(datasetPath(id) + '/query', { method: 'POST', body: body || {} });
  }

  var EXPORT_KEYS = ['date_from', 'date_to', 'regions', 'categories',
    'channels', 'segments', 'products', 'search'];

  /**
   * Build the CSV export URL, repeating array params (regions=A&regions=B) and
   * skipping empty values. Returns a plain string usable as a location.
   */
  function exportUrl(id, body) {
    var src = body || {};
    var params = [];
    EXPORT_KEYS.forEach(function (key) {
      var value = src[key];
      if (!value && value !== 0) return;
      if (Object.prototype.toString.call(value) === '[object Array]') {
        value.forEach(function (item) {
          if (item === '' || item === null || item === undefined) return;
          params.push(encodeURIComponent(key) + '=' + encodeURIComponent(String(item)));
        });
        return;
      }
      params.push(encodeURIComponent(key) + '=' + encodeURIComponent(String(value)));
    });
    var base = BASE + datasetPath(id) + '/export';
    return params.length ? base + '?' + params.join('&') : base;
  }

  TNX.api = {
    health: health,
    listDatasets: listDatasets,
    getDataset: getDataset,
    deleteDataset: deleteDataset,
    upload: upload,
    importDb: importDb,
    loadDemo: loadDemo,
    filters: filters,
    query: query,
    exportUrl: exportUrl
  };
})(typeof window !== 'undefined' ? window : this);
