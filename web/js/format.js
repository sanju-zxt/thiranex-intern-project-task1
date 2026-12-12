/* format.js — number, money, date and string helpers for the dashboard.
 *
 * Exposes window.TNX.fmt (see CONTRACT.md). Everything is defensive: bad or
 * missing input never throws, it degrades to an em dash.
 */
(function (global) {
  'use strict';

  var TNX = (global.TNX = global.TNX || {});

  var CURRENCY_SYMBOLS = {
    INR: '\u20B9', // ₹
    USD: '$',
    EUR: '\u20AC',
    GBP: '\u00A3',
    AED: 'AED ',
    SGD: 'S$',
    AUD: 'A$',
    CAD: 'C$',
    JPY: '\u00A5'
  };

  var MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun',
    'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];

  var HTML_ESCAPES = {
    '&': '&amp;',
    '<': '&lt;',
    '>': '&gt;',
    '"': '&quot;',
    "'": '&#39;'
  };

  /** Symbol for an ISO currency code, with a sane fallback. */
  function currencySymbol(currency) {
    var code = String(currency || 'INR').toUpperCase();
    return CURRENCY_SYMBOLS[code] || code + ' ';
  }

  /** Coerce anything to a finite number (fallback when impossible). */
  function num(value, fallback) {
    var n = typeof value === 'number' ? value : parseFloat(value);
    return isFinite(n) ? n : (fallback === undefined ? 0 : fallback);
  }

  /** True when the value cannot be formatted as a number at all. */
  function missing(value) {
    return value === null || value === undefined || value === '';
  }

  /** Indian-grouped number via Intl with a manual fallback. */
  function group(value, minFrac, maxFrac) {
    var n = num(value);
    try {
      return new Intl.NumberFormat('en-IN', {
        minimumFractionDigits: minFrac,
        maximumFractionDigits: maxFrac
      }).format(n);
    } catch (err) {
      return n.toFixed(maxFrac);
    }
  }

  /** Trim trailing zeros from a fixed string: "1.20" -> "1.2", "1.00" -> "1". */
  function trimZeros(text) {
    return text.indexOf('.') === -1 ? text : text.replace(/\.?0+$/, '');
  }

  /**
   * Full money value: "₹12,34,567" (no decimals from 1000 up), "₹850.5" below.
   * Sign is rendered before the symbol: "-₹1,200".
   */
  function money(value, currency) {
    var symbol = currencySymbol(currency);
    if (missing(value)) return symbol + '0';
    var n = num(value, NaN);
    if (!isFinite(n)) return symbol + '\u2014';
    var sign = n < 0 ? '-' : '';
    var abs = Math.abs(n);
    var digits = abs >= 1000 ? 0 : 2;
    return sign + symbol + group(abs, 0, digits);
  }

  /** Short money: ₹1.24 Cr, ₹8.5 L, ₹42.1 K, ₹850. */
  function compact(value, currency) {
    var symbol = currencySymbol(currency);
    if (missing(value)) return symbol + '0';
    var n = num(value, NaN);
    if (!isFinite(n)) return symbol + '\u2014';
    var sign = n < 0 ? '-' : '';
    var abs = Math.abs(n);
    var text;
    if (abs >= 1e7) {
      text = trimZeros((abs / 1e7).toFixed(2)) + ' Cr';
    } else if (abs >= 1e5) {
      text = trimZeros((abs / 1e5).toFixed(1)) + ' L';
    } else if (abs >= 1e3) {
      text = trimZeros((abs / 1e3).toFixed(1)) + ' K';
    } else {
      text = trimZeros(abs.toFixed(abs % 1 === 0 ? 0 : 2));
    }
    return sign + symbol + text;
  }

  /** Whole number with Indian grouping: "12,34,567". */
  function int(value) {
    if (missing(value)) return '0';
    return group(Math.round(num(value)), 0, 0);
  }

  /** Fraction -> percent string: 0.1243 -> "12.4%". */
  function pct(value, dp) {
    if (missing(value)) return '\u2014';
    var n = num(value, NaN);
    if (!isFinite(n)) return '\u2014';
    var places = typeof dp === 'number' ? dp : 1;
    return (n * 100).toFixed(places) + '%';
  }

  /**
   * Percent delta descriptor. Input is already in percent points (12.4 = +12.4%).
   * Returns {text:"+12.4%", dir:"up"|"down"|"flat"}.
   */
  function delta(value) {
    if (missing(value)) return { text: '\u2014', dir: 'flat' };
    var n = num(value, NaN);
    if (!isFinite(n)) return { text: '\u2014', dir: 'flat' };
    var rounded = Math.round(n * 10) / 10;
    var dir = rounded > 0 ? 'up' : (rounded < 0 ? 'down' : 'flat');
    var text = (rounded > 0 ? '+' : '') + rounded.toFixed(1) + '%';
    return { text: text, dir: dir };
  }

  /** ISO date (or datetime) -> "12 Dec 2026". Unparseable input is returned as-is. */
  function date(iso) {
    if (missing(iso)) return '\u2014';
    var text = String(iso);
    var year, month, day;
    var match = /^(\d{4})-(\d{2})-(\d{2})/.exec(text);
    if (match) {
      year = parseInt(match[1], 10);
      month = parseInt(match[2], 10);
      day = parseInt(match[3], 10);
    } else {
      var parsed = new Date(text);
      if (isNaN(parsed.getTime())) return text;
      year = parsed.getFullYear();
      month = parsed.getMonth() + 1;
      day = parsed.getDate();
    }
    if (!month || month < 1 || month > 12 || !day) return text;
    return day + ' ' + MONTHS[month - 1] + ' ' + year;
  }

  /** Escape a value for safe interpolation into innerHTML. */
  function escapeHtml(value) {
    if (missing(value)) return '';
    return String(value).replace(/[&<>"']/g, function (ch) {
      return HTML_ESCAPES[ch];
    });
  }

  /** Debounce with a .cancel() escape hatch. */
  function debounce(fn, ms) {
    var timer = null;
    var wait = typeof ms === 'number' ? ms : 0;
    function debounced() {
      var context = this;
      var args = arguments;
      if (timer) clearTimeout(timer);
      timer = setTimeout(function () {
        timer = null;
        fn.apply(context, args);
      }, wait);
    }
    debounced.cancel = function () {
      if (timer) {
        clearTimeout(timer);
        timer = null;
      }
    };
    return debounced;
  }

  /** Clamp a number into [lo, hi]. */
  function clamp(value, lo, hi) {
    var n = num(value, 0);
    var low = typeof lo === 'number' ? lo : n;
    var high = typeof hi === 'number' ? hi : n;
    if (high < low) {
      var swap = low;
      low = high;
      high = swap;
    }
    return Math.min(high, Math.max(low, n));
  }

  TNX.fmt = {
    money: money,
    compact: compact,
    int: int,
    pct: pct,
    delta: delta,
    date: date,
    escapeHtml: escapeHtml,
    debounce: debounce,
    clamp: clamp
  };
})(typeof window !== 'undefined' ? window : this);
