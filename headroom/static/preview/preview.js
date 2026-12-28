/* Headroom design preview: progressive enhancement only, no dependencies.
   Nothing here talks to Sonarr, Radarr or Tautulli; "removals" only hide things in this browser. */
(function () {
  "use strict";

  var STORE_KEY = "headroom.preview.v3";
  var GiB = Math.pow(1024, 3);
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
  function svgEl(name, attrs, parent) {
    var e = document.createElementNS("http://www.w3.org/2000/svg", name);
    for (var k in attrs) e.setAttribute(k, attrs[k]);
    if (parent) parent.appendChild(e);
    return e;
  }
  function icon(name, cls) {
    var svg = svgEl("svg", { "class": "icon " + (cls || ""), "aria-hidden": "true" });
    svgEl("use", { href: "#i-" + name }, svg);
    return svg;
  }
  function plural(n, one, many) { return n + " " + (n === 1 ? one : many || one + "s"); }
  function sum(list, key) { return list.reduce(function (a, x) { return a + x[key]; }, 0); }
  function readJson(id, dflt) {
    var node = document.getElementById(id);
    return node ? JSON.parse(node.textContent) : dflt;
  }
  function setText(sel, text) { $$(sel).forEach(function (e) { e.textContent = text; }); }

  // Same rules as the `size` template filter.
  function trim(s) { return s.indexOf(".") < 0 ? s : s.replace(/0+$/, "").replace(/\.$/, ""); }
  function fmtSize(b) {
    if (b >= 1024 * GiB) return trim((b / (1024 * GiB)).toFixed(2)) + " TB";
    if (b >= 100 * GiB) return Math.round(b / GiB) + " GB";
    if (b >= GiB) return trim((b / GiB).toFixed(1)) + " GB";
    return Math.round(b / Math.pow(1024, 2)) + " MB";
  }
  // "Season 1", "Seasons 1–3", "Seasons 1, 3 and 4".
  function seasonLabel(numbers) {
    var n = numbers.slice().sort(function (a, b) { return a - b; });
    var runs = [];
    n.forEach(function (x) {
      var last = runs[runs.length - 1];
      if (last && x === last[1] + 1) last[1] = x; else runs.push([x, x]);
    });
    var parts = [];
    runs.forEach(function (r) {
      if (r[1] - r[0] >= 2) parts.push(r[0] + "–" + r[1]);
      else { parts.push(String(r[0])); if (r[1] !== r[0]) parts.push(String(r[1])); }
    });
    var text = parts.length > 1 ? parts.slice(0, -1).join(", ") + " and " + parts[parts.length - 1] : parts[0];
    return (n.length === 1 ? "Season " : "Seasons ") + text;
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
  function isKept(e) { return e.id in store.kept ? store.kept[e.id] : e.kept; }
  function removedBytes(kind) {
    return Object.keys(store.removed).reduce(function (a, id) {
      var it = store.removed[id];
      return a + (!kind || it.kind === kind ? it.bytes : 0);
    }, 0);
  }

  /* ---------- shell ---------- */

  var toast = $("[data-toast]"), toastTimer;
  function showToast(text) {
    toast.textContent = text;
    toast.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(function () { toast.hidden = true; }, 4000);
  }

  function initShell() {
    var title = $(".page-head h1"), bar = $("[data-topbar]");
    if (title && bar && "IntersectionObserver" in window) {
      bar.textContent = title.textContent;
      new IntersectionObserver(function (entries) {
        bar.classList.toggle("is-on", !entries[0].isIntersecting && entries[0].boundingClientRect.top < 48);
      }, { rootMargin: "-48px 0px 0px 0px" }).observe(title);
    }

    // Broken art falls back to the icon underneath.
    document.addEventListener("error", function (ev) {
      if (ev.target.tagName === "IMG" && ev.target.closest(".poster")) ev.target.remove();
    }, true);
    $$(".poster img").forEach(function (img) { if (img.complete && !img.naturalWidth) img.remove(); });

    function closeMenus(except) {
      $$("[data-menu][open]").forEach(function (m) { if (m !== except) m.open = false; });
    }
    document.addEventListener("toggle", function (ev) {
      var menu = ev.target;
      if (!menu.matches || !menu.matches("[data-menu]") || !menu.open) return;
      closeMenus(menu);
      menu.classList.remove("opens-up");
      var panel = $(".menu-panel", menu);
      if (panel.getBoundingClientRect().bottom > window.innerHeight - 90) menu.classList.add("opens-up");
    }, true);
    document.addEventListener("keydown", function (ev) {
      if (ev.key !== "Escape") return;
      var open = $("[data-menu][open]");
      if (open) { open.open = false; $("summary", open).focus(); }
    });

    document.addEventListener("click", function (ev) {
      if (!ev.target.closest("[data-menu]")) closeMenus();

      var link = ev.target.closest("a[data-ext]");
      if (link && /\.example$/.test(link.hostname)) {
        ev.preventDefault();
        showToast("Sample link: " + link.href);
        return;
      }
      var row = ev.target.closest(".item-main[aria-controls]");
      if (row) {
        var open = row.getAttribute("aria-expanded") === "true";
        row.setAttribute("aria-expanded", String(!open));
        document.getElementById(row.getAttribute("aria-controls")).hidden = open;
        return;
      }
      var preset = ev.target.closest("[data-preset]");
      if (preset) {
        var form = preset.closest("form");
        form.elements.target.value = preset.getAttribute("data-preset");
        form.requestSubmit();
        return;
      }
      if (ev.target.closest("[data-reset-preview]")) {
        try { localStorage.removeItem(STORE_KEY); } catch (e) { /* nothing stored */ }
        location.href = location.pathname;
      }
    });
  }

  /* ---------- reclaim ---------- */

  function initReclaim() {
    var list = $("[data-items]");
    if (!list) return;

    var entries = readJson("entries-data", []);
    var heldList = $("[data-held-list]"), keptList = $("[data-kept-list]");
    var filters = $("[data-filters]"), dock = $("[data-dock]"), sheet = $("[data-sheet]");
    var targetForm = $("[data-target-form]"), targetResult = $("[data-target-result]");
    var selectAll = $("[data-select-all]");
    var failNext = params.get("fail") === "1";
    var now = +list.getAttribute("data-now");
    var total = +list.getAttribute("data-total");
    var used = +list.getAttribute("data-used") - removedBytes();
    var selected = {}, modes = {}, chosen = {}, visible = [], busy = false, shownAt = 0;

    var rows = entries.map(function (e, rank) {
      var li = $('.item[data-id="' + e.id + '"]');
      $$("[data-season]", li).forEach(function (s) { if (store.removed[s.getAttribute("data-season")]) s.remove(); });
      return { e: e, id: e.id, li: li, rank: rank, check: $("[data-select]", li), keep: $("[data-keep]", li) };
    });
    var byId = {};
    rows.forEach(function (r) { byId[r.id] = r; });

    /* what an entry would delete */

    function held(x) { return !!(x.seeding && x.seeding.held); }
    function seasonsLeft(e) { return e.seasons.filter(function (s) { return !store.removed[s.id]; }); }
    function gone(e) { return e.kind === "movie" ? !!store.removed[e.id] : !seasonsLeft(e).length; }
    function mode(e) { return modes[e.id] || "past"; }
    function onDisk(e) { return e.kind === "movie" ? e.bytes : sum(seasonsLeft(e), "bytes"); }

    function unitsFor(e, how) {
      if (e.kind === "movie") {
        return store.removed[e.id] || held(e) ? [] : [{ id: e.id, bytes: e.bytes, kind: "movies",
          seeding: !!e.seeding, last: e.last_watched_ts }];
      }
      return seasonsLeft(e).filter(function (s) {
        if (!s.selectable) return false;
        if (how === "all") return true;
        if (how === "choose") return !!(chosen[e.id] || {})[s.id];
        return s["default"];
      }).map(function (s) {
        return { id: s.id, bytes: s.bytes, kind: "tv", number: s.number, role: s.role,
          seeding: !!s.seeding, last: s.last_watched_ts };
      });
    }
    function units(e) { return unitsFor(e, mode(e)); }
    function bytesOf(e) { return sum(units(e), "bytes"); }
    function status(e) {
      if (e.status === "suggested" && !unitsFor(e, "past").length) return "protected";
      return e.status;
    }
    function scopeLabel(e) {
      if (e.kind === "movie") return "";
      var u = units(e);
      if (mode(e) === "all" && u.length === seasonsLeft(e).length) return "Whole show";
      return seasonLabel(u.map(function (x) { return x.number; }));
    }

    function paintRow(r) {
      var e = r.e, u = units(e), bytes = sum(u, "bytes"), disk = onDisk(e);
      var note = $("[data-size-note]", r.li), size = $("[data-size]", r.li);
      var kept = isKept(e);
      r.li.classList.toggle("is-inert", !u.length || kept);
      size.textContent = fmtSize(u.length ? bytes : disk);
      note.textContent = !u.length ? (status(e) === "held" ? "seeding" : "on disk") :
        bytes < disk ? "of " + fmtSize(disk) : "";
      r.check.disabled = !u.length || kept;
      r.keep.setAttribute("aria-pressed", String(kept));
      r.keep.title = kept ? "Kept: never suggested" : "Keep";
      if (e.kind === "show") paintSeasons(r, u);
    }

    function paintSeasons(r, u) {
      var e = r.e, how = mode(e), inUse = {};
      u.forEach(function (x) { inUse[x.id] = true; });
      seasonsLeft(e).forEach(function (s) {
        var box = $('[data-season="' + s.id + '"] [data-season-check]', r.li);
        box.checked = !!inUse[s.id];
        box.disabled = !(how === "choose" && s.role === "past" && s.selectable);
      });
      var stays = seasonsLeft(e).filter(function (s) { return !s.selectable; });
      var staysText = stays.length ? " " + seasonLabel(stays.map(function (s) { return s.number; })) +
        (stays.length === 1 ? " stays until its" : " stay until their") + " seed time is up." : "";
      var numbers = u.map(function (x) { return x.number; });
      var keepsNewer = seasonsLeft(e).some(function (s) { return s.role !== "past"; });
      var text;
      if (how === "all") {
        text = u.length ? "Deletes " + (stays.length ? seasonLabel(numbers) : "everything on disk") +
          " and stops Sonarr downloading more." + staysText : "Nothing can be deleted yet." + staysText;
      } else if (how === "choose") {
        text = u.length ? "Deletes " + seasonLabel(numbers) + "." : "Tick the past seasons to delete.";
      } else {
        text = !u.length ? "No past season can be deleted right now." :
          "Deletes " + seasonLabel(numbers) + ". " +
          (keepsNewer ? "Current and upcoming seasons stay." : "New episodes would still download.");
      }
      var note = $("[data-action-note]", r.li);
      if (note.textContent !== text) note.textContent = text;
    }

    /* filtering and sorting */

    var SORTS = {
      best: function (a, b) { return a.rank - b.rank; },
      size: function (a, b) { return (bytesOf(b.e) || onDisk(b.e)) - (bytesOf(a.e) || onDisk(a.e)); },
      idle: function (a, b) { return (a.e.last_watched_ts || a.e.added_ts) - (b.e.last_watched_ts || b.e.added_ts); },
      title: function (a, b) { return a.e.title.localeCompare(b.e.title, undefined, { numeric: true }); }
    };

    function matches(e, view) {
      var s = status(e);
      if (view === "suggested") return s === "suggested";
      if (view === "never") return e.never && (s === "suggested" || s === "later");
      return true;
    }

    function render() {
      var view = filters.elements.view.value, type = filters.elements.type.value;
      var counts = { held: 0, kept: 0 };
      visible = [];
      rows.slice().sort(SORTS[filters.elements.sort.value]).forEach(function (r) {
        var e = r.e;
        if (gone(e)) { r.li.remove(); delete selected[r.id]; return; }
        var group = isKept(e) ? "kept" : status(e) === "held" ? "held" : "";
        var typeOk = type === "all" || e.kind === type;
        var show = typeOk && (group ? view !== "never" || e.never : matches(e, view));
        ({ kept: keptList, held: heldList, "": list })[group].appendChild(r.li);
        r.li.hidden = !show;
        paintRow(r);
        if (show && group) counts[group]++;
        var pickable = show && !isKept(e) && units(e).length;
        if (pickable && !group) visible.push(r);
        if (!pickable) delete selected[r.id];
      });

      ["held", "kept"].forEach(function (name) {
        var fold = $('[data-fold="' + name + '"]');
        fold.hidden = !counts[name];
        $("[data-fold-count]", fold).textContent = counts[name];
      });
      var shown = $$(".item:not([hidden])", list).length;
      list.hidden = !shown;
      $(".list-head").hidden = !visible.length;
      $("[data-filter-empty]").hidden = !!shown;

      var bytes = visible.reduce(function (a, r) { return a + bytesOf(r.e); }, 0);
      $("[data-result-summary]").textContent = !shown ? "Nothing matches these filters." :
        view === "suggested" ? fmtSize(bytes) + " across " + plural(visible.length, "suggestion") +
          ". Best candidates first: most space, least likely to be watched again." :
        view === "never" ? plural(shown, "item") + " nobody has played." :
        plural(shown, "item") + ", including ones Headroom wouldn’t suggest.";
      renderSelection();
    }

    function selection() {
      return rows.filter(function (r) { return selected[r.id]; }).sort(function (a, b) { return bytesOf(b.e) - bytesOf(a.e); });
    }
    function selectionBytes() { return selection().reduce(function (a, r) { return a + bytesOf(r.e); }, 0); }

    function renderSelection() {
      var sel = selection();
      rows.forEach(function (r) {
        r.check.checked = !!selected[r.id];
        r.li.classList.toggle("is-selected", !!selected[r.id]);
      });
      var picked = visible.filter(function (r) { return selected[r.id]; }).length;
      selectAll.checked = !!visible.length && picked === visible.length;
      selectAll.indeterminate = !!picked && picked < visible.length;
      selectAll.nextElementSibling.textContent = picked && picked === visible.length ?
        "Deselect all" : "Select all " + visible.length;
      dock.hidden = !sel.length;
      $("[data-dock-count]").textContent = sel.length + " selected";
      $("[data-dock-bytes]").textContent = fmtSize(selectionBytes());
    }

    function syncUrl() {
      var q = new URLSearchParams(location.search);
      ["view", "type", "sort"].forEach(function (n) { q.set(n, filters.elements[n].value); });
      q.delete("target");
      history.replaceState(null, "", "?" + q.toString());
    }

    /* space target */

    function pickForTarget(gb) {
      var ids = function (test) {
        return encodeURIComponent(rows.filter(function (r) { return test(r.e); }).map(function (r) { return r.id; }).join(","));
      };
      // The server ranks the untouched library, so tell it what has been kept or deleted here.
      var url = list.getAttribute("data-plan") + "?target_gb=" + encodeURIComponent(gb) +
        "&keep=" + ids(isKept) + "&exclude=" + ids(function (e) {
          return gone(e) || (e.kind === "show" && seasonsLeft(e).length < e.seasons.length);
        });
      targetResult.textContent = "Picking…";
      fetch(url, { credentials: "same-origin" })
        .then(function (res) {
          if (!res.ok) throw new Error("HTTP " + res.status);
          return res.json();
        })
        .then(function (plan) {
          filters.elements.view.value = "suggested";
          filters.elements.type.value = "all";
          filters.elements.sort.value = "best";
          selected = {};
          modes = {};
          render();
          plan.picked.forEach(function (id) { if (byId[id] && !byId[id].check.disabled) selected[id] = true; });
          renderSelection();
          var n = selection().length;
          targetResult.textContent = "";
          if (!n) targetResult.textContent = "Nothing is suggested right now.";
          else {
            targetResult.appendChild(el("strong", "", (plan.met ? "Selected " : "Only ") +
              (plan.met ? plural(n, "item") + ", " + fmtSize(selectionBytes()) + ". " :
                fmtSize(selectionBytes()) + " is suggested, so all of it is selected. ")));
            targetResult.appendChild(document.createTextNode("Nothing is deleted until you review and confirm."));
          }
        })
        .catch(function () { targetResult.textContent = "Couldn’t pick items. Try again."; });
    }
    targetForm.addEventListener("submit", function (ev) {
      ev.preventDefault();
      pickForTarget(targetForm.elements.target.value);
    });

    /* list events */

    ["view", "type"].forEach(function (name) {
      var value = params.get(name);
      var input = value && filters.querySelector('input[name="' + name + '"][value="' + CSS.escape(value) + '"]');
      if (input) input.checked = true;
    });
    if (params.get("sort")) filters.elements.sort.value = params.get("sort");
    if (!filters.elements.sort.value) filters.elements.sort.value = "best";

    filters.addEventListener("change", function () { syncUrl(); targetResult.textContent = ""; render(); });
    filters.addEventListener("submit", function (ev) { ev.preventDefault(); });

    selectAll.addEventListener("change", function () {
      var on = selectAll.checked;
      selected = {};
      if (on) visible.forEach(function (r) { selected[r.id] = true; });
      renderSelection();
    });
    $(".main").addEventListener("change", function (ev) {
      var li = ev.target.closest(".item");
      if (!li) return;
      var r = byId[li.getAttribute("data-id")];
      if (ev.target.matches("[data-select]")) {
        if (ev.target.checked) selected[r.id] = true; else delete selected[r.id];
      } else if (ev.target.closest("[data-action]")) {
        if (ev.target.value === "choose" && !chosen[r.id]) {
          chosen[r.id] = {};
          unitsFor(r.e, "past").forEach(function (u) { chosen[r.id][u.id] = true; });
        }
        modes[r.id] = ev.target.value;
        paintRow(r);
      } else if (ev.target.matches("[data-season-check]")) {
        var id = ev.target.closest("[data-season]").getAttribute("data-season");
        if (ev.target.checked) chosen[r.id][id] = true; else delete chosen[r.id][id];
        paintRow(r);
      }
      if (!units(r.e).length) delete selected[r.id];
      renderSelection();
    });
    $("[data-clear]").addEventListener("click", function () {
      selected = {};
      targetResult.textContent = "";
      renderSelection();
    });
    $(".main").addEventListener("click", function (ev) {
      var button = ev.target.closest("button[data-keep]");
      if (!button) return;
      var r = byId[button.closest(".item").getAttribute("data-id")];
      var value = !isKept(r.e);
      var index = visible.indexOf(r);
      store.kept[r.id] = value;
      save();
      render();
      // The row may have left the list: keep keyboard focus where the user was.
      if (r.li.offsetParent) button.focus();
      else if (visible.length) visible[Math.min(Math.max(index, 0), visible.length - 1)].keep.focus();
      else $('[data-fold="' + (value ? "kept" : "held") + '"] summary').focus();
      showToast(value ? "Keeping " + r.e.title : r.e.title + " can be suggested again");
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
    function allUnits(sel) { return sel.reduce(function (a, r) { return a.concat(units(r.e)); }, []); }
    function torrents(sel) { return allUnits(sel).filter(function (u) { return u.seeding; }).length; }
    function managersOf(sel) {
      return ["Radarr", "Sonarr"].filter(function (m) {
        return sel.some(function (r) { return r.e.manager === m; });
      });
    }
    function named(r) {
      var scope = scopeLabel(r.e);
      return scope ? r.e.title + " (" + scope + ")" : r.e.title;
    }

    function renderSheet() {
      var sel = selection(), bytes = selectionBytes();
      if (!sel.length) { sheet.close(); return; }
      $("[data-sheet-title]").textContent = "Review " + plural(sel.length, "item");
      $("[data-sheet-bytes]").textContent = fmtSize(bytes);
      $("[data-sheet-after]").textContent = "Your disk goes from " + Math.round(used / total * 100) +
        "% to " + Math.round((used - bytes) / total * 100) + "% full.";

      var ul = $("[data-sheet-list]");
      ul.textContent = "";
      sel.forEach(function (r) {
        var li = el("li");
        var name = el("span", "name", r.e.title);
        var tags = [];
        if (r.e.kind === "show") tags.push(scopeLabel(r.e));
        if (units(r.e).some(function (u) { return u.seeding; })) tags.push("torrent removed too");
        if (tags.length) {
          var line = tags.join(", ");
          name.appendChild(el("span", "tag", line.charAt(0).toUpperCase() + line.slice(1)));
        }
        if (r.e.kind === "show" && mode(r.e) === "all") {
          seasonsLeft(r.e).filter(held).forEach(function (s) {
            name.appendChild(el("span", "tag warn", "Season " + s.number + " stays: seeding for " +
              plural(s.seeding.days_left, "more day")));
          });
        }
        li.appendChild(name);
        li.appendChild(el("span", "size", fmtSize(bytesOf(r.e))));
        var x = el("button", "icon-btn");
        x.type = "button";
        x.setAttribute("aria-label", "Don’t remove " + r.e.title);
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

      var seeding = torrents(sel);
      $("[data-sheet-seeding]").textContent = seeding ?
        "Files are deleted, and " + (seeding === 1 ? "the torrent still seeding in Transmission is" :
          "the " + seeding + " torrents still seeding in Transmission are") + " removed, so the space is really freed." :
        "Files are deleted, along with any torrent still seeding them, so the space is really freed.";
      var whole = sel.filter(function (r) { return r.e.kind === "show" && mode(r.e) === "all"; });
      var partial = sel.some(function (r) { return r.e.kind === "show" && mode(r.e) !== "all"; });
      $("[data-sheet-monitor]").textContent = "Also unmonitored in " + managersOf(sel).join(" and ") +
        ", so nothing is downloaded again." +
        (partial ? " For shows, only the seasons listed; new episodes still download." : "") +
        (whole.length ? " " + whole.map(function (r) { return r.e.title; }).join(", ") + " stops downloading altogether." : "");

      var recent = sel.filter(function (r) {
        return units(r.e).some(function (u) { return u.last && now - u.last < 182 * 86400; });
      });
      var recentNote = $("[data-sheet-recent]");
      recentNote.hidden = !recent.length;
      recentNote.lastElementChild.textContent = "Watched in the last 6 months: " +
        recent.map(function (r) { return r.e.title; }).join(", ") + ".";
    }

    function renderConfirm() {
      var sel = selection(), one = sel.length === 1;
      var first = sel[0];
      var title = !one ? "Permanently delete " + sel.length + " items?" :
        first.e.kind === "movie" ? "Permanently delete “" + first.e.title + "”?" :
        "Permanently delete " + (scopeLabel(first.e) === "Whole show" ? "all of" : scopeLabel(first.e) + " of") +
          " “" + first.e.title + "”?";
      $("[data-confirm-title]").textContent = title;
      var seeding = torrents(sel), single = allUnits(sel).length === 1;
      var text = $("[data-confirm-text]");
      text.textContent = "";
      text.appendChild(document.createTextNode((single ? "It" : "They") + " will be deleted from disk" +
        (!seeding ? "" : single ? " and its torrent removed" : ", along with " + plural(seeding, "seeding torrent")) +
        ". This frees "));
      text.appendChild(el("strong", "", fmtSize(selectionBytes())));
      text.appendChild(document.createTextNode(" and can’t be undone."));
      var inUse = sel.filter(function (r) {
        return units(r.e).some(function (u) { return u.role === "current" || u.role === "future"; });
      });
      var warn = $("[data-confirm-warn]");
      warn.hidden = !inUse.length;
      warn.textContent = "Includes seasons of " + inUse.map(function (r) { return r.e.title; }).join(", ") +
        " that someone is still watching or hasn’t reached.";
      var names = $("[data-confirm-names]");
      names.textContent = "";
      names.hidden = one;
      sel.slice(0, 4).forEach(function (r) { names.appendChild(el("li", "", named(r))); });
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
      $("[data-step=review] [data-sheet-close]", sheet).focus();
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
      var sel = selection(), doomed = allUnits(sel);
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
        doomed.forEach(function (u) { store.removed[u.id] = { bytes: u.bytes, kind: u.kind }; });
        var freed = sum(doomed, "bytes");
        used -= freed;
        save();
        sel.forEach(function (r) {
          delete modes[r.id];
          delete chosen[r.id];
          var radio = $('[data-action] input[value="past"]', r.li);
          if (radio) radio.checked = true;
          doomed.forEach(function (u) {
            var season = $('[data-season="' + u.id + '"]', r.li);
            if (season) season.remove();
          });
        });
        selected = {};
        targetResult.textContent = "";
        render();
        $("[data-done-bytes]").textContent = fmtSize(freed);
        $("[data-done-text]").textContent = plural(sel.length, "item") + " deleted. Your disk is now " +
          Math.round(used / total * 100) + "% full.";
        step("done");
        $("#done-title").focus();
      }, 900);
    });

    render();
    var wanted = parseInt(params.get("target"), 10);
    if (wanted > 0) {
      targetForm.elements.target.value = wanted;
      pickForTarget(wanted);
    }
    if (params.get("show") === "held") {
      var fold = $('[data-fold="held"]');
      fold.open = true;
      fold.scrollIntoView({ block: "start" });
    }
  }

  /* ---------- overview ---------- */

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
    var entries = readJson("entries-data", []);
    if (entries.length && Object.keys(store.removed).length + Object.keys(store.kept).length) {
      var bytes = 0, count = 0;
      entries.forEach(function (e) {
        if (e.status !== "suggested" || isKept(e)) return;
        var left = e.kind === "movie" ? (store.removed[e.id] ? 0 : e.bytes) :
          sum(e.seasons.filter(function (s) { return s["default"] && !store.removed[s.id]; }), "bytes");
        if (left) { bytes += left; count++; }
      });
      setText("[data-suggested-bytes]", fmtSize(bytes));
      setText("[data-suggested-count]", count);
    }
    initSunburst();
    initChart();
  }

  function initOversized() {
    var rows = $$(".big-item");
    var goneRows = rows.filter(function (li) { return store.removed[li.dataset.id]; });
    if (!goneRows.length) return;
    goneRows.forEach(function (li) { li.remove(); });
    var left = $$(".big-item");
    setText("[data-oversized-count]", left.length);
    setText("[data-oversized-bytes]", fmtSize(left.reduce(function (a, li) { return a + +li.dataset.savings; }, 0)));
  }

  /* ---------- sunburst ---------- */

  var CAT_VAR = { movies: "--cat-movies", tv: "--cat-tv", other: "--cat-other", junk: "--cat-junk" };

  function initSunburst() {
    var box = $("[data-sunburst]"), tree = readJson("tree-data", null);
    if (!box || !tree) return;
    var svg = $("svg", box), center = $("[data-up]", box);
    var listEl = $("[data-space-list]"), crumbs = $("[data-space-crumbs]");
    var trail = [], arcs = {}, rowsById = {};

    // Drop what has been "deleted" and re-total the folders above it.
    function prune(node) {
      if (!node.children) return store.removed[node.id] ? null : node;
      node.children = node.children.map(prune).filter(Boolean);
      node.bytes = sum(node.children, "bytes");
      return node.bytes ? node : null;
    }
    var freed = removedBytes();
    tree.children = tree.children.map(prune).filter(Boolean);
    tree.bytes = sum(tree.children, "bytes");
    tree.free = tree.total - tree.bytes;
    if (!freed) tree.free = Math.max(tree.free, 0);
    tree.name = "All storage";

    function idOf(n) { return n.id || n.key; }
    function ordered(n) {
      var kids = (n.children || []).slice();
      if (/^show-/.test(n.id || "")) return kids;
      return kids.sort(function (a, b) { return b.bytes - a.bytes; });
    }
    function current() { return trail.length ? trail[trail.length - 1] : tree; }
    function color(category, depth, i) {
      var strength = depth === 1 ? 100 : depth === 2 ? 84 - (i % 3) * 14 : 58 - (i % 3) * 10;
      return "color-mix(in srgb, var(" + CAT_VAR[category] + ") " + strength + "%, var(--surface))";
    }

    function sector(a0, a1, r0, r1) {
      function p(r, a) { return (r * Math.sin(a)).toFixed(2) + " " + (-r * Math.cos(a)).toFixed(2); }
      if (a1 - a0 > Math.PI * 1.999) a1 = a0 + Math.PI * 1.999;
      var large = a1 - a0 > Math.PI ? 1 : 0;
      return "M" + p(r1, a0) + "A" + r1 + " " + r1 + " 0 " + large + " 1 " + p(r1, a1) +
        "L" + p(r0, a1) + "A" + r0 + " " + r0 + " 0 " + large + " 0 " + p(r0, a0) + "Z";
    }

    var RINGS = [[39, 64], [65, 83], [84, 99]];

    function show(node, note) {
      center.textContent = "";
      center.appendChild(el("b", "", fmtSize(node === tree ? tree.bytes : node.bytes)));
      center.appendChild(el("span", "", node === tree ? "used of " + fmtSize(tree.total) : node.name));
      if (note) center.appendChild(el("small", "", note));
    }
    function rest() { show(current(), trail.length ? "Back" : ""); }
    function hot(id, node) {
      box.classList.toggle("is-hovering", !!id);
      Object.keys(arcs).forEach(function (k) { arcs[k].classList.toggle("is-hot", k === id); });
      Object.keys(rowsById).forEach(function (k) { rowsById[k].classList.toggle("is-hot", k === id); });
      if (node) show(node, ""); else rest();
    }

    function go(path, moveFocus) {
      trail = path;
      draw();
      if (moveFocus) {
        var target = $("button.space-row", listEl) || $("button", crumbs);
        if (target) target.focus({ preventScroll: true });
      }
    }

    function ring(node, a0, a1, depth, category, path) {
      if (depth > RINGS.length || !node.children) return;
      var scale = (a1 - a0) / (depth === 1 && node === tree ? tree.total : node.bytes);
      var angle = a0, small = 0, smallStart = 0;
      ordered(node).forEach(function (child, i) {
        var span = child.bytes * scale;
        var cat = category || child.key;
        if (span < 0.022) {
          if (!small) smallStart = angle;
          small += child.bytes;
          angle += span;
          return;
        }
        var radii = RINGS[depth - 1];
        var p = svgEl("path", { d: sector(angle, angle + span, radii[0], radii[1]) }, svg);
        p.style.fill = color(cat, depth, i);
        var id = idOf(child), childPath = path.concat(child);
        arcs[id] = p;
        p.addEventListener("pointerenter", function () { hot(id, child); });
        p.addEventListener("click", function () {
          if (child.children) go(childPath); else hot(id, child);
        });
        ring(child, angle, angle + span, depth + 1, cat, childPath);
        angle += span;
      });
      if (small && angle - smallStart > 0.008) {
        var rr = RINGS[depth - 1];
        var q = svgEl("path", { d: sector(smallStart, angle, rr[0], rr[1]) }, svg);
        q.style.fill = "color-mix(in srgb, var(--cat-other) 40%, var(--surface))";
        var bytes = small;
        q.addEventListener("pointerenter", function () { hot("", { name: "Smaller items", bytes: bytes }); });
      }
    }

    function draw() {
      var node = current();
      svg.textContent = "";
      arcs = {};
      rowsById = {};
      box.classList.remove("is-hovering");
      if (node === tree) {
        var used = tree.bytes / tree.total * Math.PI * 2;
        if (tree.free > 0) svgEl("path", { d: sector(used, Math.PI * 2, RINGS[0][0], RINGS[0][1]), "class": "free-arc" }, svg);
      }
      ring(node, 0, Math.PI * 2, 1, trail.length ? trail[0].key : "", trail);
      center.disabled = !trail.length;
      rest();

      crumbs.textContent = "";
      [tree].concat(trail).forEach(function (n, i) {
        if (i) crumbs.appendChild(el("span", "sep", "/"));
        if (i === trail.length) {
          var here = el("span", "here", n.name);
          here.setAttribute("aria-current", "location");
          crumbs.appendChild(here);
        } else {
          var b = el("button", "", n.name);
          b.type = "button";
          b.addEventListener("click", function () { go(trail.slice(0, i), true); });
          crumbs.appendChild(b);
        }
      });

      listEl.textContent = "";
      var kids = ordered(node);
      if (node === tree && tree.free > 0) kids.push({ key: "free", name: "Free space", bytes: tree.free });
      kids.forEach(function (child, i) {
        var li = el("li"), id = idOf(child);
        var row = el(child.children ? "button" : "div", "space-row");
        var sw = el("i", "swatch");
        sw.setAttribute("aria-hidden", "true");
        sw.style.background = child.key === "free" ? "var(--track)" :
          color(trail.length ? trail[0].key : child.key, trail.length + 1 > 3 ? 3 : trail.length ? 2 : 1, i);
        row.appendChild(sw);
        row.appendChild(el("span", "name", child.name));
        row.appendChild(el("span", "size", fmtSize(child.bytes)));
        if (child.children) {
          row.type = "button";
          row.appendChild(icon("chevron", "row-chevron"));
          row.addEventListener("click", function () { go(trail.concat(child), true); });
        } else row.appendChild(el("span", "spacer"));
        row.addEventListener("pointerenter", function () { hot(id, child); });
        row.addEventListener("pointerleave", function () { hot(""); });
        rowsById[id] = row;
        li.appendChild(row);
        listEl.appendChild(li);
      });
    }

    svg.addEventListener("pointerleave", function () { hot(""); });
    center.addEventListener("click", function () { go(trail.slice(0, -1), false); });
    draw();
  }

  /* ---------- usage over time ---------- */

  function initChart() {
    var box = $("[data-chart]");
    if (!box) return;
    var points = [];
    var SERIES = [["movies", "Movies", 1], ["tv", "TV Shows", 2], ["other", "Other", 3]];

    function day(ts, long) {
      var d = new Date(ts * 1000);
      return d.toLocaleDateString([], long ? { day: "numeric", month: "short", year: "numeric" } : { day: "numeric", month: "short" });
    }
    function used(p) { return p[1] + p[2] + p[3]; }

    function draw() {
      box.textContent = "";
      var W = box.clientWidth || 600, H = box.clientHeight || 220;
      var svg = svgEl("svg", { viewBox: "0 0 " + W + " " + H, role: "img" }, box);
      if (points.length < 2) {
        svgEl("text", { x: W / 2, y: H / 2, "text-anchor": "middle" }, svg).textContent = "No readings yet";
        return;
      }
      var first = points[0], last = points[points.length - 1];
      svg.setAttribute("aria-label", "Used space went from " + fmtSize(used(first)) + " on " + day(first[0]) + " to " +
        fmtSize(used(last)) + " of " + fmtSize(last[4]) + " on " + day(last[0]));

      var TB = 1024 * GiB;
      var max = Math.max.apply(null, points.map(function (p) { return Math.max(used(p), p[4]); }));
      var stepY = max > 2 * TB ? TB : TB / 2;
      var top = Math.ceil(max / stepY) * stepY;
      var m = { l: 0, r: 52, t: 8, b: 22 };
      var pw = W - m.l - m.r, ph = H - m.t - m.b;
      var t0 = first[0], span = (last[0] - t0) || 1;
      function x(t) { return m.l + (t - t0) / span * pw; }
      function y(v) { return m.t + ph - v / top * ph; }

      for (var v = 0; v <= top; v += stepY) {
        svgEl("line", { x1: m.l, x2: m.l + pw, y1: y(v), y2: y(v), "class": "gridline" }, svg);
        svgEl("text", { x: W, y: y(v) + 4, "text-anchor": "end" }, svg).textContent = v ? fmtSize(v) : "0";
      }
      var base = points.map(function () { return 0; });
      SERIES.forEach(function (s) {
        var upper = points.map(function (p, i) { return base[i] + p[s[2]]; });
        var d = "";
        points.forEach(function (p, i) { d += (i ? "L" : "M") + x(p[0]).toFixed(1) + "," + y(upper[i]).toFixed(1); });
        for (var i = points.length - 1; i >= 0; i--) d += "L" + x(points[i][0]).toFixed(1) + "," + y(base[i]).toFixed(1);
        svgEl("path", { d: d + "Z", "class": "band band-" + s[0] }, svg);
        base = upper;
      });
      var cap = "";
      points.forEach(function (p, i) { cap += (i ? "L" : "M") + x(p[0]).toFixed(1) + "," + y(p[4]).toFixed(1); });
      svgEl("path", { d: cap, "class": "capacity-line" }, svg);
      [0, 0.5, 1].forEach(function (f) {
        var anchor = f === 0 ? "start" : f === 1 ? "end" : "middle";
        var ts = t0 + span * f;
        svgEl("text", { x: m.l + pw * f, y: H - 4, "text-anchor": anchor }, svg).textContent =
          span > 200 * 86400 ? new Date(ts * 1000).toLocaleDateString([], { month: "short", year: "numeric" }) : day(ts);
      });

      var cross = svgEl("line", { y1: m.t, y2: m.t + ph, "class": "cross", visibility: "hidden" }, svg);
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
        cross.setAttribute("visibility", "visible");
        tip.textContent = "";
        tip.appendChild(el("b", "", day(best[0], true)));
        SERIES.concat([["", "Used", 0]]).forEach(function (s) {
          var line = el("p");
          line.appendChild(el("span", "", s[1]));
          line.appendChild(el("span", "", fmtSize(s[2] ? best[s[2]] : used(best))));
          tip.appendChild(line);
        });
        tip.hidden = false;
        var left = x(best[0]) + 12;
        if (left + tip.offsetWidth > W) left = x(best[0]) - tip.offsetWidth - 12;
        tip.style.left = Math.max(0, left) + "px";
        tip.style.top = "8px";
      }
      hit.addEventListener("pointermove", move);
      hit.addEventListener("pointerdown", move);
      hit.addEventListener("pointerleave", function () {
        tip.hidden = true;
        cross.setAttribute("visibility", "hidden");
      });
    }

    function table() {
      var body = $("[data-chart-table] tbody");
      body.textContent = "";
      var n = Math.min(8, points.length);
      for (var i = 0; i < n; i++) {
        var p = points[Math.round(i * (points.length - 1) / Math.max(n - 1, 1))];
        var tr = el("tr");
        tr.appendChild(el("td", "", day(p[0], true)));
        [1, 2, 3].forEach(function (k) { tr.appendChild(el("td", "", fmtSize(p[k]))); });
        body.appendChild(tr);
      }
    }

    function loadRange() {
      var range = $('[data-range] input:checked').value;
      fetch(box.getAttribute("data-src") + "?range=" + encodeURIComponent(range), { credentials: "same-origin" })
        .then(function (r) {
          if (!r.ok) throw new Error("HTTP " + r.status);
          return r.json();
        })
        .then(function (d) { points = d.points; draw(); table(); })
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
      node.appendChild(item.path !== undefined ? icon("chevron", "row-chevron") : el("span"));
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

  initShell();
  if (page === "overview") initOverview();
  if (page === "reclaim") initReclaim();
  if (page === "oversized") initOversized();
  if (page === "storage") {
    initFolders();
    initRescan();
  }
})();
