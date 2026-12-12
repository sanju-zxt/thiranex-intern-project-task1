#!/usr/bin/env python3
"""Offline static audit of the dashboard frontend — no browser, no network.

Checks `web/index.html` and `web/js/*.js` against CONTRACT.md:

1. every required element id exists exactly once (and no id is duplicated);
2. every `<script src>` / `<link href>` target exists on disk;
3. nothing loads an external `http(s)://` asset (the dashboard must work offline);
4. every id the JS looks up with getElementById/querySelector exists in the HTML
   (computed lookups are reported as "dynamic" notes instead of failures);
5. every `TNX.<namespace> = ...` global lives in a file index.html actually loads;
6. the nine required scripts are loaded, in the contract's order.

    python scripts/check_dashboard.py [--web-dir web]

Exit code 0 = clean, 1 = at least one failure. Nothing is modified.
"""

from __future__ import annotations

import argparse
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

# Exact element ids from the "Required element IDs" table in CONTRACT.md.
REQUIRED_IDS = (
    "app",
    "datasetSelect",
    "btnUpload",
    "btnDemo",
    "btnExport",
    "btnTheme",
    "uploadModal",
    "uploadForm",
    "uploadFile",
    "uploadName",
    "uploadDrop",
    "uploadClose",
    "uploadStatus",
    "dateFrom",
    "dateTo",
    "datePresets",
    "granularity",
    "productSearch",
    "filterRegions",
    "filterCategories",
    "filterChannels",
    "filterSegments",
    "btnResetFilters",
    "filterSummary",
    "kpiGrid",
    "chartTrend",
    "chartCategory",
    "chartProducts",
    "chartRegion",
    "chartChannel",
    "chartWeekday",
    "chartPareto",
    "chartHeatmap",
    "insightsList",
    "tableHead",
    "tableBody",
    "tableInfo",
    "tablePrev",
    "tableNext",
    "tableSearch",
    "loading",
    "toast",
    "emptyState",
)

# Load order mandated by the frontend contract.
REQUIRED_SCRIPTS = (
    "vendor/echarts.min.js",
    "js/format.js",
    "js/api.js",
    "js/state.js",
    "js/charts.js",
    "js/table.js",
    "js/insights.js",
    "js/filters.js",
    "js/app.js",
)
REQUIRED_STYLESHEETS = ("css/styles.css",)

_TAG_RE = re.compile(r"<(script|link|img|source|iframe|video|audio|object)\b([^>]*)>", re.IGNORECASE)
_ATTR_RE = re.compile(
    r"""([a-zA-Z_:][-a-zA-Z0-9_:.]*)\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'=<>`]+))"""
)
_HTML_ID_RE = re.compile(r"""\bid\s*=\s*(?:"([^"]*)"|'([^']*)')""")
_GET_ID_RE = re.compile(r"\bgetElementById\s*\(\s*")
_QUERY_RE = re.compile(r"\bquerySelector(?:All)?\s*\(\s*")
_TNX_RE = re.compile(r"(?:window\.)?TNX\.([A-Za-z_$][\w$]*)\s*=(?!=)")
_CSS_EXTERNAL_RE = re.compile(r"""(?:url\(\s*['"]?|@import\s+['"])(https?:)?//""")
_SKIP_SCHEMES = ("data:", "mailto:", "tel:", "javascript:", "about:")


class Audit:
    """Collects failures and notes, then prints a PASS/FAIL report."""

    def __init__(self) -> None:
        self.failures: list[tuple[str, list[str]]] = []
        self.notes: list[str] = []
        self.passed = 0

    def ok(self, name: str, detail: str = "") -> None:
        """Record and print a passing check."""
        self.passed += 1
        print(f"PASS  {name}" + (f" :: {detail}" if detail else ""))

    def fail(self, name: str, items: list[str] | str) -> None:
        """Record and print a failing check with its full item list."""
        payload = [items] if isinstance(items, str) else list(items)
        self.failures.append((name, payload))
        print(f"FAIL  {name}")
        for item in payload:
            print(f"        - {item}")

    def note(self, text: str) -> None:
        """Record and print an informational note (never fails the build)."""
        self.notes.append(text)
        print(f"NOTE  {text}")

    def check(self, condition: bool, name: str, detail: str = "", items=None) -> bool:
        """Report `condition` as PASS (with detail) or FAIL (with items)."""
        if condition:
            self.ok(name, detail)
            return True
        self.fail(name, items if items is not None else detail or "check failed")
        return False


def _attrs(tag_body: str) -> dict[str, str]:
    """Attribute name -> value for one tag body (lower-cased names)."""
    found: dict[str, str] = {}
    for match in _ATTR_RE.finditer(tag_body):
        value = match.group(2)
        if value is None:
            value = match.group(3)
        if value is None:
            value = match.group(4) or ""
        found.setdefault(match.group(1).lower(), value)
    return found


def _refs(html: str) -> tuple[list[str], list[str], list[str]]:
    """Return (script srcs, stylesheet hrefs, all src/href values) in document order."""
    scripts: list[str] = []
    styles: list[str] = []
    every: list[str] = []
    for match in _TAG_RE.finditer(html):
        tag = match.group(1).lower()
        attrs = _attrs(match.group(2))
        for key in ("src", "href"):
            value = attrs.get(key)
            if value is None:
                continue
            every.append(value)
            if key == "src" and tag == "script":
                scripts.append(value)
            elif tag == "link" and "stylesheet" in attrs.get("rel", "").lower():
                styles.append(value)
    return scripts, styles, every


def _is_external(ref: str) -> bool:
    """True for absolute http(s) or protocol-relative URLs."""
    lowered = ref.strip().lower()
    return lowered.startswith(("http://", "https://", "//"))


def _is_skippable(ref: str) -> bool:
    """True for inline fragments and non-file schemes (data:, mailto:, #...)."""
    lowered = ref.strip().lower()
    return not lowered or lowered.startswith("#") or lowered.startswith(_SKIP_SCHEMES)


def _local_path(web_dir: Path, ref: str) -> Path | None:
    """Resolve a reference to a path inside the web root (None when it is not local)."""
    clean = ref.strip().split("?", 1)[0].split("#", 1)[0]
    if not clean:
        return None
    return (web_dir / clean).resolve()


def _inside(root: Path, candidate: Path) -> bool:
    """True when `candidate` stays inside `root`."""
    try:
        candidate.relative_to(root)
        return True
    except ValueError:
        return False


def _line_of(source: str, index: int) -> int:
    """1-based line number of a character offset."""
    return source.count("\n", 0, index) + 1


def _lookups(source: str, pattern: re.Pattern[str], kind: str) -> tuple[list[tuple[str, int]], list[str]]:
    """Split call sites into static (quoted) arguments and dynamic ones."""
    static: list[tuple[str, int]] = []
    dynamic: list[str] = []
    for match in pattern.finditer(source):
        rest = source[match.end():]
        line = _line_of(source, match.start())
        if rest[:1] in ("'", '"'):
            quote = rest[0]
            end = rest.find(quote, 1)
            if end == -1:  # unterminated literal: treat as dynamic
                dynamic.append(f"{kind}(...) line {line}")
                continue
            static.append((rest[1:end], line))
        else:
            snippet = re.match(r"[^)\n]{0,48}", rest)
            argument = (snippet.group(0).strip() if snippet else "").split("\n")[0]
            dynamic.append(f'{kind}({argument or "..."}) line {line}')
    return static, dynamic


def _selector_ids(selector: str) -> list[str]:
    """Element ids referenced by a CSS selector string."""
    without_attrs = re.sub(r"\[[^\]]*\]", "", selector)  # drop [attr="value"] parts
    return [
        ident
        for ident in re.findall(r"#([A-Za-z_][\w-]*)", without_attrs)
        if not re.fullmatch(r"\d[\w-]*", ident)
    ]


def audit_assets(audit: Audit, web_dir: Path, every: list[str]) -> None:
    """Checks 2 and 3: referenced files exist; nothing points at a CDN."""
    local = [ref for ref in every if not _is_skippable(ref) and not _is_external(ref)]
    missing: list[str] = []
    escapes: list[str] = []
    for ref in local:
        resolved = _local_path(web_dir, ref)
        if resolved is None:
            continue
        if not _inside(web_dir, resolved):
            escapes.append(f"{ref} resolves outside web/ ({resolved})")
        elif not resolved.is_file():
            missing.append(f"{ref} (expected {resolved})")

    audit.check(
        not missing,
        f"referenced assets exist on disk ({len(local)} local ref(s))",
        detail=f"all {len(local)} local script/link/img references resolved",
        items=missing,
    )
    if escapes:
        audit.fail("references stay inside web/", escapes)

    external = [ref for ref in every if _is_external(ref)]
    for path in sorted(list(web_dir.glob("css/*.css")) + list(web_dir.glob("*.css"))):
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for match in _CSS_EXTERNAL_RE.finditer(text):
            external.append(f"{path.name}: {match.group(0).strip()}")
    audit.check(
        not external,
        "no external http(s):// assets (offline-safe)",
        detail="zero absolute URLs in src/href/url()/@import",
        items=[f"{item} -> the dashboard must run with no network" for item in external],
    )


def audit_markup(audit: Audit, html: str) -> set[str]:
    """Checks 1 and 6: required ids/scripts/stylesheets present and in order."""
    ids = Counter()
    for match in _HTML_ID_RE.finditer(html):
        value = match.group(1) if match.group(1) is not None else match.group(2)
        ids[value.strip()] += 1

    duplicates = sorted(f"#{ident} x{count}" for ident, count in ids.items() if count > 1)
    audit.check(
        not duplicates,
        "element ids are unique",
        detail=f"{len(ids)} distinct id(s), none duplicated",
        items=duplicates,
    )

    missing = [f"#{ident}" for ident in REQUIRED_IDS if ident not in ids]
    audit.check(
        not missing,
        f"all {len(REQUIRED_IDS)} required element ids present",
        detail=f"all {len(REQUIRED_IDS)} CONTRACT.md ids found exactly once",
        items=[f"{item} is missing from index.html" for item in missing],
    )
    return set(ids)


def audit_scripts(audit: Audit, web_dir: Path, scripts: list[str]) -> set[str]:
    """Check 6: contract scripts loaded, in order; returns the normalised load set."""
    loaded = [ref.strip().split("?", 1)[0].lstrip("./") for ref in scripts]

    missing = [f"index.html does not load {path}" for path in REQUIRED_SCRIPTS if path not in loaded]
    audit.check(
        not missing,
        f"all {len(REQUIRED_SCRIPTS)} contract scripts loaded",
        detail=", ".join(loaded) or "no scripts",
        items=missing,
    )

    positions = [(REQUIRED_SCRIPTS.index(ref), ref) for ref in loaded if ref in REQUIRED_SCRIPTS]
    out_of_order = [
        f"{later} loaded before {earlier}"
        for (earlier_pos, earlier), (later_pos, later) in zip(positions, positions[1:])
        if later_pos < earlier_pos
    ]
    audit.check(
        not out_of_order,
        "script load order matches CONTRACT.md",
        detail=" -> ".join(ref for _, ref in positions) or "no contract scripts",
        items=out_of_order,
    )

    missing_on_disk = [path for path in REQUIRED_SCRIPTS if not (web_dir / path).is_file()]
    audit.check(
        not missing_on_disk,
        "contract script files exist on disk",
        detail=f"{len(REQUIRED_SCRIPTS)} file(s) present",
        items=[f"{path} is missing from {web_dir}" for path in missing_on_disk],
    )
    return set(loaded)


_FUNC_DEF_RE = re.compile(
    r"function\s+([A-Za-z_$][\w$]*)\s*\("
    r"|(?:var|let|const)\s+([A-Za-z_$][\w$]*)\s*=\s*(?:async\s+)?function\b"
    r"|(?:var|let|const)\s+([A-Za-z_$][\w$]*)\s*=\s*(?:async\s+)?\([^)]*\)\s*=>"
    r"|(?:var|let|const)\s+([A-Za-z_$][\w$]*)\s*=\s*[A-Za-z_$][\w$]*\s*=>"
)


def _enclosing_function(source: str, index: int, window: int = 800) -> str | None:
    """Name of the nearest function definition before `index` (window-limited)."""
    name = None
    for match in _FUNC_DEF_RE.finditer(source[max(0, index - window):index]):
        candidate = next((group for group in match.groups() if group), None)
        if candidate:
            name = candidate
    return name


def _discover_helpers(sources: dict[str, str]) -> tuple[set[str], set[str]]:
    """Find local wrappers (`function byId(id) { return document.getElementById(id) }`).

    Without this every component's `byId('kpiGrid')` call would look "dynamic"
    and the strongest check in the audit would quietly do nothing.
    """
    id_helpers: set[str] = set()
    selector_helpers: set[str] = set()
    for source in sources.values():
        for pattern, bucket in ((_GET_ID_RE, id_helpers), (_QUERY_RE, selector_helpers)):
            for match in pattern.finditer(source):
                if source[match.end():match.end() + 1] in ("'", '"'):
                    continue  # direct string literal: already collected
                name = _enclosing_function(source, match.start())
                if name and name not in ("if", "for", "while", "switch", "catch"):
                    bucket.add(name)
    return id_helpers, selector_helpers


def _helper_lookups(source: str, names: set[str], selector: bool) -> list[tuple[str, int]]:
    """Ids passed as string literals to a discovered element-helper."""
    found: list[tuple[str, int]] = []
    for name in sorted(names):
        call = re.compile(
            r"(?<![\w$])" + re.escape(name) + r"\s*\(\s*(?:\"([^\"]*)\"|'([^']*)')"
        )
        for match in call.finditer(source):
            value = match.group(1) if match.group(1) is not None else match.group(2)
            for ident in (_selector_ids(value) if selector else [value]):
                found.append((ident, _line_of(source, match.start())))
    return found


def audit_js_lookups(audit: Audit, js_dir: Path, html_ids: set[str]) -> None:
    """Check 4: every statically queried id exists; computed lookups are notes."""
    files = sorted(js_dir.glob("*.js")) if js_dir.is_dir() else []
    if not files:
        audit.note(f"no JS files yet under {js_dir} - element lookups not audited")
        return

    sources: dict[str, str] = {}
    for path in files:
        try:
            sources[path.name] = path.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            audit.fail("JS files are readable", [f"{path.name}: {exc}"])

    id_helpers, selector_helpers = _discover_helpers(sources)
    if id_helpers or selector_helpers:
        audit.note(
            "recognised element helpers: "
            + ", ".join(sorted(f"{name}()" for name in id_helpers | selector_helpers))
        )

    missing: list[str] = []
    dynamic_total = 0
    static_total = 0
    used: dict[str, set[str]] = defaultdict(set)
    for name, source in sorted(sources.items()):
        static_ids, dynamic = _lookups(source, _GET_ID_RE, "getElementById")
        selector_literals, selector_dynamic = _lookups(source, _QUERY_RE, "querySelector")
        dynamic += selector_dynamic

        lookups = list(static_ids)
        for selector, line in selector_literals:
            lookups.extend((ident, line) for ident in _selector_ids(selector))
        lookups += _helper_lookups(source, id_helpers, selector=False)
        lookups += _helper_lookups(source, selector_helpers, selector=True)

        for ident, line in lookups:
            static_total += 1
            used[ident].add(f"{name}:{line}")

        if dynamic:
            dynamic_total += len(dynamic)
            samples = ", ".join(dynamic[:3]) + (" ..." if len(dynamic) > 3 else "")
            audit.note(f"dynamic lookups in {name} ({len(dynamic)}): {samples}")

    for ident, where in sorted(used.items()):
        if ident not in html_ids:
            missing.append(f'#{ident} queried by {", ".join(sorted(where))} but absent from index.html')

    audit.check(
        not missing,
        f"JS element lookups resolve ({static_total} static lookup(s) in {len(sources)} file(s))",
        detail=f"{len(sources)} JS file(s), every static id exists in index.html"
        + (f", {dynamic_total} dynamic skipped" if dynamic_total else ""),
        items=missing,
    )


def audit_tnx(audit: Audit, js_dir: Path, loaded: set[str]) -> None:
    """Check 5: every `TNX.<ns> =` global lives in a script index.html loads."""
    files = sorted(js_dir.glob("*.js")) if js_dir.is_dir() else []
    if not files:
        return
    owners: dict[str, list[str]] = defaultdict(list)
    not_loaded: list[str] = []
    for path in files:
        try:
            source = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        namespaces = sorted(set(_TNX_RE.findall(source)))
        if not namespaces:
            continue
        rel = f"{js_dir.name}/{path.name}"
        for namespace in namespaces:
            owners[namespace].append(rel)
        if rel not in loaded:
            not_loaded.append(f"{rel} defines TNX.{', TNX.'.join(namespaces)} but index.html never loads it")

    audit.check(
        not not_loaded,
        f"every TNX global is loaded by index.html ({len(owners)} namespace(s))",
        detail="TNX." + ", TNX.".join(sorted(owners)) if owners else "no TNX globals found",
        items=not_loaded,
    )

    duplicates = [
        f"TNX.{namespace} defined by {', '.join(sorted(paths))}"
        for namespace, paths in sorted(owners.items())
        if len(paths) > 1
    ]
    if duplicates:
        audit.note("namespace defined twice (last load wins): " + "; ".join(duplicates))


def audit(web_dir: Path) -> int:
    """Run every check and return the process exit code."""
    web_dir = web_dir.resolve()
    index = web_dir / "index.html"
    print("Thiranex dashboard audit")
    print(f"  web root : {web_dir}")
    print(f"  index    : {index}")
    print()

    audit_run = Audit()
    if not index.is_file():
        audit_run.fail(
            "web/index.html exists",
            [
                f"not found: {index}",
                f"{len(REQUIRED_IDS)} required element ids cannot be audited until it exists",
                "expected owner: A4 (web/index.html)",
            ],
        )
        return _finish(audit_run)

    try:
        html = index.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        audit_run.fail("web/index.html is readable", [f"{index}: {exc}"])
        return _finish(audit_run)

    scripts, styles, every = _refs(html)

    audit_run.ok("index.html parsed", f"{len(scripts)} script(s), {len(styles)} stylesheet(s), {len(html)} byte(s)")
    html_ids = audit_markup(audit_run, html)
    audit_assets(audit_run, web_dir, every)
    loaded = audit_scripts(audit_run, web_dir, scripts)
    _audit_stylesheets(audit_run, styles)
    audit_js_lookups(audit_run, web_dir / "js", html_ids)
    audit_tnx(audit_run, web_dir / "js", loaded)
    return _finish(audit_run)


def _audit_stylesheets(audit_run: Audit, styles: list[str]) -> None:
    """Require the contract stylesheet to be linked."""
    linked = [ref.strip().split("?", 1)[0].lstrip("./") for ref in styles]
    missing = [f"index.html does not link {path}" for path in REQUIRED_STYLESHEETS if path not in linked]
    audit_run.check(
        not missing,
        "contract stylesheet linked",
        detail=", ".join(linked) or "none",
        items=missing,
    )


def _finish(audit_run: Audit) -> int:
    """Print the summary and return 0/1."""
    print()
    if audit_run.failures:
        print(f"{len(audit_run.failures)} check(s) failed, {audit_run.passed} passed"
              + (f", {len(audit_run.notes)} note(s)" if audit_run.notes else ""))
        print("DASHBOARD AUDIT FAIL")
        return 1
    print(f"all {audit_run.passed} check(s) passed"
          + (f", {len(audit_run.notes)} note(s)" if audit_run.notes else ""))
    print("DASHBOARD AUDIT PASS")
    return 0


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """CLI: --web-dir (default: web)."""
    parser = argparse.ArgumentParser(description="Static audit of web/ against CONTRACT.md.")
    parser.add_argument(
        "--web-dir",
        default="web",
        type=Path,
        help="frontend root directory (default: %(default)s)",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """Entry point."""
    return audit(parse_args(argv).web_dir)


if __name__ == "__main__":
    sys.exit(main())
