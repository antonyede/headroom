/* Headroom design preview: progressive enhancement only, no dependencies.
   Nothing here talks to Sonarr, Radarr or Tautulli; "removals" live in this browser. */
(function () {
  "use strict";

  var STORE_KEY = "headroom.preview.v1";
  var GRACE_MS = 24 * 60 * 60 * 1000;
  var page = document.body.getAttribute("data-page");
  var params = new URLSearchParams(location.search);

  function $(sel, root) { return (root || document).querySelector(sel); }
  function $$(sel, root) { return Array.prototype.slice.call((root || document).querySelectorAll(sel)); }
  function el(tag, cls, text) {
    var e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text !== undefined) e.textContent = text;
    return e;
  }
  function icon(name) {
    var ns = "http://www.w3.org/2000/svg";
    var svg = document.createElementNS(ns, "svg");
    svg.setAttribute("class", "icon");
    svg.setAttribute("aria-hidden", "true");
    var use = document.createElementNS(ns, "use");
    use.setAttribute("href", "#i-" + name);
    svg.appendChild(use);
    return svg;
  }
  function plural(n, one, many) { return n + " " + (n === 1 ? one : many || one + "s"); }

  // Same rules as the `size` template filter.
  function trim(s) { return s.indexOf(".") < 0 ? s : s.replace(/0+$/, "").replace(/\.$/, ""); }
  function fmtSize(b) {
    var G = Math.pow(1024, 3);
    if (b >= 1024 * G) return trim((b / (1024 * G)).toFixed(2)) + " TB";
    if (b >= 100 * G) return Math.round(b / G) + " GB";
    if (b >= G) return trim((b / G).toFixed(1)) + " GB";
    return Math.round(b / Math.pow(1024, 2)) + " MB";
  }

  /* ---------- remembered choices ---------- */

  var store = load();
  function load() {
    try {
      var s = JSON.parse(localStorage.getItem(STORE_KEY));
      if (s && s.kept && s.pending) return s;
    } catch (e) { /* private mode or bad data: start fresh */ }
    return { kept: {}, pending: [] };
  }
  function save() {
    try { localStorage.setItem(STORE_KEY, JSON.stringify(store)); } catch (e) { /* not persisted */ }
    updateBadge();
  }
  function pendingIds() {
    var ids = {};
    store.pending.forEach(function (batch) {
      batch.items.forEach(function (it) { ids[it.id] = true; });
    });
    return ids;
  }
  function waitingBatches() {
    var now = Date.now();
    return store.pending.filter(function (b) { return b.at + GRACE_MS > now; });
  }
  function isKept(id, dflt) { return id in store.kept ? store.kept[id] : dflt; }

  function updateBadge() {
    var n = waitingBatches().reduce(function (a, b) { return a + b.items.length; }, 0);
    $$("[data-pending-badge]").forEach(function (badge) {
      badge.hidden = !n;
      badge.textContent = n;
      badge.setAttribute("aria-label", n + " scheduled for removal");
    });
  }

  /* ---------- toast ---------- */

  var toast = $("[data-toast]"), toastTimer;
  function showToast(text, undo) {
    var action = $("[data-toast-action]", toast);
    $("[data-toast-text]", toast).textContent = text;
    action.hidden = !undo;
    action.onclick = undo ? function () { toast.hidden = true; undo(); } : null;
    toast.hidden = false;
    armToast(undo ? 8000 : 4000);
  }
  function armToast(ms) {
    clearTimeout(toastTimer);
    toastTimer = setTimeout(function () { toast.hidden = true; }, ms);
  }
  ["pointerenter", "focusin"].forEach(function (ev) {
    toast.addEventListener(ev, function () { clearTimeout(toastTimer); });
  });
  ["pointerleave", "focusout"].forEach(function (ev) {
    toast.addEventListener(ev, function () { armToast(4000); });
  });

  /* ---------- shared ---------- */

  document.addEventListener("click", function (ev) {
    var row = ev.target.closest(".item-main[aria-controls]");
    if (row) {
      var open = row.getAttribute("aria-expanded") === "true";
      row.setAttribute("aria-expanded", String(!open));
      document.getElementById(row.getAttribute("aria-controls")).hidden = open;
      return;
    }
    if (ev.target.closest("[data-reset-preview]")) {
      try { localStorage.removeItem(STORE_KEY); } catch (e) { /* nothing stored */ }
      location.reload();
    }
  });

  /* ---------- overview ---------- */

  function initOverview() {
    var hero = $("[data-hero]"), data = $("#items-data");
    if (!hero || !data) return;
    var items = JSON.parse(data.textContent);
    var pending = pendingIds(), bytes = 0, count = 0;
    items.forEach(function (it) {
      if (it.stale_12 && !pending[it.id] && !isKept(it.id, it.protected)) { bytes += it.bytes; count++; }
    });
    var used = +hero.getAttribute("data-used"), total = +hero.getAttribute("data-total");
    $("[data-hero-bytes]", hero).textContent = fmtSize(bytes);
    $("[data-hero-count]", hero).textContent = count;
    $("[data-hero-after]", hero).textContent = Math.round((used - bytes) / total * 100);
    var waiting = waitingBatches();
    if (waiting.length) {
      var sum = waiting.reduce(function (a, b) {
        return a + b.items.reduce(function (x, it) { return x + it.bytes; }, 0);
      }, 0);
      var note = el("p", "hero-sub");
      var link = el("a", "", fmtSize(sum) + " is already scheduled for removal.");
      link.href = $(".hero-actions a", hero).href;
      note.appendChild(link);
      hero.insertBefore(note, $(".hero-actions", hero));
    }
  }

  /* ---------- reclaim ---------- */

  function initReclaim() {
    var list = $("[data-items]");
    if (!list) return;

    var keptBox = $("[data-kept]"), keptList = $("[data-kept-list]");
    var form = $("[data-filters]"), dock = $("[data-dock]"), sheet = $("[data-sheet]");
    var selectAll = $("[data-select-all]");
    var failNext = params.get("fail") === "1";
    var used = +list.getAttribute("data-used"), total = +list.getAttribute("data-total");
    var selected = {}, visible = [], lastBatch = null, busy = false, closeTimer;

    var rows = $$(".item", list).map(function (li) {
      var d = li.dataset;
      return {
        li: li, id: d.id, kind: d.kind, bytes: +d.bytes, title: d.title, name: d.name,
        never: d.never === "1", stale6: d.stale6 === "1", stale12: d.stale12 === "1",
        last: +d.last, added: +d.added, protected: d.protected === "1",
        seeding: d.seeding === "1", manager: d.manager,
        check: $("[data-select]", li), keep: $("[data-keep]", li)
      };
    });
    var byId = {};
    rows.forEach(function (r) { byId[r.id] = r; });

    ["when", "type"].forEach(function (name) {
      var value = params.get(name);
      var input = value && form.querySelector('input[name="' + name + '"][value="' + CSS.escape(value) + '"]');
      if (input) input.checked = true;
    });
    if (params.get("sort")) form.elements.sort.value = params.get("sort");
    if (!form.elements.sort.value) form.elements.sort.value = "size";

    var SORTS = {
      size: function (a, b) { return b.bytes - a.bytes; },
      idle: function (a, b) { return (a.last || a.added) - (b.last || b.added); },
      added: function (a, b) { return a.added - b.added; },
      title: function (a, b) { return a.name.localeCompare(b.name, undefined, { numeric: true }); }
    };

    function matches(r, when) {
      if (when === "6") return r.stale6;
      if (when === "12") return r.stale12;
      // New arrivals nobody has got to yet are only listed under "Everything".
      if (when === "never") return r.never && r.stale6;
      return true;
    }

    function render() {
      var when = form.elements.when.value, type = form.elements.type.value;
      var pending = pendingIds(), kept = 0;
      visible = [];
      rows.slice().sort(SORTS[form.elements.sort.value]).forEach(function (r) {
        var keptRow = isKept(r.id, r.protected);
        var typeOk = type === "all" || r.kind === type;
        var show = !pending[r.id] && typeOk && (keptRow || matches(r, when));
        r.keep.setAttribute("aria-pressed", String(keptRow));
        r.keep.title = keptRow ? "Kept: never suggested" : "Keep";
        (keptRow ? keptList : list).appendChild(r.li);
        r.li.hidden = !show;
        if (show && keptRow) kept++;
        if (show && !keptRow) visible.push(r);
        if (!show || keptRow) delete selected[r.id];
      });

      keptBox.hidden = !kept;
      $("[data-kept-count]").textContent = kept;
      list.hidden = !visible.length;
      $(".list-head").hidden = !visible.length;
      $("[data-filter-empty]").hidden = !!visible.length;

      var bytes = sumBytes(visible), n = visible.length;
      var summary = $("[data-result-summary]");
      if (summary) {
        summary.textContent = !n ? "Nothing matches these filters." :
          when === "all" ? plural(n, "film or season", "films and seasons") + ", " + fmtSize(bytes) + " in total." :
          fmtSize(bytes) + " in " + plural(n, "item") + (when === "never" ?
            " added over 6 months ago and never watched." : " nobody has watched in " + when + " months.");
      }
      renderSelection();
      renderPending();
    }

    function sumBytes(items) { return items.reduce(function (a, r) { return a + r.bytes; }, 0); }
    function selection() { return visible.filter(function (r) { return selected[r.id]; }); }

    function renderSelection() {
      var sel = selection();
      rows.forEach(function (r) {
        r.check.checked = !!selected[r.id];
        r.li.classList.toggle("is-selected", !!selected[r.id]);
      });
      selectAll.checked = !!visible.length && sel.length === visible.length;
      selectAll.indeterminate = !!sel.length && sel.length < visible.length;
      selectAll.nextElementSibling.textContent = sel.length === visible.length && sel.length ?
        "Deselect all" : "Select all " + visible.length;
      dock.hidden = !sel.length;
      $("[data-dock-count]").textContent = sel.length + " selected";
      $("[data-dock-bytes]").textContent = fmtSize(sumBytes(sel));
    }

    function syncUrl() {
      var q = new URLSearchParams(location.search);
      q.set("when", form.elements.when.value);
      q.set("type", form.elements.type.value);
      q.set("sort", form.elements.sort.value);
      history.replaceState(null, "", "?" + q.toString());
    }

    form.addEventListener("change", function () { syncUrl(); render(); });
    form.addEventListener("submit", function (ev) { ev.preventDefault(); });

    selectAll.addEventListener("change", function () {
      var on = selectAll.checked;
      selected = {};
      if (on) visible.forEach(function (r) { selected[r.id] = true; });
      renderSelection();
    });
    $(".main").addEventListener("change", function (ev) {
      var box = ev.target.closest("[data-select]");
      if (!box) return;
      var id = box.closest(".item").dataset.id;
      if (box.checked) selected[id] = true; else delete selected[id];
      renderSelection();
    });
    $("[data-clear]").addEventListener("click", function () { selected = {}; renderSelection(); });

    function setKept(r, value) {
      store.kept[r.id] = value;
      save();
      render();
    }
    $(".main").addEventListener("click", function (ev) {
      var button = ev.target.closest("[data-keep]");
      if (!button) return;
      var r = byId[button.closest(".item").dataset.id];
      var value = !isKept(r.id, r.protected);
      var index = visible.indexOf(r);
      setKept(r, value);
      // The row may have left the list: keep keyboard focus where the user was.
      if (r.li.offsetParent) button.focus();
      else if (visible.length) visible[Math.min(Math.max(index, 0), visible.length - 1)].keep.focus();
      else $("summary", keptBox).focus();
      showToast(value ? "Keeping " + r.name : r.name + " can be suggested again",
        function () { setKept(r, !value); });
    });

    /* pending removals */

    function renderPending() {
      var box = $("[data-pending]"), batches = waitingBatches();
      box.hidden = !batches.length;
      if (!batches.length) return;
      var items = batches.reduce(function (a, b) { return a.concat(b.items); }, []);
      var bytes = items.reduce(function (a, it) { return a + it.bytes; }, 0);
      $("[data-pending-bytes]").textContent = fmtSize(bytes);
      $("[data-pending-count]").textContent = plural(items.length, "item");
      var left = Math.max(1, Math.round((batches[0].at + GRACE_MS - Date.now()) / 60000));
      $("[data-pending-time]").textContent = left >= 60 ?
        Math.floor(left / 60) + " h" + (left % 60 ? " " + (left % 60) + " min" : "") : left + " min";
      var ul = $("[data-pending-list]");
      ul.textContent = "";
      items.forEach(function (it) {
        var li = el("li");
        li.appendChild(el("span", "", it.name));
        li.appendChild(el("span", "", fmtSize(it.bytes)));
        ul.appendChild(li);
      });
    }
    setInterval(renderPending, 30000);

    function restore(batches) {
      var count = batches.reduce(function (a, b) { return a + b.items.length; }, 0);
      store.pending = store.pending.filter(function (b) {
        return !batches.some(function (x) { return x.at === b.at; });
      });
      save();
      render();
      showToast("Restored " + plural(count, "item") + ". Nothing was deleted.");
    }
    $("[data-pending-undo]").addEventListener("click", function () {
      restore(waitingBatches());
      selectAll.focus();
    });

    /* review sheet */

    var confirmBtn = $("[data-confirm]", sheet);

    function step(name) {
      $$("[data-step]", sheet).forEach(function (s) { s.hidden = s.getAttribute("data-step") !== name; });
      sheet.setAttribute("aria-labelledby", name === "done" ? "done-title" : "sheet-title");
    }

    function renderSheet() {
      var sel = selection(), bytes = sumBytes(sel);
      if (!sel.length) { sheet.close(); return; }
      $("[data-sheet-title]").textContent = sel.length === 1 ?
        "Remove “" + sel[0].name + "”?" : "Remove " + sel.length + " items?";
      $("[data-sheet-bytes]").textContent = fmtSize(bytes);
      $("[data-sheet-after]").textContent = "Your disk goes from " + Math.round(used / total * 100) +
        "% to " + Math.round((used - bytes) / total * 100) + "% full.";

      var ul = $("[data-sheet-list]");
      ul.textContent = "";
      sel.slice().sort(SORTS.size).forEach(function (r) {
        var li = el("li");
        li.appendChild(el("span", "name", r.name));
        li.appendChild(el("span", "size", fmtSize(r.bytes)));
        var x = el("button", "icon-btn");
        x.type = "button";
        x.setAttribute("aria-label", "Don’t remove " + r.name);
        x.appendChild(icon("close"));
        x.addEventListener("click", function () {
          delete selected[r.id];
          renderSelection();
          renderSheet();
          if (sheet.open) confirmBtn.focus();
        });
        li.appendChild(x);
        ul.appendChild(li);
      });

      var managers = [];
      ["Radarr", "Sonarr"].forEach(function (m) {
        if (sel.some(function (r) { return r.manager === m; })) managers.push(m);
      });
      $("[data-sheet-managers]").textContent = managers.join(" and ");
      $("[data-sheet-error-manager]").textContent = managers[0];

      var seeding = sel.filter(function (r) { return r.seeding; }).length;
      var seedNote = $("[data-sheet-seeding]");
      seedNote.hidden = !seeding;
      seedNote.lastElementChild.textContent = (seeding === 1 ? "1 item is" : seeding + " items are") +
        " still seeding in Transmission. " + (seeding === 1 ? "Its torrent" : "Their torrents") +
        " will be removed too, so the space is really freed.";

      var recent = sel.filter(function (r) { return !r.never && !r.stale6; });
      var recentNote = $("[data-sheet-recent]");
      recentNote.hidden = !recent.length;
      recentNote.lastElementChild.textContent = "Watched in the last 6 months: " +
        recent.map(function (r) { return r.name; }).join(", ") + ".";

      if (!busy) confirmBtn.textContent = "Remove " + fmtSize(bytes);
    }

    $("[data-review]").addEventListener("click", function () {
      step("confirm");
      $("[data-sheet-error]").hidden = true;
      busy = false;
      confirmBtn.disabled = false;
      renderSheet();
      sheet.showModal();
      $(".sheet-scroll", sheet).scrollTop = 0;
      // Start on the safe choice, never on the destructive one.
      $(".sheet-actions [data-sheet-close]", sheet).focus();
    });

    sheet.addEventListener("click", function (ev) {
      if (ev.target === sheet || ev.target.closest("[data-sheet-close]")) sheet.close();
    });
    sheet.addEventListener("close", function () {
      clearTimeout(closeTimer);
      busy = false;
      if (lastBatch) {
        var batch = lastBatch;
        lastBatch = null;
        showToast(fmtSize(batch.items.reduce(function (a, it) { return a + it.bytes; }, 0)) +
          " scheduled for removal", function () { restore([batch]); });
      }
      if (!dock.hidden) $("[data-review]").focus();
      else if (waitingBatches().length) $("[data-pending-undo]").focus();
    });

    confirmBtn.addEventListener("click", function () {
      var sel = selection();
      busy = true;
      confirmBtn.disabled = true;
      $("[data-sheet-error]").hidden = true;
      confirmBtn.textContent = "";
      confirmBtn.appendChild(el("span", "spinner"));
      confirmBtn.appendChild(document.createTextNode("Scheduling…"));
      closeTimer = setTimeout(function () {
        busy = false;
        confirmBtn.disabled = false;
        if (failNext) {
          failNext = false;
          $("[data-sheet-error]").hidden = false;
          confirmBtn.textContent = "Try again";
          confirmBtn.focus();
          return;
        }
        var batch = {
          at: Date.now(),
          items: sel.map(function (r) { return { id: r.id, name: r.name, bytes: r.bytes }; })
        };
        store.pending.push(batch);
        lastBatch = batch;
        selected = {};
        save();
        render();
        $("[data-done-bytes]").textContent = fmtSize(sumBytes(sel));
        $("[data-done-when]").textContent = "tomorrow at " +
          new Date(batch.at + GRACE_MS).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
        step("done");
        $("#done-title").focus();
      }, 900);
    });

    $("[data-done-undo]", sheet).addEventListener("click", function () {
      var batch = lastBatch;
      lastBatch = null;
      batch.items.forEach(function (it) { selected[it.id] = true; });
      restore([batch]);
      sheet.close();
    });

    render();
  }

  /* ---------- files: history chart ---------- */

  function initChart() {
    var box = $("[data-chart]");
    if (!box) return;
    var points = [];

    function svgEl(name, attrs, parent) {
      var e = document.createElementNS("http://www.w3.org/2000/svg", name);
      for (var k in attrs) e.setAttribute(k, attrs[k]);
      if (parent) parent.appendChild(e);
      return e;
    }
    function when(ts, long) {
      var d = new Date(ts * 1000);
      var date = d.toLocaleDateString([], { month: "short", day: "numeric" });
      var time = d.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
      return long ? date + ", " + time : null;
    }

    function draw() {
      box.textContent = "";
      var W = box.clientWidth || 600, H = box.clientHeight || 200;
      var svg = svgEl("svg", { viewBox: "0 0 " + W + " " + H, role: "img" }, box);
      if (!points.length) {
        svgEl("text", { x: W / 2, y: H / 2, "text-anchor": "middle" }, svg).textContent = "No readings yet";
        return;
      }
      var first = points[0], last = points[points.length - 1];
      svg.setAttribute("aria-label", "Used space went from " + fmtSize(first[1]) + " to " +
        fmtSize(last[1]) + " of " + fmtSize(last[2]));

      var TB = Math.pow(1024, 4);
      var max = Math.max.apply(null, points.map(function (p) { return Math.max(p[1], p[2]); }));
      var step = max > 2 * TB ? TB : TB / 2;
      var top = Math.ceil(max / step) * step;
      var m = { l: 0, r: 52, t: 8, b: 22 };
      var pw = W - m.l - m.r, ph = H - m.t - m.b;
      var t0 = first[0], span = (last[0] - t0) || 1;
      function x(t) { return m.l + (t - t0) / span * pw; }
      function y(v) { return m.t + ph - v / top * ph; }

      for (var v = 0; v <= top; v += step) {
        svgEl("line", { x1: m.l, x2: m.l + pw, y1: y(v), y2: y(v), "class": "gridline" }, svg);
        svgEl("text", { x: W, y: y(v) + 4, "text-anchor": "end" }, svg).textContent = v ? fmtSize(v) : "0";
      }
      var dated = span > 86400 * 1.5;
      [0, 0.5, 1].forEach(function (f) {
        var d = new Date((t0 + span * f) * 1000);
        svgEl("text", { x: m.l + pw * f, y: H - 4, "text-anchor": f === 0 ? "start" : f === 1 ? "end" : "middle" }, svg)
          .textContent = dated ? d.toLocaleDateString([], { month: "short", day: "numeric" }) :
            d.toLocaleTimeString([], { hour: "numeric" });
      });

      var line = "", ref = "";
      points.forEach(function (p, i) {
        line += (i ? "L" : "M") + x(p[0]).toFixed(1) + "," + y(p[1]).toFixed(1);
        ref += (i ? "L" : "M") + x(p[0]).toFixed(1) + "," + y(p[2]).toFixed(1);
      });
      svgEl("path", { d: line + "L" + x(last[0]) + "," + y(0) + "L" + x(t0) + "," + y(0) + "Z", "class": "area" }, svg);
      svgEl("path", { d: ref, "class": "ref" }, svg);
      svgEl("path", { d: line, "class": "line" }, svg);

      var cross = svgEl("line", { y1: m.t, y2: m.t + ph, "class": "cross", visibility: "hidden" }, svg);
      var dot = svgEl("circle", { r: 4.5, "class": "dot", visibility: "hidden" }, svg);
      var hit = svgEl("rect", { x: m.l, y: m.t, width: pw, height: ph, fill: "transparent" }, svg);
      var tip = el("div", "tip");
      tip.hidden = true;
      box.appendChild(tip);

      function move(ev) {
        var rect = svg.getBoundingClientRect();
        var t = t0 + (ev.clientX - rect.left - m.l) / pw * span;
        var best = points.reduce(function (a, p) { return Math.abs(p[0] - t) < Math.abs(a[0] - t) ? p : a; });
        cross.setAttribute("x1", x(best[0]));
        cross.setAttribute("x2", x(best[0]));
        dot.setAttribute("cx", x(best[0]));
        dot.setAttribute("cy", y(best[1]));
        cross.setAttribute("visibility", "visible");
        dot.setAttribute("visibility", "visible");
        tip.textContent = "";
        tip.appendChild(el("b", "", fmtSize(best[1]) + " used"));
        tip.appendChild(el("span", "", when(best[0], true)));
        tip.hidden = false;
        tip.style.left = Math.max(0, Math.min(W - tip.offsetWidth, x(best[0]) - tip.offsetWidth / 2)) + "px";
        tip.style.top = Math.max(0, y(best[1]) - tip.offsetHeight - 12) + "px";
      }
      hit.addEventListener("pointermove", move);
      hit.addEventListener("pointerdown", move);
      hit.addEventListener("pointerleave", function () {
        tip.hidden = true;
        cross.setAttribute("visibility", "hidden");
        dot.setAttribute("visibility", "hidden");
      });
    }

    function loadRange() {
      var range = $('[data-range] input:checked').value;
      fetch(box.getAttribute("data-src") + "?range=" + encodeURIComponent(range), { credentials: "same-origin" })
        .then(function (r) {
          if (!r.ok) throw new Error("HTTP " + r.status);
          return r.json();
        })
        .then(function (d) { points = d.points; draw(); })
        .catch(function () { box.textContent = "Couldn’t load usage history."; });
    }
    $("[data-range]").addEventListener("change", loadRange);
    var timer;
    window.addEventListener("resize", function () {
      clearTimeout(timer);
      timer = setTimeout(draw, 150);
    });
    loadRange();
  }

  /* ---------- files: folders ---------- */

  function initFolders() {
    var box = $("[data-folders]");
    if (!box) return;
    var list = $("[data-dirs]"), crumbs = $("[data-crumbs]");

    // The folder being viewed lives in the hash, so Back steps up a level.
    function current() {
      var m = /^#dir=(.*)$/.exec(location.hash);
      if (!m) return "";
      try { return decodeURIComponent(m[1]); } catch (e) { return ""; }
    }
    function open(path) {
      history.pushState(null, "", path ? "#dir=" + encodeURIComponent(path) : location.pathname + location.search);
      loadDirs(true);
    }

    function row(item, max) {
      var li = el("li");
      var node = el(item.path !== undefined ? "button" : "div", "dir" + (item.extra ? " extra" : ""));
      if (item.path !== undefined) {
        node.type = "button";
        node.addEventListener("click", function () { open(item.path); });
      }
      var name = el("span", "dir-name", item.name);
      name.title = item.name;
      node.appendChild(name);
      node.appendChild(el("span", "dir-size", fmtSize(item.bytes)));
      if (item.path !== undefined) {
        var chevron = icon("chevron");
        chevron.classList.add("row-chevron");
        node.appendChild(chevron);
      } else {
        node.appendChild(el("span"));
      }
      var bar = el("span", "dir-bar"), fill = el("i");
      fill.style.width = (item.bytes / max * 100).toFixed(1) + "%";
      bar.appendChild(fill);
      node.appendChild(bar);
      if (item.freeable !== null && item.freeable !== undefined && item.freeable < item.bytes * 0.98) {
        node.appendChild(el("span", "dir-frees", item.freeable < item.bytes * 0.02 ?
          "Hard-linked elsewhere: frees nothing" : "Frees " + fmtSize(item.freeable)));
      }
      li.appendChild(node);
      return li;
    }

    function renderCrumbs(path) {
      crumbs.textContent = "";
      crumbs.hidden = !path;
      if (!path) return;
      var parts = path.split("/");
      [""].concat(parts).forEach(function (part, i) {
        if (i) crumbs.appendChild(el("span", "sep", "/"));
        if (i === parts.length) {
          var here = el("span", "here", part);
          here.setAttribute("aria-current", "location");
          here.tabIndex = -1;
          crumbs.appendChild(here);
        } else {
          var b = el("button", "", i ? part : "Home");
          b.type = "button";
          b.addEventListener("click", function () { open(parts.slice(0, i).join("/")); });
          crumbs.appendChild(b);
        }
      });
    }

    function loadDirs(moveFocus) {
      fetch(box.getAttribute("data-src") + "?path=" + encodeURIComponent(current()), { credentials: "same-origin" })
        .then(function (r) {
          if (!r.ok) throw new Error("HTTP " + r.status);
          return r.json();
        })
        .then(function (d) {
          var listing = d.scan && d.scan.listing;
          list.textContent = "";
          if (!listing) {
            list.appendChild(el("li", "dirs-empty", "No scan yet."));
            return;
          }
          renderCrumbs(listing.path);
          var items = listing.directories.map(function (x) {
            return { name: x.name, bytes: x.bytes, freeable: x.freeable, path: x.expandable ? x.path : undefined };
          });
          if (listing.loose > 0) items.push({ name: "Files directly in this folder", bytes: listing.loose, extra: true });
          if (listing.rest.count > 0) {
            items.push({ name: plural(listing.rest.count, "smaller folder"), bytes: listing.rest.bytes, extra: true });
          }
          if (!items.length) list.appendChild(el("li", "dirs-empty", "This folder is empty."));
          var max = Math.max.apply(null, items.map(function (x) { return x.bytes; }).concat(1));
          items.forEach(function (x) { list.appendChild(row(x, max)); });
          if (moveFocus) {
            var target = $(".here", crumbs) || $("button.dir", list);
            if (target) target.focus({ preventScroll: true });
          }
        })
        .catch(function () {
          list.textContent = "";
          list.appendChild(el("li", "dirs-empty", "Couldn’t load folders."));
        });
    }
    window.addEventListener("popstate", function () { loadDirs(false); });
    loadDirs(false);
  }

  function initRescan() {
    var button = $("[data-rescan]");
    if (!button) return;
    button.addEventListener("click", function () {
      var label = $("[data-scan-text]");
      button.disabled = true;
      button.textContent = "";
      button.appendChild(el("span", "spinner"));
      button.appendChild(document.createTextNode("Scanning…"));
      label.textContent = "Scanning at low priority…";
      setTimeout(function () {
        button.disabled = false;
        button.textContent = "Rescan";
        label.textContent = "Scanned just now";
      }, 1600);
    });
  }

  updateBadge();
  if (page === "overview") initOverview();
  if (page === "reclaim") initReclaim();
  if (page === "storage") {
    initChart();
    initFolders();
    initRescan();
  }
})();
