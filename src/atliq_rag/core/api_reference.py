"""A self-contained API reference page.

It reads the service's OpenAPI document (same origin) and lists every operation by tag: method, path, summary,
parameters, request body and responses. It loads nothing from other hosts, so it works without internet access, and it
follows the product's black-and-white look and the stored light or dark choice.
"""

from __future__ import annotations

import html
import json

__all__ = ["api_reference_html"]

_PAGE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="color-scheme" content="dark light">
<title>__TITLE__</title>
<script>
(function () {
  var t = null;
  try { t = localStorage.getItem("atliq-theme"); } catch (_) {}
  if (t !== "light" && t !== "dark") t = window.matchMedia && matchMedia("(prefers-color-scheme: light)").matches ? "light" : "dark";
  document.documentElement.setAttribute("data-theme", t);
})();
</script>
<style>
:root, [data-theme="dark"] { --bg:#111110; --surface:#1a1a19; --fg:#f6f6f2; --muted:#a9a9a3; --line:#3a3a38; color-scheme: dark; }
[data-theme="light"] { --bg:#f6f6f2; --surface:#ffffff; --fg:#111110; --muted:#5d5d58; --line:#c9c9c2; color-scheme: light; }
* { box-sizing: border-box; }
body { margin:0; background:var(--bg); color:var(--fg); font:15px/1.55 ui-sans-serif, system-ui, -apple-system, "Segoe UI", sans-serif; }
code, pre, .mono { font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; }
a { color: inherit; }
header { display:flex; align-items:center; gap:16px; padding:0 24px; height:56px; border-bottom:1px solid var(--line); position:sticky; top:0; background:var(--bg); z-index:2; }
header .mark { width:18px; height:18px; background:var(--fg); display:inline-block; }
header strong { letter-spacing:.02em; }
header nav { margin-left:auto; display:flex; gap:16px; font-size:14px; }
main { max-width:980px; margin:0 auto; padding:32px 24px 96px; }
h1 { font-size:28px; margin:0 0 4px; font-weight:600; }
h2 { font-size:12px; letter-spacing:.14em; text-transform:uppercase; color:var(--muted); font-weight:600; margin:40px 0 12px; }
.lede { color:var(--muted); margin:0 0 8px; max-width:70ch; }
.desc { white-space:pre-wrap; color:var(--muted); max-width:78ch; }
details.op { border:1px solid var(--line); background:var(--surface); margin:-1px 0 0; }
details.op > summary { cursor:pointer; list-style:none; display:flex; gap:12px; align-items:baseline; padding:10px 14px; flex-wrap:wrap; }
details.op > summary::-webkit-details-marker { display:none; }
details.op > summary:focus-visible { outline:2px solid var(--fg); outline-offset:-2px; }
.method { font:600 11px ui-monospace, Consolas, monospace; letter-spacing:.06em; border:1px solid var(--fg); padding:1px 6px; min-width:58px; text-align:center; }
.method.get { border-style:dashed; }
.path { font-family: ui-monospace, Consolas, monospace; font-size:14px; word-break:break-all; }
.sum { color:var(--muted); font-size:14px; }
.body { padding:4px 14px 16px; border-top:1px solid var(--line); }
.body h3 { font-size:11px; letter-spacing:.12em; text-transform:uppercase; color:var(--muted); margin:16px 0 6px; }
table { border-collapse:collapse; width:100%; font-size:13px; }
th, td { text-align:left; padding:5px 8px; border-bottom:1px solid var(--line); vertical-align:top; }
th { color:var(--muted); font-weight:500; }
pre { background:var(--bg); border:1px solid var(--line); padding:10px; overflow:auto; font-size:12px; margin:6px 0; }
.empty, .error { color:var(--muted); padding:24px 0; }
@media (max-width: 560px) { header { padding:0 14px; } main { padding:24px 14px 64px; } }
</style>
</head>
<body>
<header>
  <span class="mark" aria-hidden="true"></span><strong>__NAME__</strong><span class="sum">API reference</span>
  <nav><a href="__HOME__">Home</a><a href="__SPEC__">openapi.json</a></nav>
</header>
<main id="main"><p class="empty">Loading the reference...</p></main>
<script>
(function () {
  var spec = null, main = document.getElementById("main");
  function el(tag, cls, text) { var e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; }
  function resolve(ref) {
    var node = spec; String(ref).replace(/^#\\//, "").split("/").forEach(function (p) { node = node && node[p]; }); return node;
  }
  function typeOf(s) {
    if (!s) return "";
    if (s.$ref) return String(s.$ref).split("/").pop();
    if (s.enum) return s.enum.map(function (v) { return JSON.stringify(v); }).join(" | ");
    var alt = s.anyOf || s.oneOf;
    if (alt) return alt.map(typeOf).join(" | ");
    if (s.type === "array") return "array of " + (typeOf(s.items) || "any");
    return (s.type || "object") + (s.format ? " (" + s.format + ")" : "");
  }
  function schemaTable(schema) {
    var s = schema && schema.$ref ? resolve(schema.$ref) : schema;
    if (!s || !s.properties) return el("pre", null, typeOf(schema));
    var table = el("table"), head = el("tr");
    ["Field", "Type", "Notes"].forEach(function (h) { head.appendChild(el("th", null, h)); });
    table.appendChild(head);
    var required = s.required || [];
    Object.keys(s.properties).forEach(function (name) {
      var p = s.properties[name], row = el("tr");
      row.appendChild(el("td", "mono", name + (required.indexOf(name) >= 0 ? " *" : "")));
      row.appendChild(el("td", "mono", typeOf(p)));
      row.appendChild(el("td", null, p.description || (p.default !== undefined ? "default " + JSON.stringify(p.default) : "")));
      table.appendChild(row);
    });
    return table;
  }
  function operation(path, method, op) {
    var d = el("details", "op"), s = el("summary");
    s.appendChild(el("span", "method " + method, method.toUpperCase()));
    s.appendChild(el("span", "path", path));
    s.appendChild(el("span", "sum", op.summary || ""));
    d.appendChild(s);
    var b = el("div", "body");
    if (op.description) b.appendChild(el("p", "desc", op.description));
    var params = (op.parameters || []).map(function (p) { return p.$ref ? resolve(p.$ref) : p; });
    if (params.length) {
      b.appendChild(el("h3", null, "Parameters"));
      var t = el("table"), h = el("tr");
      ["Name", "In", "Type", "Notes"].forEach(function (x) { h.appendChild(el("th", null, x)); });
      t.appendChild(h);
      params.forEach(function (p) {
        var r = el("tr");
        r.appendChild(el("td", "mono", p.name + (p.required ? " *" : "")));
        r.appendChild(el("td", null, p["in"]));
        r.appendChild(el("td", "mono", typeOf(p.schema)));
        r.appendChild(el("td", null, p.description || ""));
        t.appendChild(r);
      });
      b.appendChild(t);
    }
    var content = op.requestBody && op.requestBody.content;
    if (content) {
      b.appendChild(el("h3", null, "Request body"));
      Object.keys(content).forEach(function (type) {
        b.appendChild(el("div", "sum mono", type));
        b.appendChild(schemaTable(content[type].schema));
      });
    }
    var codes = Object.keys(op.responses || {});
    if (codes.length) {
      b.appendChild(el("h3", null, "Responses"));
      var rt = el("table");
      codes.forEach(function (code) {
        var r = el("tr"), resp = op.responses[code];
        var media = resp.content && Object.keys(resp.content)[0];
        r.appendChild(el("td", "mono", code));
        r.appendChild(el("td", null, resp.description || ""));
        r.appendChild(el("td", "mono", media && resp.content[media].schema ? typeOf(resp.content[media].schema) : ""));
        rt.appendChild(r);
      });
      b.appendChild(rt);
    }
    d.appendChild(b);
    return d;
  }
  function render() {
    main.textContent = "";
    main.appendChild(el("h1", null, spec.info.title));
    main.appendChild(el("p", "lede", "Version " + spec.info.version + (spec.servers && spec.servers[0] ? " - served at " + spec.servers[0].url : "")));
    if (spec.info.description) main.appendChild(el("p", "desc", spec.info.description));
    var groups = {}, order = [];
    Object.keys(spec.paths || {}).forEach(function (path) {
      Object.keys(spec.paths[path]).forEach(function (method) {
        if (["get", "post", "put", "patch", "delete"].indexOf(method) < 0) return;
        var op = spec.paths[path][method], tag = (op.tags && op.tags[0]) || "other";
        if (!groups[tag]) { groups[tag] = []; order.push(tag); }
        groups[tag].push([path, method, op]);
      });
    });
    order.forEach(function (tag) {
      main.appendChild(el("h2", null, tag));
      groups[tag].forEach(function (g) { main.appendChild(operation(g[0], g[1], g[2])); });
    });
  }
  fetch("__SPEC__", { credentials: "same-origin" })
    .then(function (r) { if (!r.ok) throw new Error("HTTP " + r.status); return r.json(); })
    .then(function (json) { spec = json; render(); })
    .catch(function (e) { main.textContent = ""; main.appendChild(el("p", "error", "The API description could not be loaded (" + e.message + ").")); });
})();
</script>
</body>
</html>
"""


def api_reference_html(*, openapi_url: str, title: str, name: str, home_url: str) -> str:
    """The reference page for the OpenAPI document at ``openapi_url`` (all values are escaped)."""
    page = _PAGE.replace("__TITLE__", html.escape(title)).replace("__NAME__", html.escape(name))
    page = page.replace("__HOME__", html.escape(home_url, quote=True))
    # the script string literal and the link both carry the spec address
    literal = json.dumps(openapi_url).replace("<", "\\u003c")
    page = page.replace('fetch("__SPEC__"', "fetch(" + literal)
    return page.replace("__SPEC__", html.escape(openapi_url, quote=True))
