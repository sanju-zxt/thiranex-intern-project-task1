/* insights.js — rule-based insight cards with inline SVG icons.
 *
 * Classic script (no modules, no bundler). Publishes window.TNX.insights.
 * Dynamic text goes in with textContent; the only innerHTML is the static,
 * hard-coded icon markup below.
 */
(function (global) {
  "use strict";

  var TNX = (global.TNX = global.TNX || {});

  var TONES = { good: true, warn: true, bad: true, info: true };

  /** Stroke-only icons, currentColor, 24x24 — nothing external. */
  var ICONS = {
    good: '<svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" focusable="false"><path d="M7 17 17 7"/><path d="M8 7h9v9"/></svg>',
    warn: '<svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" focusable="false"><path d="M12 3.8 2.9 19.2A1.4 1.4 0 0 0 4.1 21.3h15.8a1.4 1.4 0 0 0 1.2-2.1Z"/><path d="M12 9.2v4.4"/><path d="M12 17.3h.01"/></svg>',
    bad: '<svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" focusable="false"><path d="M7 7l10 10"/><path d="M17 8v9H8"/></svg>',
    info: '<svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" focusable="false"><path d="M9.4 18h5.2"/><path d="M10.4 21h3.2"/><path d="M12 3a6 6 0 0 0-3.6 10.8c.5.4.8 1 .8 1.6V17h5.6v-1.6c0-.6.3-1.2.8-1.6A6 6 0 0 0 12 3Z"/></svg>'
  };

  function byId(id) {
    return global.document ? global.document.getElementById(id) : null;
  }

  function toneOf(value) {
    var tone = String(value || "info").toLowerCase();
    return Object.prototype.hasOwnProperty.call(TONES, tone) ? tone : "info";
  }

  /** Build one card element. Title and body are always textContent. */
  function buildCard(insight) {
    var tone = toneOf(insight.tone);
    var card = global.document.createElement("article");
    card.className = "insight-card tone-" + tone;

    var icon = global.document.createElement("span");
    icon.className = "insight-icon";
    icon.setAttribute("aria-hidden", "true");
    icon.innerHTML = ICONS[tone]; // static icon markup only

    var text = global.document.createElement("div");
    text.className = "insight-text";

    var title = global.document.createElement("h4");
    title.className = "insight-title";
    title.textContent = String(insight.title || "Insight");

    var body = global.document.createElement("p");
    body.className = "insight-body";
    body.textContent = String(insight.body || "");

    text.appendChild(title);
    if (body.textContent) text.appendChild(body);
    card.appendChild(icon);
    card.appendChild(text);
    return card;
  }

  /** Render payload.insights into #insightsList, or a "loosen filters" card. */
  function render(payload, state) {
    var host = byId("insightsList");
    if (!host) return;
    host.textContent = "";
    var list = (payload && Array.isArray(payload.insights) ? payload.insights : [])
      .filter(function (item) { return item && typeof item === "object"; });

    if (!list.length) {
      host.appendChild(buildCard({
        tone: "info",
        title: "No insights for these filters",
        body: "Widen the date range, or clear a region, category or channel filter, to give the rule engine enough rows to find a pattern."
      }));
      return;
    }

    list.forEach(function (item) {
      host.appendChild(buildCard(item));
    });
  }

  TNX.insights = { render: render };
})(window);
