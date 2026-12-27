/* Headroom design preview: progressive enhancement only, no dependencies.
   Nothing here talks to Sonarr, Radarr or Tautulli; "removals" only hide rows in this browser. */
(function () {
  "use strict";

  var STORE_KEY = "headroom.preview.v2";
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
      if (s && s.kept && s.removed) return s;
    } catch (e) { /* private mode or bad data: start fresh */ }
    return { kept: {}, removed: {} };
  }
  function save() {
    try { localStorage.setItem(STORE_KEY, JSON.stringify(store)); } catch (e) { /* not persisted */ }
  }
  function isKept(id, dflt) { return id in store.kept ? store.kept[id] : dflt; }
  function removedBytes(kind) {
    return Object.keys(store.removed).reduce(function (a, id) {
      var it = store.removed[id];
      return a + (!kind || it.kind === kind ? it.bytes : 0);
    }, 0);
  }

  /* ---------- toast ---------- */

  var toast = $("[data-toast]"), toastTimer;
  function showToast(text) {
    $("[data-toast-text]", toast).textContent = text;
    toast.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(function () { toast.hidden = true; }, 4000);
  }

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

  function readJson(id) {
    var node = document.getElementById(id);
    return node ? JSON.parse(node.textContent) : [];
  }
  function setText(sel, text) { $$(sel).forEach(function (e) { e.textContent = text; }); }

  function initCapacity() {
    var box = $("[data-capacity]");
    if (!box || !removedBytes()) return;
    var d = box.dataset, total = +d.total, used = +d.used - removedBytes();
    var percent = used / total * 100;
    setText("[data-used-text]", fmtSize(used));
    setText("[data-free-text]", fmtSize(total - used) + " free");
    ["movies", "tv"].forEach(function (kind) {
      var seg = $('[data-cat-seg="' + kind + '"]', box);
      var bytes = +seg.dataset.bytes - removedBytes(kind);
      seg.style.flexBasis = (bytes / total * 100).toFixed(2) + "%";
      seg.title = seg.title.replace(/:.*/, ": " + fmtSize(bytes));
      setText('[data-cat-bytes="' + kind + '"]', fmtSize(bytes));
      var count = $('[data-cat-count="' + kind + '"]');
      count.textContent -= Object.keys(store.removed).filter(function (id) { return store.removed[id].kind === kind; }).length;
    });
    var level = ["critical", "high", "warning"].filter(function (l) { return percent >= +d[l]; })[0];
    var chip = $(".chip", box);
    if (chip && !level) chip.remove();
    else if (chip) {
      chip.className = "chip chip-" + level;
      chip.lastChild.textContent = { warning: "Getting full", high: "Almost full", critical: "Critically full" }[level];
    }
  }

  function initOverview() {
    initCapacity();
    var hero = $("[data-hero]");
    if (!hero) return;
    var left = readJson("items-data").filter(function (it) { return !store.removed[it.id]; });
    var open = left.filter(function (it) { return !it.auto_keep && !isKept(it.id, it.protected); });
    var stale = open.filter(function (it) { return it.stale_12; });
    var never = open.filter(function (it) { return it.never && it.stale_6; });
    var large = readJson("oversized-data").filter(function (it) { return !store.removed[it.id]; });
    function sum(list, key) { return list.reduce(function (a, it) { return a + it[key]; }, 0); }

    var used = +hero.getAttribute("data-used") - removedBytes(), total = +hero.getAttribute("data-total");
    var bytes = sum(stale, "bytes");
    $("[data-hero-bytes]", hero).textContent = fmtSize(bytes);
    $("[data-hero-count]", hero).textContent = stale.length;
    $("[data-hero-from]", hero).textContent = Math.round(used / total * 100);
    $("[data-hero-after]", hero).textContent = Math.round((used - bytes) / total * 100);
    setText("[data-never-count]", never.length);
    setText("[data-never-bytes]", fmtSize(sum(never, "bytes")));
    setText("[data-oversized-count]", large.length);
    setText("[data-oversized-bytes]", fmtSize(sum(large, "savings_bytes")));
  }

  function initOversized() {
    var rows = $$(".big-item");
    var gone = rows.filter(function (li) { return store.removed[li.dataset.id]; });
    if (!gone.length) return;
    gone.forEach(function (li) { li.remove(); });
    var left = $$(".big-item");
    setText("[data-small-count]", $$(".smaller .big-item").length);
    setText("[data-oversized-count]", left.length);
    setText("[data-oversized-bytes]", fmtSize(left.reduce(function (a, li) { return a + +li.dataset.savings; }, 0)));
  }

  /* ---------- reclaim ---------- */

  function initReclaim() {
    var list = $("[data-items]");
    if (!list) return;

    var keptBox = $("[data-kept]"), keptList = $("[data-kept-list]"), autoList = $("[data-auto-list]");
    var form = $("[data-filters]"), dock = $("[data-dock]"), sheet = $("[data-sheet]");
    var selectAll = $("[data-select-all]");
    var failNext = params.get("fail") === "1";
    var used = +list.getAttribute("data-used") - removedBytes(), total = +list.getAttribute("data-total");
    var selected = {}, visible = [], busy = false, shownAt = 0;

    $$(".item", list).forEach(function (li) {
      if (store.removed[li.dataset.id]) li.remove();
    });
    var rows = $$(".item", list).map(function (li) {
      var d = li.dataset;
      return {
        li: li, id: d.id, kind: d.kind, bytes: +d.bytes, title: d.title, name: d.name,
        never: d.never === "1", stale6: d.stale6 === "1", stale12: d.stale12 === "1",
        last: +d.last, added: +d.added, protected: d.protected === "1",
        seeding: d.seeding === "1", manager: d.manager, auto: d.auto,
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
      var mine = 0, auto = 0;
      visible = [];
      rows.slice().sort(SORTS[form.elements.sort.value]).forEach(function (r) {
        var keptRow = !r.auto && isKept(r.id, r.protected);
        var typeOk = type === "all" || r.kind === type;
        var show = typeOk && (!!r.auto || keptRow || matches(r, when));
        if (r.keep) {
          r.keep.setAttribute("aria-pressed", String(keptRow));
          r.keep.title = keptRow ? "Kept: never suggested" : "Keep";
        }
        (r.auto ? autoList : keptRow ? keptList : list).appendChild(r.li);
        r.li.hidden = !show;
        if (show && keptRow) mine++;
        if (show && r.auto) auto++;
        if (show && !keptRow && !r.auto) visible.push(r);
        if (!show || keptRow || r.auto) delete selected[r.id];
      });

      keptBox.hidden = !(mine + auto);
      $("[data-kept-count]").textContent = mine + auto;
      $('[data-kept-group="you"]').hidden = !mine;
      $('[data-kept-group="auto"]').hidden = !auto;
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

    $(".main").addEventListener("click", function (ev) {
      var button = ev.target.closest("button[data-keep]");
      if (!button) return;
      var r = byId[button.closest(".item").dataset.id];
      var value = !isKept(r.id, r.protected);
      var index = visible.indexOf(r);
      store.kept[r.id] = value;
      save();
      render();
      var why = $(".why", r.li);
      $("strong", why).textContent = value ? "Why it’s kept" : r.stale12 ? "Why it’s suggested" : "Why it isn’t suggested";
      // The row may have left the list: keep keyboard focus where the user was.
      if (r.li.offsetParent) button.focus();
      else if (visible.length) visible[Math.min(Math.max(index, 0), visible.length - 1)].keep.focus();
      else $("summary", keptBox).focus();
      showToast(value ? "Keeping " + r.name : r.name + " can be suggested again");
    });

    /* review, confirm, delete */

    var confirmBtn = $("[data-confirm]", sheet), backBtn = $("[data-back]", sheet);

    function step(name) {
      $$("[data-step]", sheet).forEach(function (s) {
        var on = s.getAttribute("data-step") === name;
        s.hidden = !on;
        if (on) sheet.setAttribute("aria-labelledby", s.getAttribute("data-label"));
      });
      shownAt = Date.now();
    }

    function managersOf(items) {
      return ["Radarr", "Sonarr"].filter(function (m) {
        return items.some(function (r) { return r.manager === m; });
      });
    }
    function itemsLabel(items) {
      return items.length === 1 ? "“" + items[0].name + "”" : items.length + " items";
    }

    function renderSheet() {
      var sel = selection(), bytes = sumBytes(sel);
      if (!sel.length) { sheet.close(); return; }
      $("[data-sheet-title]").textContent = "Review " + plural(sel.length, "item");
      $("[data-sheet-bytes]").textContent = fmtSize(bytes);
      $("[data-sheet-after]").textContent = "Your disk goes from " + Math.round(used / total * 100) +
        "% to " + Math.round((used - bytes) / total * 100) + "% full.";

      var ul = $("[data-sheet-list]");
      ul.textContent = "";
      sel.slice().sort(SORTS.size).forEach(function (r) {
        var li = el("li");
        var name = el("span", "name", r.name);
        if (r.seeding) name.appendChild(el("span", "tag", "Seeding, torrent removed too"));
        li.appendChild(name);
        li.appendChild(el("span", "size", fmtSize(r.bytes)));
        var x = el("button", "icon-btn");
        x.type = "button";
        x.setAttribute("aria-label", "Don’t remove " + r.name);
        x.appendChild(icon("close"));
        x.addEventListener("click", function () {
          delete selected[r.id];
          renderSelection();
          renderSheet();
          if (sheet.open) $("[data-continue]", sheet).focus();
        });
        li.appendChild(x);
        ul.appendChild(li);
      });

      var seeding = sel.filter(function (r) { return r.seeding; }).length;
      $("[data-sheet-seeding] span").textContent = seeding ?
        "Files are deleted, and " + (seeding === 1 ? "the torrent still seeding in Transmission is" :
          "the " + seeding + " torrents still seeding in Transmission are") + " removed, so the space is really freed." :
        "Files are deleted, along with any torrent still seeding them, so the space is really freed.";
      $("[data-sheet-monitor]").textContent = "Also unmonitored in " + managersOf(sel).join(" and ") +
        ", so nothing is downloaded again." + (sel.some(function (r) { return r.kind === "tv"; }) ?
          " Only the seasons listed; later ones still download." : "");

      var recent = sel.filter(function (r) { return !r.never && !r.stale6; });
      var recentNote = $("[data-sheet-recent]");
      recentNote.hidden = !recent.length;
      recentNote.lastElementChild.textContent = "Watched in the last 6 months: " +
        recent.map(function (r) { return r.name; }).join(", ") + ".";
    }

    function renderConfirm() {
      var sel = selection().sort(SORTS.size), one = sel.length === 1;
      var seeding = sel.filter(function (r) { return r.seeding; }).length;
      $("[data-confirm-title]").textContent = "Permanently delete " + itemsLabel(sel) + "?";
      var text = $("[data-confirm-text]");
      text.textContent = "";
      text.appendChild(document.createTextNode((one ? "It" : "They") + " will be deleted from disk" +
        (!seeding ? "" : one ? " and its torrent removed" :
          ", along with " + plural(seeding, "seeding torrent")) + ". This frees "));
      text.appendChild(el("strong", "", fmtSize(sumBytes(sel))));
      text.appendChild(document.createTextNode(" and can’t be undone."));
      var names = $("[data-confirm-names]");
      names.textContent = "";
      names.hidden = one;
      sel.slice(0, 4).forEach(function (r) { names.appendChild(el("li", "", r.name)); });
      if (sel.length > 4) names.appendChild(el("li", "more", "and " + (sel.length - 4) + " more"));
      $("[data-sheet-error]").hidden = true;
      $("[data-sheet-error-manager]").textContent = managersOf(sel)[0];
      confirmBtn.textContent = one ? "Delete" : "Delete " + sel.length + " items";
    }

    function setBusy(on) {
      busy = on;
      confirmBtn.disabled = on;
      backBtn.disabled = on;
    }

    $("[data-review]").addEventListener("click", function () {
      step("review");
      setBusy(false);
      renderSheet();
      sheet.showModal();
      $("[data-step=review] .sheet-scroll", sheet).scrollTop = 0;
      // Start on the safe choice at every step.
      $("[data-step=review] .sheet-actions [data-sheet-close]", sheet).focus();
    });
    $("[data-continue]", sheet).addEventListener("click", function () {
      renderConfirm();
      step("confirm");
      backBtn.focus();
    });
    backBtn.addEventListener("click", function () {
      step("review");
      $("[data-continue]", sheet).focus();
    });

    sheet.addEventListener("click", function (ev) {
      // Steps differ in height, so a second click can land on the backdrop. The
      // confirmation never closes that way.
      var outside = ev.target === sheet && $("[data-step=confirm]", sheet).hidden && Date.now() - shownAt > 500;
      if (!busy && (outside || ev.target.closest("[data-sheet-close]"))) sheet.close();
    });
    // Once deleting has started it can't be called off, so Esc must not suggest it can.
    sheet.addEventListener("cancel", function (ev) { if (busy) ev.preventDefault(); });
    sheet.addEventListener("keydown", function (ev) { if (busy && ev.key === "Escape") ev.preventDefault(); });
    sheet.addEventListener("close", function () {
      if (!dock.hidden) $("[data-review]").focus();
      else if (visible.length) selectAll.focus();
    });

    confirmBtn.addEventListener("click", function () {
      // A double-click on Continue must not fall through onto Delete.
      if (Date.now() - shownAt < 500) { backBtn.focus(); return; }
      var sel = selection();
      setBusy(true);
      $("[data-sheet-error]").hidden = true;
      confirmBtn.textContent = "";
      confirmBtn.appendChild(el("span", "spinner"));
      confirmBtn.appendChild(document.createTextNode("Deleting…"));
      setTimeout(function () {
        setBusy(false);
        if (failNext) {
          failNext = false;
          $("[data-sheet-error]").hidden = false;
          confirmBtn.textContent = "Try again";
          confirmBtn.focus();
          return;
        }
        sel.forEach(function (r) {
          store.removed[r.id] = { bytes: r.bytes, kind: r.kind };
          r.li.remove();
        });
        rows = rows.filter(function (r) { return !store.removed[r.id]; });
        var freed = sumBytes(sel);
        used -= freed;
        selected = {};
        save();
        render();
        $("[data-done-bytes]").textContent = fmtSize(freed);
        $("[data-done-text]").textContent = plural(sel.length, "item") + " deleted. Your disk is now " +
          Math.round(used / total * 100) + "% full.";
        step("done");
        $("#done-title").focus();
      }, 900);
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

  if (page === "overview") initOverview();
  if (page === "oversized") initOversized();
  if (page === "reclaim") initReclaim();
  if (page === "storage") {
    initChart();
    initFolders();
    initRescan();
  }
})();
