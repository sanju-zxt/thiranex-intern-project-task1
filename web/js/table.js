/* table.js — sticky-header data table with sort, search and pagination.
 *
 * Classic script (no modules, no bundler). Publishes window.TNX.table.
 * Every cell is written with textContent: no HTML is ever parsed from data.
 */
(function (global) {
  "use strict";

  var TNX = (global.TNX = global.TNX || {});

  var PAGE_SIZE = 10;

  /** camel_case -> human label. */
  var LABELS = {
    order_date: "Order date",
    order_id: "Order ID",
    product: "Product",
    category: "Category",
    region: "Region",
    channel: "Channel",
    quantity: "Qty",
    revenue: "Revenue",
    profit: "Profit",
    cost: "Cost",
    unit_price: "Unit price",
    discount: "Discount",
    customer_id: "Customer ID",
    customer_name: "Customer",
    segment: "Segment"
  };

  /** Columns that are money, and columns that are counts. */
  var MONEY = { revenue: true, profit: true, cost: true, unit_price: true };
  var COUNTS = { quantity: true, orders: true, units: true };
  var SYMBOLS = { INR: "\u20B9", USD: "$", EUR: "\u20AC", GBP: "\u00A3", JPY: "\u00A5", AED: "AED ", SGD: "S$", AUD: "A$", CAD: "C$" };

  var view = { columns: [], rows: [], currency: "INR", loadedTotal: 0, search: "", sortKey: "order_date", sortDir: -1, page: 0 };
  var hookedSearch = null;
  var hookedPrev = null;
  var hookedNext = null;
  var intFormatter = null;

  /* ------------------------------------------------------------- utilities */

  function byId(id) {
    return global.document ? global.document.getElementById(id) : null;
  }

  function num(value) {
    var n = typeof value === "number" ? value : parseFloat(value);
    return isFinite(n) ? n : 0;
  }

  function inFormatter() {
    if (!intFormatter) {
      try {
        intFormatter = new Intl.NumberFormat("en-IN", { maximumFractionDigits: 0 });
      } catch (err) {
        intFormatter = { format: function (v) { return String(Math.round(v)); } };
      }
    }
    return intFormatter;
  }

  function symbolFor(currency) {
    var code = String(currency || "INR").toUpperCase();
    return Object.prototype.hasOwnProperty.call(SYMBOLS, code) ? SYMBOLS[code] : code + " ";
  }

  /** Fallback money: symbol + Indian grouping, always 2 decimals. */
  function fallbackMoney(value, currency) {
    var n = num(value);
    var fixed = Math.abs(n).toFixed(2).split(".");
    return (n < 0 ? "-" : "") + symbolFor(currency) + inFormatter().format(parseInt(fixed[0], 10) || 0) + "." + fixed[1];
  }

  /** Call a TNX.fmt helper when present, else use the local fallback. */
  function fmtVia(name, args, fallback) {
    var fmt = TNX.fmt;
    if (fmt && typeof fmt[name] === "function") {
      try {
        var out = fmt[name].apply(fmt, args);
        if (out !== undefined && out !== null && String(out) !== "") return String(out);
      } catch (err) { /* fall through */ }
    }
    return fallback;
  }

  function labelFor(key) {
    if (Object.prototype.hasOwnProperty.call(LABELS, key)) return LABELS[key];
    var spaced = String(key).replace(/_/g, " ");
    return spaced.charAt(0).toUpperCase() + spaced.slice(1);
  }

  function isNumeric(key) {
    return !!(MONEY[key] || COUNTS[key]);
  }

  /** Render one cell as display text (never HTML). */
  function cellText(value, key) {
    if (value === null || value === undefined || value === "") return "\u2014";
    if (MONEY[key]) return fmtVia("money", [num(value), view.currency], fallbackMoney(value, view.currency));
    if (COUNTS[key]) return fmtVia("int", [num(value)], inFormatter().format(Math.round(num(value))));
    if (key === "order_date" || key === "date") return fmtVia("date", [value], String(value));
    return String(value);
  }

  /**
   * Resolve the element that should receive <tr> children. Handles the
   * <thead>/<tbody> markup the contract implies, and degrades gracefully when
   * a plain container is supplied instead.
   */
  function rowsHost(el, kind) {
    if (!el) return null;
    var tag = String(el.tagName || "").toUpperCase();
    if (tag === "THEAD" || tag === "TBODY" || tag === "TFOOT") return el;
    var table = el;
    if (tag !== "TABLE") {
      table = null;
      for (var i = 0; i < el.children.length; i++) {
        if (String(el.children[i].tagName || "").toUpperCase() === "TABLE") { table = el.children[i]; break; }
      }
      if (!table) {
        el.textContent = "";
        table = global.document.createElement("table");
        table.className = "tnx-table";
        el.appendChild(table);
      }
    }
    var section = table.querySelector ? table.querySelector(kind === "head" ? "thead" : "tbody") : null;
    if (!section) {
      section = global.document.createElement(kind === "head" ? "thead" : "tbody");
      table.appendChild(section);
    }
    return section;
  }

  /* ---------------------------------------------------------------- sorting */

  function filteredRows() {
    var term = String(view.search || "").trim().toLowerCase();
    if (!term) return view.rows;
    return view.rows.filter(function (row) {
      for (var i = 0; i < row.cells.length; i++) {
        var raw = row.cells[i];
        if (raw === null || raw === undefined) continue;
        if (String(raw).toLowerCase().indexOf(term) !== -1) return true;
      }
      return false;
    });
  }

  function compare(a, b, keyIndex, key, dir) {
    var av = a.cells[keyIndex];
    var bv = b.cells[keyIndex];
    var cmp;
    var aEmpty = av === null || av === undefined || av === "";
    var bEmpty = bv === null || bv === undefined || bv === "";
    if (aEmpty && bEmpty) cmp = 0;
    else if (aEmpty) cmp = 1;
    else if (bEmpty) cmp = -1;
    else if (isNumeric(key) || (typeof av === "number" && typeof bv === "number")) {
      cmp = num(av) - num(bv);
    } else {
      cmp = String(av).localeCompare(String(bv), undefined, { numeric: true, sensitivity: "base" });
    }
    if (cmp === 0) cmp = a.order - b.order; // stable
    return dir < 0 ? -cmp : cmp;
  }

  function sortedRows(rows) {
    var keyIndex = view.columns.indexOf(view.sortKey);
    if (keyIndex < 0) return rows;
    var copy = rows.slice();
    copy.sort(function (a, b) { return compare(a, b, keyIndex, view.sortKey, view.sortDir); });
    return copy;
  }

  /* ----------------------------------------------------------------- paint */

  function paintHead(host) {
    host.textContent = "";
    var tr = global.document.createElement("tr");
    view.columns.forEach(function (key) {
      var th = global.document.createElement("th");
      th.scope = "col";
      th.className = isNumeric(key) ? "num" : "";
      th.tabIndex = 0;
      th.setAttribute("role", "columnheader");
      var active = key === view.sortKey;
      th.setAttribute("aria-sort", active ? (view.sortDir < 0 ? "descending" : "ascending") : "none");
      var arrow = active ? (view.sortDir < 0 ? " \u25BE" : " \u25B4") : "";
      th.textContent = labelFor(key) + arrow;
      th.title = "Sort by " + labelFor(key);
      function toggle() {
        if (view.sortKey === key) view.sortDir = -view.sortDir;
        else { view.sortKey = key; view.sortDir = 1; }
        view.page = 0;
        paint();
      }
      th.addEventListener("click", toggle);
      th.addEventListener("keydown", function (ev) {
        if (ev.key === "Enter" || ev.key === " " || ev.key === "Spacebar") {
          ev.preventDefault();
          toggle();
        }
      });
      tr.appendChild(th);
    });
    host.appendChild(tr);
  }

  function paintBody(host, rows) {
    host.textContent = "";
    if (!rows.length) {
      var emptyTr = global.document.createElement("tr");
      var td = global.document.createElement("td");
      td.colSpan = Math.max(1, view.columns.length);
      td.className = "empty";
      td.textContent = "No rows match these filters.";
      emptyTr.appendChild(td);
      host.appendChild(emptyTr);
      return;
    }
    rows.forEach(function (row) {
      var tr = global.document.createElement("tr");
      view.columns.forEach(function (key, index) {
        var cell = global.document.createElement("td");
        cell.className = isNumeric(key) ? "num" : "";
        cell.textContent = cellText(row.cells[index], key);
        tr.appendChild(cell);
      });
      host.appendChild(tr);
    });
  }

  function setDisabled(button, flag) {
    if (!button) return;
    button.disabled = !!flag;
    button.setAttribute("aria-disabled", flag ? "true" : "false");
    if (flag) button.classList.add("is-disabled");
    else button.classList.remove("is-disabled");
  }

  function paintPager(total, start, shown) {
    var pages = Math.max(1, Math.ceil(total / PAGE_SIZE));
    var info = byId("tableInfo");
    if (info) {
      info.textContent = total ? start + 1 + "\u2013" + (start + shown) + " of " + total : "0 of 0";
      info.title = view.loadedTotal > total
        ? inFormatter().format(view.loadedTotal) + " rows match these filters; the API returns the first " + total
        : "";
    }
    setDisabled(byId("tablePrev"), view.page <= 0 || total === 0);
    setDisabled(byId("tableNext"), view.page >= pages - 1 || total === 0);
  }

  /** Repaint header, body and pager from the stored payload + view state. */
  function paint() {
    var headHost = rowsHost(byId("tableHead"), "head");
    var bodyHost = rowsHost(byId("tableBody"), "body");
    var rows = sortedRows(filteredRows());
    var total = rows.length;
    var pages = Math.max(1, Math.ceil(total / PAGE_SIZE));
    if (view.page > pages - 1) view.page = pages - 1;
    if (view.page < 0) view.page = 0;
    var start = view.page * PAGE_SIZE;
    var slice = rows.slice(start, start + PAGE_SIZE);
    if (headHost) paintHead(headHost);
    if (bodyHost) paintBody(bodyHost, slice);
    paintPager(total, start, slice.length);
  }

  /* ----------------------------------------------------------------- hooks */

  function hookSearch() {
    var input = byId("tableSearch");
    if (!input || hookedSearch === input) return;
    hookedSearch = input;
    input.addEventListener("input", function () { setSearch(input.value); });
  }

  function hookPager() {
    var prev = byId("tablePrev");
    var next = byId("tableNext");
    if (prev && hookedPrev !== prev) {
      hookedPrev = prev;
      prev.addEventListener("click", function () {
        if (view.page > 0) { view.page -= 1; paint(); }
      });
    }
    if (next && hookedNext !== next) {
      hookedNext = next;
      next.addEventListener("click", function () {
        var total = sortedRows(filteredRows()).length;
        if (view.page < Math.ceil(total / PAGE_SIZE) - 1) { view.page += 1; paint(); }
      });
    }
  }

  /* ------------------------------------------------------------- public API */

  /** Render the table for one query payload. Reuses the current sort/search. */
  function render(payload, state) {
    var block = (payload && payload.table) || {};
    var rawColumns = Array.isArray(block.columns) ? block.columns : [];
    var columns = rawColumns.filter(function (key) { return typeof key === "string" && key; });
    var rows = (Array.isArray(block.rows) ? block.rows : []).filter(Array.isArray);

    view.columns = columns;
    view.rows = rows.map(function (cells, order) { return { cells: cells, order: order }; });
    view.currency = (state && state.dataset && state.dataset.currency) || "INR";
    view.loadedTotal = num(block.total);
    var input = byId("tableSearch");
    if (input && typeof input.value === "string") view.search = input.value;
    if (columns.indexOf(view.sortKey) < 0) {
      view.sortKey = columns.length ? columns[0] : "";
      view.sortDir = -1;
    }
    view.page = 0;
    hookSearch();
    hookPager();
    paint();
  }

  /** Apply a search term (keeps the #tableSearch input in sync). */
  function setSearch(text) {
    view.search = String(text === null || text === undefined ? "" : text);
    var input = byId("tableSearch");
    if (input && input.value !== view.search) input.value = view.search;
    view.page = 0;
    paint();
  }

  /** Clear the table and its stored state. */
  function destroy() {
    view = { columns: [], rows: [], currency: "INR", loadedTotal: 0, search: "", sortKey: "order_date", sortDir: -1, page: 0 };
    var headHost = rowsHost(byId("tableHead"), "head");
    var bodyHost = rowsHost(byId("tableBody"), "body");
    if (headHost) headHost.textContent = "";
    if (bodyHost) bodyHost.textContent = "";
    var info = byId("tableInfo");
    if (info) { info.textContent = ""; info.title = ""; }
    setDisabled(byId("tablePrev"), true);
    setDisabled(byId("tableNext"), true);
  }

  TNX.table = { render: render, setSearch: setSearch, destroy: destroy };
})(window);
