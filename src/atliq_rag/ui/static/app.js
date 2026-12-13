/* Atliq Enterprise RAG explorer: small enhancements on top of server-rendered pages and htmx.
   No framework. Everything uses event delegation, so markup that htmx swaps in keeps working. */
(function () {
  "use strict";

  var doc = document;
  var reduced = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  function $(sel, root) { return (root || doc).querySelector(sel); }
  function $$(sel, root) { return Array.prototype.slice.call((root || doc).querySelectorAll(sel)); }
  function el(tag, attrs, children) {
    var node = doc.createElement(tag);
    Object.keys(attrs || {}).forEach(function (k) {
      if (k === "text") node.textContent = attrs[k];
      else if (k === "html") node.innerHTML = attrs[k];
      else if (k.slice(0, 2) === "on") node.addEventListener(k.slice(2), attrs[k]);
      else node.setAttribute(k, attrs[k]);
    });
    (children || []).forEach(function (c) { if (c) node.appendChild(c); });
    return node;
  }
  function base() { return doc.body ? doc.body.getAttribute("data-base") || "" : ""; }
  function csrf() { return doc.body ? doc.body.getAttribute("data-csrf") || "" : ""; }
  function storage(key, value) {
    try {
      if (arguments.length === 2) { window.localStorage.setItem(key, JSON.stringify(value)); return value; }
      return JSON.parse(window.localStorage.getItem(key) || "null");
    } catch (_) { return null; }
  }
  function isTyping(target) {
    return !!target && (target.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(target.tagName));
  }

  /* ------------------------------------------------------------------ toasts */
  function toasts() {
    var box = $("#toasts");
    if (!box) { box = el("div", { id: "toasts", class: "au-toasts", "aria-live": "polite" }); doc.body.appendChild(box); }
    return box;
  }
  function showToast(opts) {
    if (!opts || !opts.message) return;
    var error = opts.kind === "error";
    var toast = el("div", { class: "au-toast" + (error ? " au-toast--error" : ""), role: error ? "alert" : "status" });
    var body = el("div", { class: "au-toast__body" }, [el("span", { class: "au-toast__msg", text: opts.message })]);
    var actions = el("div", { class: "au-toast__actions" });
    function dismiss() { if (toast.parentNode) toast.parentNode.removeChild(toast); }
    if (opts.undo) {
      actions.appendChild(el("button", {
        type: "button", class: "au-toast__action", text: "Undo",
        onclick: function () {
          dismiss();
          if (window.htmx) {
            window.htmx.ajax(opts.undo.method || "PATCH", opts.undo.url, {
              target: opts.undo.target || "#stage-drawer", swap: "innerHTML", values: opts.undo.values || {},
              headers: { "X-CSRF-Token": csrf(), "X-Undo": "1" }
            });
          }
        }
      }));
    }
    actions.appendChild(el("button", { type: "button", class: "au-toast__close", "aria-label": "Dismiss", onclick: dismiss }));
    toast.appendChild(body);
    toast.appendChild(actions);
    if (!error) {
      toast.appendChild(el("span", { class: "au-toast__timer", style: "--au-toast-ms:6000ms" }));
      var timer = window.setTimeout(dismiss, 6000);
      toast.addEventListener("mouseenter", function () { window.clearTimeout(timer); });
      toast.addEventListener("mouseleave", function () { timer = window.setTimeout(dismiss, 3000); });
    }
    toasts().appendChild(toast);
    while (toasts().children.length > 4) toasts().removeChild(toasts().firstChild);
  }
  window.AtliqRag = { toast: showToast };
  doc.addEventListener("toast", function (event) { showToast(event.detail || {}); });

  /* ------------------------------------------------------------------ skeletons and loading states */
  var SKELETONS = {
    rows: '<div class="rag-skeleton" aria-busy="true"><span class="au-skeleton au-skeleton--row"></span><span class="au-skeleton au-skeleton--row"></span><span class="au-skeleton au-skeleton--row"></span><span class="au-skeleton au-skeleton--row"></span></div>',
    cards: '<div class="rag-skeleton" aria-busy="true"><span class="au-skeleton au-skeleton--block" style="block-size:120px"></span><span class="au-skeleton au-skeleton--block" style="block-size:120px"></span><span class="au-skeleton au-skeleton--block" style="block-size:120px"></span></div>',
    panel: '<div class="rag-skeleton" aria-busy="true"><span class="au-skeleton au-skeleton--title"></span><span class="au-skeleton au-skeleton--text"></span><span class="au-skeleton au-skeleton--text au-skeleton--w-75"></span><span class="au-skeleton au-skeleton--block" style="block-size:140px"></span></div>',
    page: '<div class="au-container rag-skeleton rag-skeleton--page" aria-busy="true"><span class="au-skeleton au-skeleton--text au-skeleton--w-25"></span><span class="au-skeleton au-skeleton--title" style="block-size:48px"></span><span class="au-skeleton au-skeleton--text au-skeleton--w-50"></span><span class="au-skeleton au-skeleton--block" style="block-size:96px;margin-top:24px"></span><span class="au-skeleton au-skeleton--row"></span><span class="au-skeleton au-skeleton--row"></span><span class="au-skeleton au-skeleton--row"></span></div>'
  };
  doc.addEventListener("htmx:beforeRequest", function (event) {
    var d = event.detail, target = d.target, elt = d.elt;
    if (d.boosted && d.requestConfig && d.requestConfig.verb === "get") {
      var main = $("#main");
      if (main) { main.setAttribute("aria-busy", "true"); main.innerHTML = SKELETONS.page; }
    } else if (target && target.hasAttribute && target.hasAttribute("data-skeleton") && !elt.hasAttribute("data-no-skeleton")) {
      var kind = target.getAttribute("data-skeleton");
      if (elt.getAttribute("hx-swap") === "outerHTML" || target.getAttribute("data-skeleton-keep") === "true") return;
      target.innerHTML = SKELETONS[kind] || SKELETONS.rows;
    }
    var button = elt.matches && elt.matches("button, .au-btn") ? elt : elt.querySelector && elt.querySelector("button[type=submit], .au-btn--primary");
    if (button) button.setAttribute("aria-busy", "true");
  });
  doc.addEventListener("htmx:afterRequest", function (event) {
    var elt = event.detail.elt;
    var button = elt.matches && elt.matches("button, .au-btn") ? elt : elt.querySelector && elt.querySelector("button[type=submit], .au-btn--primary");
    if (button) button.removeAttribute("aria-busy");
  });
  doc.addEventListener("htmx:responseError", function (event) {
    var xhr = event.detail.xhr;
    if (!xhr.getResponseHeader("HX-Trigger") && xhr.status >= 500) showToast({ message: "Something went wrong (" + xhr.status + "). Try again.", kind: "error" });
  });
  doc.addEventListener("htmx:sendError", function () { showToast({ message: "Could not reach the server. Check your connection.", kind: "error" }); });
  doc.addEventListener("htmx:timeout", function () { showToast({ message: "The request took too long.", kind: "error" }); });

  /* ------------------------------------------------------------------ confirm dialog (replaces confirm()) */
  doc.addEventListener("htmx:confirm", function (event) {
    var question = event.detail.question;
    if (!question) return;
    event.preventDefault();
    var dialog = el("dialog", { class: "au-modal", "aria-labelledby": "confirm-title", "aria-describedby": "confirm-desc" });
    var title = event.detail.elt.getAttribute("data-confirm-title") || "Are you sure?";
    var action = event.detail.elt.getAttribute("data-confirm-action") || "Continue";
    var panel = el("div", { class: "au-modal__dialog au-modal__dialog--sm", role: "alertdialog" }, [
      el("div", { class: "au-modal__header" }, [el("div", { class: "au-modal__titles" }, [el("span", { class: "au-modal__eyebrow", text: "Confirm" }), el("h2", { class: "au-modal__title", id: "confirm-title", text: title })])]),
      el("div", { class: "au-modal__body" }, [el("p", { class: "au-text-sm", id: "confirm-desc", text: question })]),
      el("div", { class: "au-modal__footer" }, [
        el("button", { type: "button", class: "au-btn au-btn--ghost", "data-role": "cancel", text: "Cancel" }),
        el("button", { type: "button", class: "au-btn au-btn--danger", "data-role": "ok", autofocus: "", text: action })
      ])
    ]);
    dialog.appendChild(panel);
    doc.body.appendChild(dialog);
    function close() { dialog.close(); if (dialog.parentNode) dialog.parentNode.removeChild(dialog); }
    dialog.addEventListener("click", function (e) {
      if (e.target === dialog || e.target.getAttribute("data-role") === "cancel") close();
      else if (e.target.getAttribute("data-role") === "ok") { close(); event.detail.issueRequest(true); }
    });
    dialog.addEventListener("cancel", function () { window.setTimeout(close, 0); });
    dialog.showModal();
  });

  /* ------------------------------------------------------------------ dialogs */
  doc.addEventListener("click", function (event) {
    var opener = event.target.closest && event.target.closest("[data-dialog-open]");
    if (opener) {
      var dialog = doc.getElementById(opener.getAttribute("data-dialog-open"));
      if (dialog && dialog.showModal && !dialog.open) dialog.showModal();
    }
    var closer = event.target.closest && event.target.closest("[data-dialog-close]");
    if (closer) { var parent = closer.closest("dialog"); if (parent) parent.close(); }
    if (event.target.tagName === "DIALOG" && event.target.classList.contains("au-modal")) event.target.close();
  });

  /* ------------------------------------------------------------------ drawers (stage settings and document detail)
     A drawer is modal: while it is open the page behind is inert, Tab cycles inside it, and closing it returns focus
     to the control that opened it. */
  var drawerOpener = null, drawerOpenerRow = "", drawerOpenerStage = "";
  function drawerRequest(elt) {
    if (!elt || !elt.getAttribute) return false;
    var target = elt.getAttribute("hx-target");
    return elt.hasAttribute("data-stage") || target === "#stage-drawer" || target === "#doc-drawer";
  }
  doc.addEventListener("htmx:beforeRequest", function (event) {
    var elt = event.detail.elt;
    if (!drawerRequest(elt)) return;
    drawerOpener = elt;
    var row = elt.closest("tr[id]");
    drawerOpenerRow = row ? row.id : "";
    drawerOpenerStage = elt.getAttribute("data-stage") || "";
    if (drawerOpenerStage) $$("[data-stage]").forEach(function (b) { b.setAttribute("aria-pressed", b === elt ? "true" : "false"); });
  });
  function drawer() { return $("[data-drawer]"); }
  function shell() { return $(".au-shell"); }
  function setPageInert(on) {
    var node = shell();
    if (!node) return;
    if (on) { node.setAttribute("inert", ""); node.setAttribute("aria-hidden", "true"); }
    else { node.removeAttribute("inert"); node.removeAttribute("aria-hidden"); }
  }
  function restoreFocus() {
    var target = null;
    if (drawerOpener && doc.contains(drawerOpener) && drawerOpener.offsetParent !== null) target = drawerOpener;
    if (!target && drawerOpenerStage) target = $('[data-stage="' + drawerOpenerStage + '"]');
    if (!target && drawerOpenerRow) {
      var row = doc.getElementById(drawerOpenerRow);
      target = row && ($(".rag-doc-title button", row) || $("summary", row));
    }
    if (target && target.focus) target.focus();
    drawerOpener = null; drawerOpenerRow = ""; drawerOpenerStage = "";
  }
  function closeDrawer() {
    var host = $("#stage-drawer");
    if (host) host.innerHTML = "";
    var panel = $("#doc-drawer");
    if (panel) panel.innerHTML = "";
    $$("[data-stage]").forEach(function (b) { b.setAttribute("aria-pressed", "false"); });
    setPageInert(false);
    restoreFocus();
  }
  doc.addEventListener("htmx:afterSwap", function (event) {
    var host = event.detail.target;
    if (!host || (host.id !== "stage-drawer" && host.id !== "doc-drawer")) return;
    if (!$("[data-drawer]", host)) { if (!drawer()) setPageInert(false); return; }
    var other = host.id === "stage-drawer" ? $("#doc-drawer") : $("#stage-drawer");
    if (other) other.innerHTML = "";
    setPageInert(true);
    var close = $(".au-drawer__close", host);
    if (close) close.focus();
  });
  function drawerFocusables(host) {
    return $$('a[href], button:not([disabled]), input:not([disabled]):not([type=hidden]), select:not([disabled]), textarea:not([disabled]), summary, [tabindex]:not([tabindex="-1"])', host)
      .filter(function (n) { return n.offsetParent !== null || n === doc.activeElement; });
  }
  doc.addEventListener("keydown", function (event) {
    if (event.key !== "Tab") return;
    var open = drawer();
    if (!open || $("dialog[open]")) return;
    var list = drawerFocusables(open);
    if (!list.length) { event.preventDefault(); return; }
    var first = list[0], last = list[list.length - 1], active = doc.activeElement;
    if (!open.contains(active)) { event.preventDefault(); first.focus(); }
    else if (event.shiftKey && active === first) { event.preventDefault(); last.focus(); }
    else if (!event.shiftKey && active === last) { event.preventDefault(); first.focus(); }
  });
  doc.addEventListener("click", function (event) {
    if (event.target.closest && event.target.closest("[data-drawer-close]")) { closeDrawer(); return; }
    if (event.target.hasAttribute && event.target.hasAttribute("data-drawer")) closeDrawer();
  });

  /* ------------------------------------------------------------------ command palette, shortcuts, theme */
  var palette = null;
  function navigate(url, full) {
    var a = el("a", { href: url, style: "display:none" });
    if (full) a.setAttribute("hx-boost", "false");
    doc.body.appendChild(a);
    a.click();
    if (a.parentNode) a.parentNode.removeChild(a);
  }
  function openShortcuts() { var d = $("#shortcuts"); if (d && !d.open) d.showModal(); }
  function closePalette() {
    if (!palette) return;
    if (palette.root.parentNode) palette.root.parentNode.removeChild(palette.root);
    var back = palette.opener;
    palette = null;
    if (back && doc.contains(back)) back.focus();
  }
  function openPalette() {
    if (palette) { closePalette(); return; }
    var opener = doc.activeElement;
    var input = el("input", { class: "au-cmdk__input", placeholder: "Jump to a page or pipeline, or run an action", "aria-label": "Command", autocomplete: "off", spellcheck: "false" });
    var list = el("ul", { class: "au-cmdk__list", role: "listbox", "aria-label": "Results" });
    var panel = el("div", { class: "au-cmdk__panel", role: "dialog", "aria-modal": "true", "aria-label": "Command palette" }, [
      el("div", { class: "au-cmdk__bar" }, [el("span", { class: "au-cmdk__prompt", "aria-hidden": "true" }), input]),
      list,
      el("div", { class: "au-cmdk__footer", html: '<span><kbd class="au-kbd">&uarr;</kbd><kbd class="au-kbd">&darr;</kbd> navigate</span><span><kbd class="au-kbd">Enter</kbd> open</span><span><kbd class="au-kbd">Esc</kbd> close</span>' })
    ]);
    var root = el("div", { class: "au-cmdk", role: "presentation" }, [panel]);
    doc.body.appendChild(root);
    palette = { root: root, opener: opener, items: [], index: 0, data: null };
    input.focus();
    root.addEventListener("mousedown", function (e) { if (e.target === root) closePalette(); });
    function actions() {
      return [
        { group: "Actions", title: "New pipeline", hint: "Create", run: function () { if ($("#new-pipeline")) $("#new-pipeline").showModal(); else navigate(base() + "/ui/pipelines?new=1"); } },
        { group: "Actions", title: "Toggle theme", hint: "T", run: function () { window.AtliqTheme && window.AtliqTheme.toggle(); } },
        { group: "Actions", title: "Show keyboard shortcuts", hint: "?", run: openShortcuts }
      ];
    }
    function build(data) {
      var items = [];
      (data.pages || []).forEach(function (p) { items.push({ group: "Pages", title: p.title, hint: "Page", url: p.url }); });
      (data.pipelines || []).forEach(function (p) {
        items.push({ group: "Pipelines", title: p.title, hint: p.hint || "Pipeline", url: p.url });
        items.push({ group: "Pipelines", title: "Search " + p.title, hint: "Search lab", url: p.search });
      });
      (data.docs || []).forEach(function (p) { items.push({ group: "Documentation", title: p.title, hint: "Docs", url: p.url }); });
      (data.products || []).forEach(function (p) { items.push({ group: "Atliq AI", title: p.title, hint: p.hint || "Product", url: p.url, full: true }); });
      return items.concat(actions());
    }
    function render() {
      var q = input.value.trim().toLowerCase();
      var shown = palette.all.filter(function (i) { return !q || (i.title + " " + i.hint + " " + i.group).toLowerCase().indexOf(q) !== -1; });
      palette.items = shown.slice(0, 40);
      palette.index = Math.min(palette.index, Math.max(palette.items.length - 1, 0));
      list.innerHTML = "";
      if (!palette.items.length) { list.appendChild(el("li", { class: "au-cmdk__empty", role: "presentation", text: "Nothing matches." })); return; }
      var group = null;
      palette.items.forEach(function (item, i) {
        if (item.group !== group) { group = item.group; list.appendChild(el("li", { class: "au-cmdk__group", role: "presentation", text: group })); }
        var row = el("li", { class: "au-cmdk__item", role: "option", id: "cmdk-" + i, "aria-selected": i === palette.index ? "true" : "false" }, [
          el("span", { class: "au-cmdk__item-main" }, [el("span", { class: "au-cmdk__item-title", text: item.title }), el("span", { class: "au-cmdk__item-hint", text: item.hint || "" })]),
          el("span", { class: "au-cmdk__item-end" }, [el("span", { class: "au-cmdk__arrow" })])
        ]);
        row.addEventListener("mousemove", function () { if (palette.index !== i) { palette.index = i; mark(); } });
        row.addEventListener("click", function () { choose(i); });
        list.appendChild(row);
      });
      input.setAttribute("aria-activedescendant", "cmdk-" + palette.index);
    }
    function mark() {
      $$(".au-cmdk__item", list).forEach(function (row, i) { row.setAttribute("aria-selected", i === palette.index ? "true" : "false"); });
      var current = $("#cmdk-" + palette.index);
      if (current) { current.scrollIntoView({ block: "nearest" }); input.setAttribute("aria-activedescendant", current.id); }
    }
    function choose(i) {
      var item = palette.items[i];
      if (!item) return;
      closePalette();
      if (item.run) item.run(); else if (item.url) navigate(item.url, item.full);
    }
    input.addEventListener("input", function () { palette.index = 0; render(); });
    input.addEventListener("keydown", function (e) {
      if (e.key === "ArrowDown") { e.preventDefault(); palette.index = Math.min(palette.index + 1, palette.items.length - 1); mark(); }
      else if (e.key === "ArrowUp") { e.preventDefault(); palette.index = Math.max(palette.index - 1, 0); mark(); }
      else if (e.key === "Enter") { e.preventDefault(); choose(palette.index); }
      else if (e.key === "Escape") { e.preventDefault(); closePalette(); }
      else if (e.key === "Tab") { e.preventDefault(); }
    });
    palette.all = actions();
    render();
    window.fetch(base() + "/ui/palette.json", { credentials: "same-origin" }).then(function (r) { return r.ok ? r.json() : null; }).then(function (data) {
      if (!data || !palette) return;
      palette.all = build(data);
      render();
    }).catch(function () { /* the actions still work */ });
  }
  doc.addEventListener("keydown", function (event) {
    var key = event.key;
    if ((event.ctrlKey || event.metaKey) && !event.altKey && (key === "k" || key === "K")) { event.preventDefault(); openPalette(); return; }
    if (key === "Escape") {
      if (palette) { closePalette(); return; }
      if (drawer() && !$("dialog[open]")) { closeDrawer(); return; }
    }
    if (isTyping(event.target) || event.ctrlKey || event.metaKey || event.altKey || palette) return;
    if (key === "/") {
      var search = $$("[data-focus-search]").filter(function (n) { return n.offsetParent !== null; })[0];
      if (search) { event.preventDefault(); search.focus(); if (search.select) search.select(); }
    } else if (key === "?") { event.preventDefault(); openShortcuts(); }
    else if (key === "t" || key === "T") { if (window.AtliqTheme) window.AtliqTheme.toggle(); }
  });
  doc.addEventListener("click", function (event) {
    if (event.target.closest && event.target.closest("[data-open-palette]")) { event.preventDefault(); openPalette(); }
    if (event.target.closest && event.target.closest("[data-open-shortcuts]")) { event.preventDefault(); openShortcuts(); }
    var menu = event.target.closest && event.target.closest("[data-menu-toggle]");
    var nav = $("#primary-nav");
    if (menu && nav) { var open = nav.getAttribute("data-open") === "true"; nav.setAttribute("data-open", open ? "false" : "true"); menu.setAttribute("aria-expanded", open ? "false" : "true"); }
    else if (nav && nav.getAttribute("data-open") === "true" && !(event.target.closest && event.target.closest("#primary-nav"))) { nav.setAttribute("data-open", "false"); var mb = $("[data-menu-toggle]"); if (mb) mb.setAttribute("aria-expanded", "false"); }
  });

  /* ------------------------------------------------------------------ copy buttons */
  function copyText(text, button) {
    function done() {
      if (!button) return;
      var label = button.querySelector("span");
      var original = label ? label.textContent : button.getAttribute("aria-label");
      button.setAttribute("data-copied", "true");
      button.classList.add("is-copied");
      if (label) label.textContent = "Copied";
      window.setTimeout(function () { button.removeAttribute("data-copied"); button.classList.remove("is-copied"); if (label && original) label.textContent = original; }, 1600);
    }
    if (navigator.clipboard && navigator.clipboard.writeText) navigator.clipboard.writeText(text).then(done, function () { fallback(); });
    else fallback();
    function fallback() {
      var area = el("textarea", { style: "position:fixed;opacity:0" });
      area.value = text; doc.body.appendChild(area); area.select();
      try { doc.execCommand("copy"); done(); } catch (_) { showToast({ message: "Could not copy. Select the text and copy it.", kind: "error" }); }
      doc.body.removeChild(area);
    }
  }
  doc.addEventListener("click", function (event) {
    var b = event.target.closest && event.target.closest("[data-copy], [data-copy-target], .au-code__copy");
    if (!b) return;
    event.preventDefault();
    var text = b.getAttribute("data-copy");
    if (text === null && b.getAttribute("data-copy-target")) { var t = $(b.getAttribute("data-copy-target")); text = t ? (t.value !== undefined && t.tagName !== "PRE" ? t.value : t.innerText) : ""; }
    if (text === null) { var code = b.closest(".au-code"); var pre = code && $("pre", code); text = pre ? pre.innerText : ""; }
    copyText(text, b);
  });

  /* ------------------------------------------------------------------ key-value editors (metadata and rules) */
  function serialize(editor) {
    var kind = editor.getAttribute("data-kv-editor");
    var rows = $$(".rag-kv-row", editor);
    var out;
    if (kind === "rules") {
      out = [];
      rows.forEach(function (row) {
        var v = $$("input", row).map(function (i) { return i.value.trim(); });
        if (v[0] && v[1]) { var set = {}; set[v[1]] = v[2] || ""; out.push({ path_regex: v[0], set: set }); }
      });
    } else {
      out = {};
      rows.forEach(function (row) {
        var v = $$("input", row).map(function (i) { return i.value.trim(); });
        if (v[0]) out[v[0]] = v[1] || "";
      });
    }
    var hidden = $("input[type=hidden][data-kv-output]", editor.parentNode);
    if (hidden) hidden.value = JSON.stringify(out);
    return out;
  }
  function addRow(editor, values) {
    var kind = editor.getAttribute("data-kv-editor");
    var rows = $(".rag-kv-rows", editor);
    var row = el("div", { class: "rag-kv-row" + (kind === "rules" ? " rag-kv-row--rule" : "") });
    var fields = kind === "rules"
      ? [["path_regex", "Path regex, e.g. ^/policies/([^/]+)/"], ["key", "Key"], ["value", "Value or $1"]]
      : [["key", "Key"], ["value", "Value (commas separate several)"]];
    fields.forEach(function (f, i) {
      row.appendChild(el("input", { class: "au-input au-input--sm" + (i === 0 && kind === "rules" ? " au-input--mono" : ""), "aria-label": f[1], placeholder: f[1], value: (values && values[i]) || "", autocomplete: "off" }));
    });
    row.appendChild(el("button", { type: "button", class: "au-btn au-btn--ghost au-btn--icon au-btn--sm", "aria-label": "Remove row", "data-kv-remove": "" }, [el("span", { class: "au-ic au-ic--cross", "aria-hidden": "true" })]));
    rows.appendChild(row);
    return row;
  }
  doc.addEventListener("click", function (event) {
    var add = event.target.closest && event.target.closest("[data-kv-add]");
    if (add) { var ed = add.closest("[data-kv-editor]"); var row = addRow(ed); var first = $("input", row); if (first) first.focus(); return; }
    var rm = event.target.closest && event.target.closest("[data-kv-remove]");
    if (rm) { var editor = rm.closest("[data-kv-editor]"); rm.closest(".rag-kv-row").remove(); serialize(editor); }
  });
  doc.addEventListener("input", function (event) {
    var editor = event.target.closest && event.target.closest("[data-kv-editor]");
    if (editor) serialize(editor);
  });
  function initEditors(root) {
    $$("[data-kv-editor]", root).forEach(function (editor) {
      if (editor.getAttribute("data-ready")) return;
      editor.setAttribute("data-ready", "true");
      var seed = [];
      try { seed = JSON.parse(editor.getAttribute("data-seed") || "[]"); } catch (_) { seed = []; }
      seed.forEach(function (values) { addRow(editor, values); });
      serialize(editor);
    });
  }

  /* ------------------------------------------------------------------ upload zone */
  var ALLOWED = ["pdf", "docx", "xlsx", "html", "htm", "md", "markdown", "txt"];
  function humanSize(n) { return n < 1024 ? n + " B" : n < 1048576 ? (n / 1024).toFixed(1) + " KB" : (n / 1048576).toFixed(1) + " MB"; }
  function uploadFiles(zone, files) {
    var list = $(".rag-file-list", zone.closest("[data-upload-root]"));
    var url = zone.getAttribute("data-url");
    var maxMb = parseInt(zone.getAttribute("data-max-mb") || "25", 10);
    var editor = $("[data-kv-editor=meta]", zone.closest("[data-upload-root]") || doc);
    var metadata = editor ? serialize(editor) : {};
    var pending = 0, done = 0;
    function finished() {
      done += 1;
      if (done === pending) {
        var target = $("#document-table");
        if (target && window.htmx) window.htmx.ajax("GET", zone.getAttribute("data-refresh"), { target: "#document-table", swap: "outerHTML" });
        liveKick();
      }
    }
    Array.prototype.forEach.call(files, function (file) {
      var ext = (file.name.split(".").pop() || "").toLowerCase();
      var row = el("li", { class: "au-file" });
      var status = el("span", { class: "au-file__size", text: humanSize(file.size) });
      row.appendChild(el("span", { class: "au-file__name", text: file.name }));
      row.appendChild(status);
      list.appendChild(row);
      function fail(message) { row.appendChild(el("div", { class: "au-field__error au-file__error", role: "alert", text: message })); }
      if (ALLOWED.indexOf(ext) === -1) { fail("." + ext + " files are not supported. Use PDF, DOCX, XLSX, HTML, Markdown or text."); return; }
      if (file.size > maxMb * 1048576) { fail("This file is larger than " + maxMb + " MB."); return; }
      if (file.size === 0) { fail("This file is empty."); return; }
      pending += 1;
      var bar = el("div", { class: "au-progress au-progress--sm au-progress--active au-file__progress", role: "progressbar", "aria-valuemin": "0", "aria-valuemax": "100", "aria-valuenow": "0", "aria-label": "Uploading " + file.name, style: "--au-progress:0%" }, [el("div", { class: "au-progress__track" }, [el("div", { class: "au-progress__bar" })])]);
      row.appendChild(bar);
      var form = new FormData();
      form.append("file", file);
      if (Object.keys(metadata).length) {
        var prepared = {};
        Object.keys(metadata).forEach(function (k) { var v = metadata[k]; prepared[k] = v.indexOf(",") !== -1 ? v.split(",").map(function (s) { return s.trim(); }).filter(Boolean) : v; });
        form.append("metadata", JSON.stringify(prepared));
      }
      var xhr = new XMLHttpRequest();
      xhr.open("POST", url);
      xhr.setRequestHeader("X-CSRF-Token", csrf());
      xhr.setRequestHeader("Accept", "application/json");
      xhr.upload.addEventListener("progress", function (e) {
        if (!e.lengthComputable) return;
        var pct = Math.round((e.loaded / e.total) * 100);
        bar.style.setProperty("--au-progress", pct + "%"); bar.setAttribute("aria-valuenow", String(pct));
      });
      xhr.addEventListener("load", function () {
        var body = {};
        try { body = JSON.parse(xhr.responseText); } catch (_) { body = {}; }
        bar.classList.remove("au-progress--active");
        if (xhr.status === 200 || xhr.status === 202) {
          bar.classList.add("au-progress--done"); bar.style.setProperty("--au-progress", "100%");
          status.textContent = body.duplicate ? "Already indexed" : "Queued for indexing";
          if (!body.duplicate && body.document_id) { row.setAttribute("data-upload-doc", body.document_id); status.setAttribute("data-upload-status", ""); }
        } else { bar.remove(); fail(body.message || ("Upload failed (" + xhr.status + ")")); }
        finished();
      });
      xhr.addEventListener("error", function () { bar.remove(); fail("The upload could not reach the server."); finished(); });
      xhr.send(form);
    });
  }
  doc.addEventListener("change", function (event) {
    var input = event.target;
    if (input.matches && input.matches("[data-upload-input]")) { var zone = input.closest("[data-upload]"); uploadFiles(zone, input.files); input.value = ""; }
  });
  ["dragenter", "dragover"].forEach(function (name) {
    doc.addEventListener(name, function (event) { var zone = event.target.closest && event.target.closest("[data-upload]"); if (zone) { event.preventDefault(); zone.classList.add("is-dragover"); } });
  });
  ["dragleave", "drop"].forEach(function (name) {
    doc.addEventListener(name, function (event) {
      var zone = event.target.closest && event.target.closest("[data-upload]");
      if (!zone) return;
      event.preventDefault(); zone.classList.remove("is-dragover");
      if (name === "drop" && event.dataTransfer && event.dataTransfer.files.length) uploadFiles(zone, event.dataTransfer.files);
    });
  });

  /* ------------------------------------------------------------------ new pipeline form: live validation */
  function validateNewPipeline(form) {
    var limit = parseInt(form.getAttribute("data-limit") || "512", 10);
    var name = form.elements.name.value.trim();
    var max = parseInt(form.elements.chunk_max_tokens.value, 10);
    var overlap = parseInt(form.elements.chunk_overlap_tokens.value, 10);
    var errors = {};
    if (name && !/^[A-Za-z0-9][A-Za-z0-9_-]{0,39}$/.test(name)) errors.name = "Use letters, digits, _ and -, up to 40 characters, starting with a letter or digit.";
    if (!(max >= 8)) errors.chunk_max_tokens = "Enter a chunk size of at least 8 tokens.";
    else if (max + 32 > limit) errors.chunk_max_tokens = "Max tokens + 32 must not exceed " + limit + ". Use at most " + (limit - 32) + ".";
    if (!(overlap >= 0)) errors.chunk_overlap_tokens = "Enter the overlap in tokens (0 or more).";
    else if (max >= 8 && overlap >= max) errors.chunk_overlap_tokens = "The overlap must be smaller than the chunk size.";
    ["name", "chunk_max_tokens", "chunk_overlap_tokens"].forEach(function (field) {
      var input = form.elements[field];
      var holder = $('[data-error-for="' + field + '"]', form);
      if (!holder) return;
      if (errors[field]) { holder.textContent = errors[field]; holder.hidden = false; input.setAttribute("aria-invalid", "true"); }
      else { holder.textContent = ""; holder.hidden = true; input.removeAttribute("aria-invalid"); }
    });
    var submit = $("[type=submit]", form);
    if (submit) submit.disabled = !!Object.keys(errors).length || !name;
    return errors;
  }
  doc.addEventListener("input", function (event) {
    var form = event.target.closest && event.target.closest("[data-new-pipeline]");
    if (form) validateNewPipeline(form);
  });
  doc.addEventListener("click", function (event) {
    var step = event.target.closest && event.target.closest("[data-step]");
    if (!step) return;
    var input = $(step.getAttribute("data-step-target"));
    if (!input) return;
    var delta = parseInt(step.getAttribute("data-step"), 10);
    var min = parseInt(input.min || "1", 10), max = parseInt(input.max || "50", 10);
    input.value = Math.min(max, Math.max(min, (parseInt(input.value, 10) || min) + delta));
    input.dispatchEvent(new Event("input", { bubbles: true }));
  });

  /* ------------------------------------------------------------------ tabs */
  function selectTab(name) {
    $$("[role=tab][data-tab]").forEach(function (tab) {
      var on = tab.getAttribute("data-tab") === name;
      tab.setAttribute("aria-selected", on ? "true" : "false");
      tab.setAttribute("tabindex", on ? "0" : "-1");
    });
  }
  doc.addEventListener("htmx:beforeRequest", function (event) {
    var elt = event.detail.elt;
    if (elt.matches && elt.matches("[role=tab][data-tab]")) selectTab(elt.getAttribute("data-tab"));
  });
  doc.addEventListener("htmx:afterSwap", function (event) {
    var root = event.detail.target;
    var marker = root && root.querySelector && root.querySelector("[data-tab-active]");
    if (marker) selectTab(marker.getAttribute("data-tab-active"));
    if (root && root.removeAttribute) root.removeAttribute("aria-busy");
  });
  doc.addEventListener("keydown", function (event) {
    var tab = event.target.closest && event.target.closest("[role=tab]");
    if (!tab || !/^(ArrowLeft|ArrowRight|Home|End)$/.test(event.key)) return;
    var tabs = $$("[role=tab]:not([disabled])", tab.parentNode);
    var i = tabs.indexOf(tab);
    var next = event.key === "ArrowRight" ? tabs[(i + 1) % tabs.length] : event.key === "ArrowLeft" ? tabs[(i - 1 + tabs.length) % tabs.length] : event.key === "Home" ? tabs[0] : tabs[tabs.length - 1];
    event.preventDefault(); next.focus(); next.click();
  });

  /* ------------------------------------------------------------------ labs: filters, recall, curl, citations */
  function filterState(root) { try { return JSON.parse($("input[name=filters]", root).value || "[]"); } catch (_) { return []; } }
  function renderFilters(root) {
    var chips = filterState(root), box = $(".rag-filter-list", root);
    box.innerHTML = "";
    chips.forEach(function (c, i) {
      var label = c.op === "is" ? c.key + " = " + c.values[0] : c.key + " in [" + c.values.join(", ") + "]";
      var tag = el("span", { class: "au-tag" }, [doc.createTextNode(label), el("button", { type: "button", class: "au-tag__remove", "aria-label": "Remove filter " + c.key, "data-filter-remove": String(i) })]);
      box.appendChild(tag);
    });
    var hint = $("[data-filters-empty]", root);
    if (hint) hint.hidden = chips.length > 0;
  }
  function setFilters(root, chips) { $("input[name=filters]", root).value = JSON.stringify(chips); renderFilters(root); }
  doc.addEventListener("click", function (event) {
    var root = event.target.closest && event.target.closest("[data-filters]");
    if (!root) return;
    var remove = event.target.closest("[data-filter-remove]");
    if (remove) { var chips = filterState(root); chips.splice(parseInt(remove.getAttribute("data-filter-remove"), 10), 1); setFilters(root, chips); return; }
    if (event.target.closest("[data-filter-add]")) addFilter(root);
  });
  doc.addEventListener("keydown", function (event) {
    var root = event.target.closest && event.target.closest("[data-filters]");
    if (root && event.key === "Enter" && event.target.closest(".rag-filter-add")) { event.preventDefault(); addFilter(root); }
  });
  function addFilter(root) {
    var key = $("[data-filter-key]", root), op = $("[data-filter-op]", root), values = $("[data-filter-values]", root);
    var error = $("[data-filter-error]", root);
    var k = key.value.trim();
    var v = values.value.split(",").map(function (s) { return s.trim(); }).filter(Boolean);
    var chips = filterState(root);
    var message = "";
    if (!k) message = "Give the metadata key.";
    else if (!v.length) message = "Give at least one value.";
    else if (v.length > 100) message = "At most 100 values per filter.";
    else if (chips.some(function (c) { return c.key === k; })) message = "There is a filter on " + k + " already. Remove it first.";
    else if (op.value === "is" && v.length > 1) message = "\"is\" takes one value. Use \"any of\" for several.";
    if (message) { error.textContent = message; error.hidden = false; (k ? values : key).focus(); return; }
    error.hidden = true; error.textContent = "";
    chips.push({ key: k, op: op.value, values: v });
    setFilters(root, chips);
    key.value = ""; values.value = ""; key.focus();
  }

  function recallKey(form) { return "atliq-rag-recall-" + form.getAttribute("data-lab"); }
  function renderRecall(form) {
    var box = $("[data-recall]", form.closest("[data-lab-root]") || doc);
    if (!box) return;
    var items = storage(recallKey(form)) || [];
    var list = $("ul", box);
    list.innerHTML = "";
    box.hidden = !items.length;
    items.forEach(function (item, i) {
      var button = el("button", { type: "button", "data-recall-index": String(i), title: item.q }, [el("span", { class: "rag-clip", text: item.q }), el("span", { class: "rag-muted rag-mono", text: item.mode })]);
      list.appendChild(el("li", {}, [button]));
    });
  }
  function rememberQuery(form) {
    var data = { q: form.elements.query.value.trim(), collection: form.elements.collection.value, mode: form.elements.mode.value, top_k: form.elements.top_k.value, filters: form.elements.filters.value };
    if (!data.q) return;
    var items = (storage(recallKey(form)) || []).filter(function (i) { return !(i.q === data.q && i.collection === data.collection); });
    items.unshift(data);
    storage(recallKey(form), items.slice(0, 10));
    renderRecall(form);
  }
  doc.addEventListener("htmx:afterRequest", function (event) {
    var form = event.detail.elt;
    if (form.matches && form.matches("form[data-lab]") && event.detail.successful) rememberQuery(form);
  });
  doc.addEventListener("click", function (event) {
    var b = event.target.closest && event.target.closest("[data-recall-index]");
    if (!b) return;
    var form = $("form[data-lab]");
    var item = (storage(recallKey(form)) || [])[parseInt(b.getAttribute("data-recall-index"), 10)];
    if (!item) return;
    form.elements.query.value = item.q;
    if (item.collection && form.elements.collection.querySelector('option[value="' + item.collection + '"]')) form.elements.collection.value = item.collection;
    var radio = form.querySelector('input[name=mode][value="' + item.mode + '"]'); if (radio) radio.checked = true;
    form.elements.top_k.value = item.top_k;
    setFilters(form, JSON.parse(item.filters || "[]"));
    if (window.htmx) window.htmx.trigger(form, "submit");
  });
  function filtersObject(chips) {
    var out = {};
    chips.forEach(function (c) { out[c.key] = c.op === "is" ? c.values[0] : { any_of: c.values }; });
    return out;
  }
  doc.addEventListener("click", function (event) {
    var b = event.target.closest && event.target.closest("[data-curl]");
    if (!b) return;
    var form = $("form[data-lab]");
    var lab = form.getAttribute("data-lab");
    var chips = filterState(form);
    var body = lab === "answer" ? { question: form.elements.query.value.trim() } : { query: form.elements.query.value.trim() };
    body.mode = form.elements.mode.value;
    body.top_k = parseInt(form.elements.top_k.value, 10) || 8;
    if (chips.length) body.filters = filtersObject(chips);
    var name = form.elements.collection.selectedOptions[0] ? form.elements.collection.selectedOptions[0].text : form.elements.collection.value;
    var cmd = "curl -s -X POST \"" + window.location.origin + base() + "/v1/collections/" + name + "/" + (lab === "answer" ? "answer" : "query") + "\" \\\n  -H \"Authorization: Bearer $RAG_KEY\" \\\n  -H \"Content-Type: application/json\" \\\n  -d '" + JSON.stringify(body).replace(/'/g, "'\\''") + "'";
    copyText(cmd, b);
    showToast({ message: "curl command copied. It reads the key from $RAG_KEY." });
  });
  function hot(target, on) {
    var n = target.getAttribute("data-cite");
    var card = n && doc.getElementById("excerpt-" + n);
    if (card) card.classList.toggle("is-hot", on);
    target.classList.toggle("is-hot", on);
  }
  doc.addEventListener("mouseover", function (e) { var c = e.target.closest && e.target.closest(".au-cite[data-cite]"); if (c) hot(c, true); });
  doc.addEventListener("mouseout", function (e) { var c = e.target.closest && e.target.closest(".au-cite[data-cite]"); if (c) hot(c, false); });
  doc.addEventListener("focusin", function (e) { var c = e.target.closest && e.target.closest(".au-cite[data-cite]"); if (c) hot(c, true); });
  doc.addEventListener("focusout", function (e) { var c = e.target.closest && e.target.closest(".au-cite[data-cite]"); if (c) hot(c, false); });
  doc.addEventListener("click", function (e) {
    var c = e.target.closest && e.target.closest(".au-cite[data-cite]");
    if (c) {
      var card = doc.getElementById("excerpt-" + c.getAttribute("data-cite"));
      if (card) { card.scrollIntoView({ behavior: reduced ? "auto" : "smooth", block: "center" }); card.focus({ preventScroll: true }); }
      return;
    }
    var more = e.target.closest && e.target.closest("[data-toggle-clamp]");
    if (more) {
      var text = doc.getElementById(more.getAttribute("data-toggle-clamp"));
      var clamped = text.classList.toggle("is-clamped");
      more.textContent = clamped ? "Show more" : "Show less";
      more.setAttribute("aria-expanded", clamped ? "false" : "true");
    }
  });
  function clampButtons(root) {
    $$(".rag-excerpt__text.is-clamped", root).forEach(function (text) {
      var button = $('[data-toggle-clamp="' + text.id + '"]');
      if (button) button.hidden = text.scrollHeight <= text.clientHeight + 2;
    });
  }

  /* ------------------------------------------------------------------ rule tester */
  doc.addEventListener("htmx:configRequest", function (event) {
    var form = event.detail.elt;
    if (form.matches && form.matches("[data-rule-test]")) {
      var editor = $("[data-kv-editor=rules]", form.closest("form") || doc);
      event.detail.parameters.rules = JSON.stringify(editor ? serialize(editor) : []);
    }
  });

  /* ------------------------------------------------------------------ small widgets */
  // typed-name confirmation (delete a pipeline)
  doc.addEventListener("input", function (event) {
    var input = event.target.closest && event.target.closest("[data-confirm-input]");
    if (!input) return;
    var form = input.closest("form");
    var button = $("[data-confirm-button]", form);
    if (button) button.disabled = input.value.trim() !== form.getAttribute("data-confirm-name");
  });
  // details-based menus close on an outside click, on Escape and when an item is chosen
  doc.addEventListener("click", function (event) {
    $$("details[data-dropdown][open]").forEach(function (menu) {
      if (!menu.contains(event.target) || (event.target.closest && event.target.closest(".au-menu__item"))) menu.removeAttribute("open");
    });
  });
  doc.addEventListener("keydown", function (event) {
    if (event.key !== "Escape") return;
    $$("details[data-dropdown][open]").forEach(function (menu) { menu.removeAttribute("open"); var s = $("summary", menu); if (s) s.focus(); });
  });
  // the help under "Default mode" describes the selected mode
  doc.addEventListener("change", function (event) {
    var radio = event.target;
    if (!radio.matches || !radio.matches("input[type=radio][name=mode]")) return;
    var scope = radio.closest(".au-field") || doc;
    $$("[data-mode-help]", scope).forEach(function (note) { note.hidden = note.getAttribute("data-mode-help") !== radio.value; });
  });
  // folder or crawl fields
  doc.addEventListener("change", function (event) {
    var radio = event.target;
    if (!radio.matches || !radio.matches("[data-source-type]")) return;
    var form = radio.closest("form");
    $$("[data-for]", form).forEach(function (part) { part.hidden = part.getAttribute("data-for") !== radio.value; });
  });
  // the export download link follows the options
  function syncExport() {
    var form = $("#export-form");
    var link = $("#export-download");
    if (!form || !link) return;
    var params = [];
    if (form.elements.include_documents && form.elements.include_documents.checked) params.push("include_documents=1");
    if (form.elements.include_queries && form.elements.include_queries.checked) params.push("include_queries=1");
    link.href = link.getAttribute("data-export-base") + (params.length ? "?" + params.join("&") : "");
    var blocked = !!$("[data-export-error]", form);
    link.setAttribute("aria-disabled", blocked ? "true" : "false");
    link.style.pointerEvents = blocked ? "none" : "";
    link.style.opacity = blocked ? "0.4" : "";
  }
  doc.addEventListener("change", function (event) { if (event.target.closest && event.target.closest("#export-form")) syncExport(); });
  doc.addEventListener("htmx:afterSwap", function (event) { if (event.detail.target && event.detail.target.id && event.detail.target.id.indexOf("export") === 0) syncExport(); });

  /* ------------------------------------------------------------------ theme toggle
     The button's label already says what it does ("Switch to dark theme"), so it is not also a pressed toggle. */
  function plainThemeToggle() {
    $$("[data-au-theme-toggle]").forEach(function (button) { button.removeAttribute("aria-pressed"); });
  }
  new MutationObserver(function (records) {
    records.forEach(function (r) { if (r.target.hasAttribute("data-au-theme-toggle")) r.target.removeAttribute("aria-pressed"); });
  }).observe(doc.documentElement, { subtree: true, attributes: true, attributeFilter: ["aria-pressed"], attributeOldValue: false });
  doc.addEventListener("DOMContentLoaded", plainThemeToggle);

  /* ------------------------------------------------------------------ live pipeline page
     The header counts, the stage rail, the tab badges, the document table and the upload rows follow the server:
     the page asks for a small summary every few seconds (sooner while work is running) and refreshes what changed. */
  var live = { timer: null, url: "", sig: "", busy: false };
  function liveRoot() { return $("[data-live-url]"); }
  function setText(selector, text) { var node = $(selector); if (node && node.textContent !== text) node.textContent = text; }
  function groups(n) { return Number(n).toLocaleString("en-US"); }
  function trackedUploads() { return $$("[data-upload-doc]").filter(function (li) { return li.getAttribute("data-upload-final") !== "1"; }); }
  function applySummary(s) {
    setText('[data-live="documents"]', groups(s.documents));
    setText('[data-live="doc-note"]', s.failed + " failed · " + s.processing + " processing");
    setText('[data-live="chunks"]', groups(s.chunks));
    setText('[data-live="stage-sources"]', s.sources + " defined");
    setText('[data-live="stage-index"]', groups(s.chunks) + " rows");
    setText('[data-live="tab-documents"]', String(s.documents));
    setText('[data-live="tab-sources"]', String(s.sources));
    var jobs = $('[data-live="tab-jobs"]');
    if (jobs) {
      var text = s.jobs_active ? s.jobs_active + " active" : String(s.jobs_total);
      if (jobs.textContent !== text) jobs.textContent = text;
      jobs.hidden = !s.jobs_active && !s.jobs_total;
    }
    var step = $('[data-live-step="sources"]');
    if (step) { step.classList.toggle("is-done", s.sources > 0); step.classList.toggle("is-pending", s.sources === 0); }
    trackedUploads().forEach(function (li) {
      var info = (s.document_status || {})[li.getAttribute("data-upload-doc")];
      var label = $("[data-upload-status]", li);
      if (!info || !label) return;
      if (info.status === "ready") { label.textContent = "Indexed"; li.setAttribute("data-upload-final", "1"); }
      else if (info.status === "failed") { label.textContent = "Indexing failed" + (info.error ? ": " + info.error : ""); li.setAttribute("data-upload-final", "1"); }
      else label.textContent = "Indexing";
    });
    var sig = [s.documents, s.processing, s.failed, s.chunks, s.sources, s.jobs_total, s.jobs_active].join("|");
    if (sig !== live.sig && window.htmx) {
      var base = (liveRoot().getAttribute("data-live-url") || "").replace(/\/summary$/, "");
      var table = $("#document-table");
      if (table && $$("tbody tr", table).length <= 25 && !$("details[open]", table)) {
        var chip = $(".au-chip[aria-pressed=true]", table);
        var status = chip ? ((chip.getAttribute("hx-get") || "").split("status=")[1] || "") : "";
        var q = $("#doc-search"), query = q ? encodeURIComponent(q.value) : "";
        window.htmx.ajax("GET", base + "/documents?status=" + status + "&q=" + query, { target: "#document-table", swap: "outerHTML" });
      }
      if ($("#job-table")) window.htmx.ajax("GET", base + "/jobs", { target: "#job-table", swap: "outerHTML" });
      if ($("#source-list") && !$("dialog[open]")) window.htmx.ajax("GET", base + "/sources", { target: "#source-list", swap: "outerHTML" });
    }
    live.sig = sig;
    live.busy = s.processing > 0 || s.jobs_active > 0 || trackedUploads().length > 0;
  }
  function liveTick() {
    live.timer = null;
    var root = liveRoot();
    if (!root) { live.url = ""; return; }
    var url = root.getAttribute("data-live-url");
    if (url !== live.url) { live.url = url; live.sig = root.getAttribute("data-live-sig") || ""; }
    var ids = trackedUploads().map(function (li) { return li.getAttribute("data-upload-doc"); }).slice(0, 50);
    var request = window.fetch(url + (ids.length ? "?docs=" + ids.join(",") : ""), { credentials: "same-origin", headers: { Accept: "application/json" } });
    request.then(function (r) { return r.ok ? r.json() : null; }).then(function (data) { if (data && liveRoot()) applySummary(data); })
      .catch(function () { /* the next tick tries again */ })
      .then(liveSchedule);
  }
  function liveSchedule(delay) {
    if (live.timer || !liveRoot()) return;
    var wait = typeof delay === "number" ? delay : (doc.hidden ? 15000 : live.busy ? 2000 : 5000);
    live.timer = window.setTimeout(liveTick, wait);
  }
  function liveKick() {
    if (!liveRoot()) return;
    live.busy = true;
    if (live.timer) { window.clearTimeout(live.timer); live.timer = null; }
    liveSchedule(400);
  }
  doc.addEventListener("htmx:afterRequest", function (event) {
    var path = event.detail && event.detail.pathInfo ? event.detail.pathInfo.requestPath || "" : "";
    if (/\/(sync|ingest|reindex)$/.test(path) || /\/sources$/.test(path) || /\/documents\/[^/]+$/.test(path)) liveKick();
  });
  doc.addEventListener("visibilitychange", function () { if (!doc.hidden) liveKick(); });

  /* ------------------------------------------------------------------ page init (first load and every swap) */
  function init(root) {
    liveSchedule(1500);
    plainThemeToggle();
    initEditors(root);
    $$("form[data-new-pipeline]", root).forEach(validateNewPipeline);
    $$("[data-filters]", root).forEach(renderFilters);
    $$("form[data-lab]", root).forEach(renderRecall);
    clampButtons(root);
    $$("dialog[data-reopen]", root).forEach(function (d) { d.removeAttribute("data-reopen"); if (!d.open) d.showModal(); });
    if (root === doc && /[?&]new=1/.test(window.location.search) && $("#new-pipeline") && !$("#new-pipeline").open) {
      $("#new-pipeline").showModal();
    }
  }
  doc.addEventListener("htmx:load", function (event) { init(event.target && event.target.querySelector ? event.target : doc); });
  doc.addEventListener("DOMContentLoaded", function () { init(doc); });
  doc.addEventListener("htmx:afterSettle", function (event) { clampButtons(event.target || doc); });
})();
