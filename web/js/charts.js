/* charts.js — KPI cards + the eight ECharts panels.
 *
 * Classic script (no modules, no bundler). Publishes window.TNX.charts.
 * Loaded after vendor/echarts.min.js. Nothing at module scope touches the DOM,
 * so the file is safe to include before the markup exists.
 */
(function (global) {
  "use strict";

  var TNX = (global.TNX = global.TNX || {});

  /** Contract palette, used in this order. */
  var PALETTE = ["#4F8CFF", "#22D3EE", "#34D399", "#FBBF24", "#A78BFA", "#F87171", "#60A5FA", "#F472B6"];
  var MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  var SYMBOLS = { INR: "\u20B9", USD: "$", EUR: "\u20AC", GBP: "\u00A3", JPY: "\u00A5", AED: "AED ", SGD: "S$", AUD: "A$", CAD: "C$" };

  /** One live ECharts instance per chart element. */
  var instances = new Map();
  var resizeHooked = false;
  var resizeTimer = null;
  var intFmt = null;
  var moneyFmt = null;

  /* ------------------------------------------------------------ primitives */

  function byId(id) {
    return global.document ? global.document.getElementById(id) : null;
  }

  function num(value) {
    var n = typeof value === "number" ? value : parseFloat(value);
    return isFinite(n) ? n : 0;
  }

  function arr(value) {
    return Array.isArray(value) ? value : [];
  }

  function has(obj, key) {
    return Object.prototype.hasOwnProperty.call(obj, key);
  }

  /** Copy own keys of `extra` onto `base` (shallow, in place). */
  function merge(base, extra) {
    if (!extra) return base;
    for (var key in extra) if (has(extra, key)) base[key] = extra[key];
    return base;
  }

  /** HTML-escape any dynamic text before it goes into an HTML string. */
  function esc(value) {
    return String(value === null || value === undefined ? "" : value).replace(/[&<>"']/g, function (ch) {
      return ch === "&" ? "&amp;" : ch === "<" ? "&lt;" : ch === ">" ? "&gt;" : ch === '"' ? "&quot;" : "&#39;";
    });
  }

  /** "#4F8CFF" + alpha -> "rgba(79,140,255,a)". */
  function hexA(hex, alpha) {
    var h = String(hex || "").replace("#", "");
    if (h.length === 3) h = h.charAt(0) + h.charAt(0) + h.charAt(1) + h.charAt(1) + h.charAt(2) + h.charAt(2);
    var n = parseInt(h, 16);
    if (!isFinite(n)) return "rgba(79,140,255," + alpha + ")";
    return "rgba(" + ((n >> 16) & 255) + "," + ((n >> 8) & 255) + "," + (n & 255) + "," + alpha + ")";
  }

  /** Relative luminance, used to pick readable ink on a filled shape. */
  function inkOn(hex) {
    var h = String(hex || "").replace("#", "");
    var n = parseInt(h, 16);
    if (!isFinite(n)) return "#FFFFFF";
    var rgb = [((n >> 16) & 255) / 255, ((n >> 8) & 255) / 255, (n & 255) / 255].map(function (c) {
      return c <= 0.03928 ? c / 12.92 : Math.pow((c + 0.055) / 1.055, 2.4);
    });
    var lum = 0.2126 * rgb[0] + 0.7152 * rgb[1] + 0.0722 * rgb[2];
    return lum > 0.18 ? "#0B0F14" : "#FFFFFF";
  }

  function symbolFor(currency) {
    var code = String(currency || "INR").toUpperCase();
    return has(SYMBOLS, code) ? SYMBOLS[code] : code + " ";
  }

  function trimZeros(text) {
    return String(text).replace(/\.0+$/, "").replace(/(\.\d*?)0+$/, "$1");
  }

  /* --------------------------------------------------- number formatting */

  function inFormatter(min, max) {
    try {
      return new Intl.NumberFormat("en-IN", { minimumFractionDigits: min, maximumFractionDigits: max });
    } catch (err) {
      return { format: function (v) { return String(min ? v.toFixed(min) : Math.round(v)); } };
    }
  }

  /** Fallback int formatting when TNX.fmt is missing. */
  function fallbackInt(value) {
    intFmt = intFmt || inFormatter(0, 0);
    return intFmt.format(Math.round(num(value)));
  }

  /** Fallback money formatting when TNX.fmt is missing. */
  function fallbackMoney(value, currency) {
    moneyFmt = moneyFmt || inFormatter(2, 2);
    var n = num(value);
    return (n < 0 ? "-" : "") + symbolFor(currency) + moneyFmt.format(Math.abs(n));
  }

  /** Fallback Indian-grouped short form: 1.24Cr / 8.4L / 12.3K. */
  function fallbackCompact(value, currency) {
    var n = num(value);
    var a = Math.abs(n);
    var sign = n < 0 ? "-" : "";
    var sym = symbolFor(currency);
    if (a >= 1e7) return sign + sym + trimZeros((a / 1e7).toFixed(a >= 1e8 ? 0 : 2)) + "Cr";
    if (a >= 1e5) return sign + sym + trimZeros((a / 1e5).toFixed(a >= 1e6 ? 0 : 1)) + "L";
    if (a >= 1e3) return sign + sym + trimZeros((a / 1e3).toFixed(a >= 1e4 ? 0 : 1)) + "K";
    if (a === 0) return sym + "0";
    return sign + sym + trimZeros(a.toFixed(a < 10 ? 1 : 0));
  }

  /** Call a TNX.fmt helper when it exists, otherwise use the local fallback. */
  function fmtVia(name, args, fallback) {
    var fmt = TNX.fmt;
    if (fmt && typeof fmt[name] === "function") {
      try {
        var out = fmt[name].apply(fmt, args);
        if (out !== undefined && out !== null && String(out) !== "") return String(out);
      } catch (err) { /* fall through to the local formatter */ }
    }
    return fallback;
  }

  function pct1(value) {
    return (Math.round(num(value) * 10) / 10).toFixed(1) + "%";
  }

  /** "2024-03" -> "Mar 24", "2024-03-07" -> "Mar 7", "2024-Q1" -> "Q1 24". */
  function shortPeriod(value) {
    var s = String(value === null || value === undefined ? "" : value);
    var month = /^(\d{4})-(\d{2})$/.exec(s);
    if (month) {
      var mi = parseInt(month[2], 10) - 1;
      return mi >= 0 && mi < 12 ? MONTHS[mi] + " " + month[1].slice(2) : s;
    }
    var day = /^(\d{4})-(\d{2})-(\d{2})$/.exec(s);
    if (day) {
      var di = parseInt(day[2], 10) - 1;
      return (di >= 0 && di < 12 ? MONTHS[di] + " " : "") + parseInt(day[3], 10);
    }
    var quarter = /^(\d{4})-Q([1-4])$/.exec(s);
    if (quarter) return "Q" + quarter[2] + " " + quarter[1].slice(2);
    return s;
  }

  /** Cut a label to `max` characters with an ellipsis. */
  function truncate(value, max) {
    var s = String(value === null || value === undefined ? "" : value).trim() || "Unspecified";
    return s.length > max ? s.slice(0, Math.max(1, max - 1)).trim() + "\u2026" : s;
  }

  /* ----------------------------------------------------------- theme tokens */

  /** Read the live theme from <html data-theme>; defaults to dark. */
  function themeTokens() {
    var root = global.document ? global.document.documentElement : null;
    var light = !!(root && root.dataset && root.dataset.theme === "light");
    return {
      light: light,
      text: light ? "#0F172A" : "#E6EDF5",
      muted: light ? "#5A6B80" : "#8B9AAB",
      axisText: light ? "#5A6B80" : "#8B9AAB",
      split: light ? "#DCE3EE" : "#1E2733",
      axisLine: light ? "#DCE3EE" : "#1E2733",
      panel: light ? "#FFFFFF" : "#172029",
      border: light ? "#DCE3EE" : "#1E2733",
      shadow: light ? "rgba(15,23,42,.16)" : "rgba(0,0,0,.5)",
      tooltipShadow: light ? "0 8px 24px rgba(15,23,42,.14)" : "0 10px 30px rgba(0,0,0,.45)",
      heat: light
        ? ["#EEF3FB", "#C7DBFF", "#8FB6FF", "#4F8CFF", "#22D3EE"]
        : ["#0E1723", "#16304F", "#24568F", "#4F8CFF", "#22D3EE"]
    };
  }

  /** Build the per-render formatting environment (theme + currency aware). */
  function makeEnv(state) {
    var currency = (state && state.dataset && state.dataset.currency) || "INR";
    return {
      currency: currency,
      t: themeTokens(),
      money: function (v) { return fmtVia("money", [num(v), currency], fallbackMoney(v, currency)); },
      compact: function (v) { return fmtVia("compact", [num(v), currency], fallbackCompact(v, currency)); },
      int: function (v) { return fmtVia("int", [num(v)], fallbackInt(v)); }
    };
  }

  /* --------------------------------------------------------- shared styles */

  function tooltipBase(t) {
    return {
      backgroundColor: t.panel,
      borderColor: t.border,
      borderWidth: 1,
      padding: [8, 10],
      confine: true,
      textStyle: { color: t.text, fontSize: 12 },
      extraCssText: "border-radius:10px;box-shadow:" + t.tooltipShadow + ";"
    };
  }

  function legend(t, extra) {
    return merge({
      top: 0,
      right: 4,
      icon: "roundRect",
      itemWidth: 10,
      itemHeight: 10,
      itemGap: 14,
      textStyle: { color: t.muted, fontSize: 11 }
    }, extra);
  }

  function catAxis(t, data, extra) {
    return merge({
      type: "category",
      data: data,
      axisLine: { lineStyle: { color: t.axisLine } },
      axisTick: { show: false },
      axisLabel: { color: t.axisText, fontSize: 11 },
      splitLine: { show: false }
    }, extra);
  }

  function valueAxis(t, formatter, extra) {
    return merge({
      type: "value",
      axisLine: { show: false },
      axisTick: { show: false },
      axisLabel: { color: t.axisText, fontSize: 11, formatter: formatter },
      splitLine: { show: true, lineStyle: { color: t.split, type: "dashed", width: 1 } }
    }, extra);
  }

  /** Vertical linear gradient, degrading to a flat colour without echarts.graphic. */
  function verticalGradient(stops) {
    var graphic = global.echarts && global.echarts.graphic;
    if (graphic && typeof graphic.LinearGradient === "function") {
      return new graphic.LinearGradient(0, 0, 0, 1, stops);
    }
    return stops[stops.length - 1].color;
  }

  /** A centred "no data" panel instead of an empty chart. */
  function emptyOption(t, text) {
    return {
      backgroundColor: "transparent",
      animation: false,
      graphic: {
        elements: [{
          type: "text",
          left: "center",
          top: "middle",
          style: { text: text, fill: t.muted, font: "500 12px system-ui, sans-serif", textAlign: "center" }
        }]
      },
      series: []
    };
  }

  /* ------------------------------------------------------------- tooltips */

  function tooltipRow(t, color, label, value) {
    return '<div style="display:flex;align-items:center;gap:8px;font:500 12px/1.7 system-ui,sans-serif">'
      + '<span style="width:8px;height:8px;border-radius:50%;flex:none;background:' + esc(color) + '"></span>'
      + '<span style="color:' + esc(t.muted) + '">' + esc(label) + "</span>"
      + '<span style="margin-left:auto;padding-left:14px;color:' + esc(t.text) + '">' + esc(value) + "</span></div>";
  }

  /** Axis-trigger tooltip: one money row per series at the hovered period. */
  function axisMoneyTooltip(t, env) {
    return function (params) {
      var list = arr(params);
      if (!list.length) return "";
      var head = list[0].axisValueLabel || list[0].name || "";
      var html = '<div style="font:600 12px/1.5 system-ui,sans-serif;color:' + esc(t.text) + ';margin-bottom:4px">' + esc(head) + "</div>";
      for (var i = 0; i < list.length; i++) {
        html += tooltipRow(t, list[i].color, list[i].seriesName, env.money(list[i].value));
      }
      return html;
    };
  }

  /* ------------------------------------------------------------ KPI cards */

  /** 120x28 inline-SVG sparkline from the trend revenue series. */
  function sparkline(values, uid) {
    var vals = [];
    for (var i = 0; i < values.length; i++) {
      if (isFinite(num(values[i]))) vals.push(num(values[i]));
    }
    if (vals.length < 2) return "";
    var w = 120, h = 28, padX = 1.5, padY = 4;
    var min = Math.min.apply(null, vals);
    var max = Math.max.apply(null, vals);
    var span = max - min || Math.abs(max) || 1;
    var step = (w - padX * 2) / (vals.length - 1);
    var pts = [];
    for (var j = 0; j < vals.length; j++) {
      var x = padX + j * step;
      var y = h - padY - ((vals[j] - min) / span) * (h - padY * 2);
      pts.push([Math.round(x * 100) / 100, Math.round(y * 100) / 100]);
    }
    var line = pts.map(function (p, idx) { return (idx ? "L" : "M") + p[0] + " " + p[1]; }).join(" ");
    var area = line + " L" + pts[pts.length - 1][0] + " " + (h - padY) + " L" + pts[0][0] + " " + (h - padY) + " Z";
    var strokeId = "tnxSpark" + uid;
    var fillId = "tnxSparkFill" + uid;
    return '<svg class="spark" width="120" height="28" viewBox="0 0 120 28" preserveAspectRatio="none" aria-hidden="true" focusable="false">'
      + "<defs>"
      + '<linearGradient id="' + strokeId + '" x1="0" y1="0" x2="1" y2="0">'
      + '<stop offset="0%" stop-color="' + PALETTE[0] + '"/>'
      + '<stop offset="100%" stop-color="' + PALETTE[1] + '"/></linearGradient>'
      + '<linearGradient id="' + fillId + '" x1="0" y1="0" x2="0" y2="1">'
      + '<stop offset="0%" stop-color="' + PALETTE[0] + '" stop-opacity="0.30"/>'
      + '<stop offset="100%" stop-color="' + PALETTE[0] + '" stop-opacity="0"/></linearGradient>'
      + "</defs>"
      + '<path d="' + area + '" fill="url(#' + fillId + ')"/>'
      + '<path d="' + line + '" fill="none" stroke="url(#' + strokeId + ')" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" vector-effect="non-scaling-stroke"/>'
      + "</svg>";
  }

  /** Delta chip: up/down/flat class + "+12.4%" / "-3.1%" / em dash. */
  function deltaChip(value, suffix) {
    if (value === null || value === undefined || value === "") return { cls: "flat", text: "\u2014" };
    var v = num(value);
    if (Math.abs(v) < 0.05) return { cls: "flat", text: "\u2014" };
    return {
      cls: v > 0 ? "up" : "down",
      text: (v > 0 ? "+" : "-") + Math.abs(v).toFixed(1) + (suffix || "%")
    };
  }

  /** Paint the six KPI cards into #kpiGrid as self-contained, escaped HTML. */
  function renderKpis(payload, env) {
    var host = byId("kpiGrid");
    if (!host) return;
    var kpis = (payload && payload.kpis) || {};
    var deltas = kpis.deltas || {};
    var trend = arr(payload && payload.trend).map(function (row) { return num(row && row.revenue); });

    var cards = [
      { label: "Revenue", value: env.compact(kpis.revenue), delta: deltas.revenue },
      { label: "Orders", value: env.int(kpis.orders), delta: deltas.orders, sub: env.int(kpis.customers) + " customers" },
      { label: "Units sold", value: env.int(kpis.units), delta: deltas.units },
      { label: "Avg order value", value: env.compact(kpis.aov), delta: deltas.aov },
      { label: "Profit", value: env.compact(kpis.profit), delta: deltas.profit },
      {
        label: "Margin",
        value: pct1(num(kpis.margin) * 100),
        delta: deltas.margin,
        suffix: " pts",
        sub: "avg discount " + pct1(num(kpis.discount_rate) * 100)
      }
    ];

    var html = cards.map(function (card, index) {
      var delta = deltaChip(card.delta, card.suffix);
      return '<article class="kpi-card">'
        + '<div class="kpi-label">' + esc(card.label) + "</div>"
        + '<div class="kpi-value">' + esc(card.value) + "</div>"
        + '<div class="kpi-delta ' + delta.cls + '" title="Change vs the previous period">' + esc(delta.text) + "</div>"
        + (card.sub ? '<div class="kpi-sub">' + esc(card.sub) + "</div>" : "")
        + sparkline(trend, index)
        + "</article>";
    }).join("");

    host.innerHTML = html;
  }

  /* -------------------------------------------------------- option builders */

  /** Revenue area + profit line over the trend periods. */
  function trendOption(payload, env) {
    var rows = arr(payload.trend).filter(function (r) { return r && typeof r === "object"; });
    if (!rows.length) return emptyOption(env.t, "No trend data for these filters");
    var t = env.t;
    var periods = rows.map(function (r) { return shortPeriod(r.period); });
    var revenue = rows.map(function (r) { return num(r.revenue); });
    var profit = rows.map(function (r) { return num(r.profit); });

    return {
      backgroundColor: "transparent",
      animationDuration: 420,
      grid: { left: 4, right: 12, top: 34, bottom: 4, containLabel: true },
      legend: legend(t, { right: 4, top: 0, data: ["Revenue", "Profit"] }),
      tooltip: merge(tooltipBase(t), {
        trigger: "axis",
        axisPointer: { type: "line", lineStyle: { color: t.axisLine, width: 1 } },
        formatter: axisMoneyTooltip(t, env)
      }),
      xAxis: catAxis(t, periods, {
        boundaryGap: false,
        axisLabel: { color: t.axisText, fontSize: 11, hideOverlap: true }
      }),
      yAxis: valueAxis(t, function (v) { return env.compact(v); }),
      series: [
        {
          name: "Revenue",
          type: "line",
          smooth: 0.24,
          showSymbol: false,
          symbol: "circle",
          symbolSize: 6,
          lineStyle: { width: 2.6, color: PALETTE[0] },
          itemStyle: { color: PALETTE[0] },
          areaStyle: {
            color: verticalGradient([
              { offset: 0, color: hexA(PALETTE[0], 0.34) },
              { offset: 1, color: hexA(PALETTE[0], 0.02) }
            ])
          },
          emphasis: { focus: "series" },
          data: revenue
        },
        {
          name: "Profit",
          type: "line",
          smooth: 0.24,
          showSymbol: false,
          symbol: "circle",
          symbolSize: 5,
          lineStyle: { width: 1.4, color: PALETTE[1] },
          itemStyle: { color: PALETTE[1] },
          emphasis: { focus: "series" },
          data: profit
        }
      ]
    };
  }

  /** Revenue-share donut, top 6 categories + Other, total in the hole. */
  function categoryOption(payload, env) {
    var t = env.t;
    var items = arr(payload.categories).map(function (r) {
      return { label: String((r && r.label) || "Unspecified"), revenue: num(r && r.revenue) };
    }).filter(function (r) { return r.revenue > 0; });
    if (!items.length) return emptyOption(t, "No category revenue for these filters");
    items.sort(function (a, b) { return b.revenue - a.revenue; });

    var total = items.reduce(function (sum, r) { return sum + r.revenue; }, 0);
    var head = items.slice(0, 6);
    var tail = items.slice(6);
    var data = head.map(function (r, i) {
      return { name: r.label, value: Math.round(r.revenue * 100) / 100, itemStyle: { color: PALETTE[i % PALETTE.length] } };
    });
    if (tail.length) {
      var other = tail.reduce(function (sum, r) { return sum + r.revenue; }, 0);
      data.push({
        name: "Other (" + tail.length + ")",
        value: Math.round(other * 100) / 100,
        itemStyle: { color: hexA(t.muted, 0.45) }
      });
    }

    return {
      backgroundColor: "transparent",
      animationDuration: 420,
      tooltip: merge(tooltipBase(t), {
        trigger: "item",
        formatter: function (p) {
          return '<div style="font:600 12px/1.5 system-ui,sans-serif;color:' + esc(t.text) + ';margin-bottom:2px">'
            + esc(p.name) + "</div>"
            + '<div style="font:500 12px/1.6 system-ui,sans-serif;color:' + esc(t.muted) + '">'
            + esc(env.money(p.value)) + " \u00b7 " + esc(pct1(p.percent)) + "</div>";
        }
      }),
      legend: legend(t, { top: "auto", bottom: 0, left: "center", right: "auto", itemGap: 12 }),
      graphic: {
        elements: [
          {
            type: "text", left: "center", top: "37%",
            style: { text: env.compact(total), fill: t.text, font: "600 18px system-ui, sans-serif", textAlign: "center" }
          },
          {
            type: "text", left: "center", top: "47%",
            style: { text: "total revenue", fill: t.muted, font: "500 11px system-ui, sans-serif", textAlign: "center" }
          }
        ]
      },
      series: [{
        type: "pie",
        radius: ["52%", "74%"],
        center: ["50%", "45%"],
        avoidLabelOverlap: true,
        label: { show: false },
        labelLine: { show: false },
        itemStyle: { borderColor: "transparent", borderWidth: 2, borderRadius: 4 },
        emphasis: { scale: true, scaleSize: 4, itemStyle: { shadowBlur: 12, shadowColor: t.shadow } },
        data: data
      }]
    };
  }

  /** Horizontal bars, best product on top, highest bar in full accent. */
  function productsOption(payload, env) {
    var t = env.t;
    var items = arr(payload.top_products).map(function (r) {
      return {
        label: truncate(r && r.product, 22),
        revenue: num(r && r.revenue),
        units: num(r && r.units),
        orders: num(r && r.orders)
      };
    }).filter(function (r) { return r.revenue > 0; });
    if (!items.length) return emptyOption(t, "No product revenue for these filters");
    items.sort(function (a, b) { return b.revenue - a.revenue; });
    items = items.slice(0, 8);

    var data = items.map(function (r, i) {
      return { value: r.revenue, itemStyle: { color: i === 0 ? PALETTE[0] : hexA(PALETTE[0], 0.32) } };
    });

    return {
      backgroundColor: "transparent",
      animationDuration: 420,
      grid: { left: 4, right: 62, top: 8, bottom: 4, containLabel: true },
      tooltip: merge(tooltipBase(t), {
        trigger: "item",
        formatter: function (p) {
          var row = items[p.dataIndex] || { units: 0, orders: 0 };
          return '<div style="font:600 12px/1.5 system-ui,sans-serif;color:' + esc(t.text) + ';margin-bottom:2px">'
            + esc(row.label) + "</div>"
            + '<div style="font:500 12px/1.6 system-ui,sans-serif;color:' + esc(t.muted) + '">'
            + esc(env.money(p.value)) + "</div>"
            + '<div style="font:500 11px/1.6 system-ui,sans-serif;color:' + esc(t.muted) + '">'
            + esc(env.int(row.units)) + " units \u00b7 " + esc(env.int(row.orders)) + " orders</div>";
        }
      }),
      xAxis: valueAxis(t, function (v) { return env.compact(v); }, {
        axisLabel: { color: t.axisText, fontSize: 10, formatter: function (v) { return env.compact(v); } }
      }),
      yAxis: catAxis(t, items.map(function (r) { return r.label; }), {
        inverse: true,
        axisLine: { show: false },
        axisLabel: { color: t.text, fontSize: 11, width: 150, overflow: "truncate" }
      }),
      series: [{
        type: "bar",
        barWidth: "58%",
        itemStyle: { borderRadius: [0, 6, 6, 0] },
        label: {
          show: true,
          position: "right",
          distance: 6,
          color: t.muted,
          fontSize: 11,
          formatter: function (p) { return env.compact(p.value); }
        },
        emphasis: { itemStyle: { color: PALETTE[0] } },
        data: data
      }]
    };
  }

  /** Vertical revenue bars per region with rounded tops. */
  function regionOption(payload, env) {
    var t = env.t;
    var items = arr(payload.regions).map(function (r) {
      return { label: truncate(r && r.label, 14), revenue: num(r && r.revenue), orders: num(r && r.orders) };
    }).filter(function (r) { return r.revenue > 0; });
    if (!items.length) return emptyOption(t, "No regional revenue for these filters");

    return {
      backgroundColor: "transparent",
      animationDuration: 420,
      grid: { left: 4, right: 10, top: items.length <= 8 ? 26 : 10, bottom: 4, containLabel: true },
      tooltip: merge(tooltipBase(t), {
        trigger: "axis",
        axisPointer: { type: "shadow", shadowStyle: { color: hexA(t.muted, 0.08) } },
        formatter: function (params) {
          var list = arr(params);
          if (!list.length) return "";
          var row = items[list[0].dataIndex] || { orders: 0 };
          return '<div style="font:600 12px/1.5 system-ui,sans-serif;color:' + esc(t.text) + ';margin-bottom:2px">'
            + esc(row.label) + "</div>"
            + '<div style="font:500 12px/1.6 system-ui,sans-serif;color:' + esc(t.muted) + '">'
            + esc(env.money(list[0].value)) + " \u00b7 " + esc(env.int(row.orders)) + " orders</div>";
        }
      }),
      xAxis: catAxis(t, items.map(function (r) { return r.label; }), {
        axisLabel: { color: t.axisText, fontSize: 11, interval: 0, hideOverlap: true }
      }),
      yAxis: valueAxis(t, function (v) { return env.compact(v); }),
      series: [{
        type: "bar",
        barWidth: "52%",
        itemStyle: {
          borderRadius: [6, 6, 0, 0],
          color: verticalGradient([
            { offset: 0, color: PALETTE[0] },
            { offset: 1, color: hexA(PALETTE[0], 0.45) }
          ])
        },
        label: items.length <= 8 ? {
          show: true,
          position: "top",
          color: t.muted,
          fontSize: 10,
          formatter: function (p) { return env.compact(p.value); }
        } : { show: false },
        emphasis: { itemStyle: { color: PALETTE[0] } },
        data: items.map(function (r) { return r.revenue; })
      }]
    };
  }

  /** Channel mix as one 100% stacked-share bar (deliberately not radial, so it
   *  reads differently from the category donut next to it). */
  function channelOption(payload, env) {
    var t = env.t;
    var items = arr(payload.channels).map(function (r) {
      return { label: String((r && r.label) || "Unspecified"), revenue: num(r && r.revenue), orders: num(r && r.orders) };
    }).filter(function (r) { return r.revenue > 0; });
    if (!items.length) return emptyOption(t, "No channel revenue for these filters");
    items.sort(function (a, b) { return b.revenue - a.revenue; });

    var total = items.reduce(function (sum, r) { return sum + r.revenue; }, 0);
    if (total <= 0) return emptyOption(t, "No channel revenue for these filters");

    var byName = {};
    items.forEach(function (r, i) { byName[r.label] = { revenue: r.revenue, orders: r.orders, index: i }; });

    var series = items.map(function (r, i) {
      var share = Math.round((r.revenue / total) * 10000) / 100;
      var colour = PALETTE[i % PALETTE.length];
      return {
        name: r.label,
        type: "bar",
        stack: "share",
        barWidth: "34%",
        itemStyle: { color: colour, borderColor: "transparent", borderWidth: 3, borderRadius: 6 },
        label: {
          show: true,
          position: "inside",
          color: inkOn(colour),
          fontSize: 11,
          fontWeight: 600,
          formatter: function (p) { return p.value >= 12 ? Math.round(p.value) + "%" : ""; }
        },
        emphasis: { focus: "series" },
        data: [share]
      };
    });

    return {
      backgroundColor: "transparent",
      animationDuration: 420,
      grid: { left: 6, right: 10, top: 10, bottom: 46, containLabel: true },
      tooltip: merge(tooltipBase(t), {
        trigger: "item",
        formatter: function (p) {
          var row = byName[p.name] || { revenue: 0, orders: 0 };
          return '<div style="font:600 12px/1.5 system-ui,sans-serif;color:' + esc(t.text) + ';margin-bottom:2px">'
            + esc(p.name) + "</div>"
            + '<div style="font:500 12px/1.6 system-ui,sans-serif;color:' + esc(t.muted) + '">'
            + esc(env.money(row.revenue)) + " \u00b7 " + esc(pct1(p.value)) + " of revenue</div>"
            + '<div style="font:500 11px/1.6 system-ui,sans-serif;color:' + esc(t.muted) + '">'
            + esc(env.int(row.orders)) + " orders</div>";
        }
      }),
      legend: legend(t, {
        top: "auto",
        bottom: 0,
        left: "center",
        right: "auto",
        itemGap: 16,
        formatter: function (name) {
          var row = byName[name];
          return name + "  " + (row ? env.compact(row.revenue) : "");
        }
      }),
      xAxis: {
        type: "value",
        min: 0,
        max: 100,
        axisLine: { show: false },
        axisTick: { show: false },
        axisLabel: { color: t.axisText, fontSize: 10, formatter: "{value}%" },
        splitLine: { show: true, lineStyle: { color: t.split, type: "dashed" } }
      },
      yAxis: {
        type: "category",
        data: [""],
        axisLine: { show: false },
        axisTick: { show: false },
        axisLabel: { show: false },
        splitLine: { show: false }
      },
      series: series
    };
  }

  /** Mon..Sun bars, weekend muted so the working week reads first. */
  function weekdayOption(payload, env) {
    var t = env.t;
    var rows = arr(payload.weekday).filter(function (r) { return r && typeof r === "object"; });
    if (!rows.length) return emptyOption(t, "No weekday data for these filters");

    var labels = rows.map(function (r) { return String(r.label || ""); });
    var data = rows.map(function (r) {
      var weekend = labels.length === 7 && (r.label === "Sat" || r.label === "Sun");
      return {
        value: num(r.revenue),
        itemStyle: { color: weekend ? hexA(PALETTE[0], 0.3) : PALETTE[0], borderRadius: [6, 6, 0, 0] }
      };
    });

    return {
      backgroundColor: "transparent",
      animationDuration: 420,
      grid: { left: 4, right: 8, top: 22, bottom: 4, containLabel: true },
      tooltip: merge(tooltipBase(t), {
        trigger: "axis",
        axisPointer: { type: "shadow", shadowStyle: { color: hexA(t.muted, 0.08) } },
        formatter: function (params) {
          var list = arr(params);
          if (!list.length) return "";
          var row = rows[list[0].dataIndex] || { orders: 0 };
          return '<div style="font:600 12px/1.5 system-ui,sans-serif;color:' + esc(t.text) + ';margin-bottom:2px">'
            + esc(row.label) + "</div>"
            + '<div style="font:500 12px/1.6 system-ui,sans-serif;color:' + esc(t.muted) + '">'
            + esc(env.money(list[0].value)) + " \u00b7 " + esc(env.int(row.orders)) + " orders</div>";
        }
      }),
      xAxis: catAxis(t, labels, {
        axisLabel: { color: t.axisText, fontSize: 11, interval: 0 }
      }),
      yAxis: valueAxis(t, function (v) { return env.compact(v); }),
      series: [{
        type: "bar",
        barWidth: "56%",
        data: data,
        emphasis: { itemStyle: { color: PALETTE[0] } }
      }]
    };
  }

  /** Top-15 product bars + cumulative % line with an 80% marker. */
  function paretoOption(payload, env) {
    var t = env.t;
    var rows = arr(payload.pareto).map(function (r) {
      return { product: truncate(r && r.product, 16), revenue: num(r && r.revenue), cumulative: num(r && r.cumulative_pct) };
    }).filter(function (r) { return r.revenue > 0 || r.cumulative > 0; });
    if (!rows.length) return emptyOption(t, "No Pareto data for these filters");
    rows = rows.slice(0, 15);

    // cumulative_pct is documented as a percentage but tolerate a 0..1 fraction.
    var peak = rows.reduce(function (m, r) { return Math.max(m, r.cumulative); }, 0);
    var scale = peak > 0 && peak <= 1.0001 ? 100 : 1;
    var cumulative = rows.map(function (r) { return Math.round(r.cumulative * scale * 100) / 100; });

    return {
      backgroundColor: "transparent",
      animationDuration: 420,
      grid: { left: 4, right: 8, top: 34, bottom: 4, containLabel: true },
      legend: legend(t, { data: ["Revenue", "Cumulative %"], right: 4 }),
      tooltip: merge(tooltipBase(t), {
        trigger: "axis",
        axisPointer: { type: "line", lineStyle: { color: t.axisLine } },
        formatter: function (params) {
          var list = arr(params);
          if (!list.length) return "";
          var row = rows[list[0].dataIndex] || { product: "" };
          var html = '<div style="font:600 12px/1.5 system-ui,sans-serif;color:' + esc(t.text) + ';margin-bottom:2px">'
            + esc(row.product) + "</div>";
          for (var i = 0; i < list.length; i++) {
            var isLine = list[i].seriesName === "Cumulative %";
            html += tooltipRow(t, list[i].color, list[i].seriesName, isLine ? pct1(list[i].value) : env.money(list[i].value));
          }
          return html;
        }
      }),
      xAxis: catAxis(t, rows.map(function (r) { return r.product; }), {
        axisLabel: { color: t.axisText, fontSize: 10, interval: 0, rotate: 38, hideOverlap: false }
      }),
      yAxis: [
        valueAxis(t, function (v) { return env.compact(v); }),
        valueAxis(t, function (v) { return Math.round(v) + "%"; }, {
          min: 0,
          max: 100,
          splitLine: { show: false }
        })
      ],
      series: [
        {
          name: "Revenue",
          type: "bar",
          barWidth: "56%",
          itemStyle: { color: hexA(PALETTE[0], 0.85), borderRadius: [4, 4, 0, 0] },
          data: rows.map(function (r) { return r.revenue; })
        },
        {
          name: "Cumulative %",
          type: "line",
          yAxisIndex: 1,
          smooth: false,
          symbol: "circle",
          symbolSize: 5,
          lineStyle: { width: 2, color: PALETTE[3] },
          itemStyle: { color: PALETTE[3] },
          data: cumulative,
          markLine: {
            silent: true,
            symbol: "none",
            lineStyle: { color: PALETTE[5], type: "dashed", width: 1.2 },
            label: { show: true, position: "insideEndTop", formatter: "80%", color: t.muted, fontSize: 10 },
            data: [{ yAxis: 80 }]
          }
        }
      ]
    };
  }

  /** Period x category revenue heatmap with a money tooltip. */
  function heatmapOption(payload, env) {
    var t = env.t;
    var map = (payload && payload.heatmap) || {};
    var xs = arr(map.x);
    var ys = arr(map.y);
    var cells = arr(map.data).filter(function (d) { return Array.isArray(d) && d.length >= 3; });
    if (!xs.length || !ys.length || !cells.length) return emptyOption(t, "No heatmap data for these filters");

    var peak = cells.reduce(function (m, d) { return Math.max(m, num(d[2])); }, 0);
    var data = cells.map(function (d) { return [num(d[0]), num(d[1]), num(d[2])]; });

    return {
      backgroundColor: "transparent",
      animationDuration: 420,
      grid: { left: 4, right: 10, top: 8, bottom: 56, containLabel: true },
      tooltip: merge(tooltipBase(t), {
        trigger: "item",
        formatter: function (p) {
          var v = arr(p.value);
          var period = xs[v[0]] !== undefined ? xs[v[0]] : "";
          var category = ys[v[1]] !== undefined ? ys[v[1]] : "";
          return '<div style="font:600 12px/1.5 system-ui,sans-serif;color:' + esc(t.text) + ';margin-bottom:2px">'
            + esc(shortPeriod(period)) + "</div>"
            + '<div style="font:500 12px/1.6 system-ui,sans-serif;color:' + esc(t.muted) + '">'
            + esc(category) + " \u00b7 " + esc(env.money(v[2])) + "</div>";
        }
      }),
      xAxis: catAxis(t, xs.map(shortPeriod), {
        splitArea: { show: false },
        axisLabel: { color: t.axisText, fontSize: 10, hideOverlap: true, interval: "auto" }
      }),
      yAxis: catAxis(t, ys.map(function (y) { return truncate(y, 16); }), {
        splitArea: { show: false },
        axisLabel: { color: t.axisText, fontSize: 10, width: 110, overflow: "truncate" }
      }),
      visualMap: {
        min: 0,
        max: Math.max(1, peak),
        calculable: true,
        orient: "horizontal",
        left: "center",
        bottom: 0,
        itemWidth: 12,
        itemHeight: 110,
        inRange: { color: t.heat },
        textStyle: { color: t.muted, fontSize: 10 },
        formatter: function (v) { return env.compact(v); }
      },
      series: [{
        type: "heatmap",
        data: data,
        label: { show: false },
        itemStyle: { borderColor: "transparent", borderWidth: 2, borderRadius: 3 },
        emphasis: { itemStyle: { borderColor: t.text, borderWidth: 1 } }
      }]
    };
  }

  /* -------------------------------------------------------------- mounting */

  function showEmptyDiv(el, text) {
    if (!el) return;
    el.textContent = "";
    var box = global.document.createElement("div");
    box.className = "chart-empty";
    box.textContent = text;
    el.appendChild(box);
  }

  /** Init (or re-init) one chart element with a fresh option object. */
  function mountOne(id, option) {
    var el = byId(id);
    if (!el) return;
    var previous = instances.get(el);
    if (previous) {
      instances.delete(el);
      try { previous.dispose(); } catch (err) { /* already torn down */ }
    }
    if (!el.isConnected) return; // element left the DOM during a rapid filter change
    el.textContent = "";
    var chart = global.echarts.init(el, null, { renderer: "canvas" });
    chart.setOption(option);
    instances.set(el, chart);
  }

  function mountCharts(payload, env) {
    if (!global.echarts || typeof global.echarts.init !== "function") {
      ["chartTrend", "chartCategory", "chartProducts", "chartRegion", "chartChannel", "chartWeekday", "chartPareto", "chartHeatmap"]
        .forEach(function (id) { showEmptyDiv(byId(id), "Charts unavailable"); });
      return;
    }
    mountOne("chartTrend", trendOption(payload, env));
    mountOne("chartCategory", categoryOption(payload, env));
    mountOne("chartProducts", productsOption(payload, env));
    mountOne("chartRegion", regionOption(payload, env));
    mountOne("chartChannel", channelOption(payload, env));
    mountOne("chartWeekday", weekdayOption(payload, env));
    mountOne("chartPareto", paretoOption(payload, env));
    mountOne("chartHeatmap", heatmapOption(payload, env));
  }

  /* ---------------------------------------------------------- public API */

  /** Keep canvases crisp when the viewport changes (bound once, debounced). */
  function ensureResizeHook() {
    if (resizeHooked || !global.addEventListener) return;
    resizeHooked = true;
    global.addEventListener("resize", function () {
      if (resizeTimer) global.clearTimeout(resizeTimer);
      resizeTimer = global.setTimeout(function () {
        resizeTimer = null;
        resizeAll();
      }, 120);
    });
  }

  /** Resize every live chart; drop instances whose element left the DOM. */
  function resizeAll() {
    instances.forEach(function (chart, el) {
      if (!el || !el.isConnected) {
        try { chart.dispose(); } catch (err) { /* already gone */ }
        instances.delete(el);
        return;
      }
      try { chart.resize(); } catch (err) { /* ignore mid-animation resize races */ }
    });
  }

  /** Dispose every chart and clear the panels. */
  function destroyAll() {
    instances.forEach(function (chart) {
      try { chart.dispose(); } catch (err) { /* already gone */ }
    });
    instances.clear();
    ["chartTrend", "chartCategory", "chartProducts", "chartRegion", "chartChannel", "chartWeekday", "chartPareto", "chartHeatmap"]
      .forEach(function (id) {
        var el = byId(id);
        if (el) el.textContent = "";
      });
  }

  /** Render the KPI cards and all eight charts for one query payload. */
  function renderAll(payload, state) {
    ensureResizeHook();
    var data = payload && typeof payload === "object" ? payload : {};
    var env = makeEnv(state);
    renderKpis(data, env);
    mountCharts(data, env);
  }

  TNX.charts = { renderAll: renderAll, destroyAll: destroyAll, resizeAll: resizeAll };
})(window);
