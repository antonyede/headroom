/* Headroom library UI: progressive enhancement only, no dependencies. */
(function () {
  "use strict";

  var STORE_KEY = "headroom.preview.v4";
  var PAGE_SIZE = 20;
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
  function csrf() { return document.body.getAttribute("data-csrf") || ""; }
  function canDelete() { return document.body.getAttribute("data-can-delete") === "1"; }
  function postJson(url, body) {
    return fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-CSRF-Token": csrf() },
      body: JSON.stringify(body || {})
    }).then(function (resp) {
      return resp.json().catch(function () { return {}; }).then(function (data) {
        if (!resp.ok) {
          var err = new Error(data.error || "Request failed");
          err.status = resp.status;
          throw err;
        }
        return data;
      });
    });
  }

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

  /* ---------- tooltips ---------- */

  var tipCount = 0;

  // The bubble is only visual. Screen readers get the same text as each trigger's description.
  function setTip(node, text) {
    node.setAttribute("data-tip", text);
    if (!node.matches("a, button, summary, input, [tabindex]")) return;
    var id = node.getAttribute("aria-describedby");
    var desc = id && document.getElementById(id);
    if (!desc) {
      var host = node.closest("dialog") || document.body;
      var store = $(":scope > [data-tip-text]", host);
      if (!store) {
        store = el("div");
        store.setAttribute("data-tip-text", "");
        store.hidden = true;
        host.appendChild(store);
      }
      desc = el("span");
      desc.id = "tip-" + (++tipCount);
      store.appendChild(desc);
      node.setAttribute("aria-describedby", desc.id);
    }
    desc.textContent = text;
  }

  var hideTip = function () {};

  function initTips() {
    var bubble = el("div", "bubble");
    bubble.setAttribute("aria-hidden", "true");
    bubble.hidden = true;
    var layered = typeof bubble.showPopover === "function";
    if (layered) bubble.setAttribute("popover", "manual");

    var current = null, pinned = false, held = false, showTimer, hideTimer, holdTimer, start;

    function place() {
      var r = current.getBoundingClientRect();
      var w = bubble.offsetWidth, h = bubble.offsetHeight;
      var x = Math.max(8, Math.min(r.left + r.width / 2 - w / 2, document.documentElement.clientWidth - w - 8));
      var y = r.top - h - 8;
      if (y < 8) y = Math.min(r.bottom + 8, window.innerHeight - h - 8);
      bubble.style.left = x + "px";
      bubble.style.top = y + "px";
    }
    function show(trigger) {
      clearTimeout(hideTimer);
      var text = trigger.getAttribute("data-tip");
      if (!text) return;
      hide();
      current = trigger;
      // Anything outside an open modal dialog is inert, so the bubble moves in with its trigger.
      var host = trigger.closest("dialog") || document.body;
      if (bubble.parentNode !== host) host.appendChild(bubble);
      bubble.textContent = text;
      bubble.hidden = false;
      if (layered) bubble.showPopover();
      place();
    }
    function hide() {
      clearTimeout(showTimer);
      if (!current) return;
      current = null;
      pinned = false;
      if (layered && bubble.matches(":popover-open")) bubble.hidePopover();
      bubble.hidden = true;
    }
    hideTip = hide;

    function trigger(node) { return node && node.closest ? node.closest("[data-tip]") : null; }
    function hasOwnAction(node) { return node.matches("a, button:not(.tip-btn)"); }

    document.addEventListener("pointerover", function (ev) {
      if (ev.pointerType !== "mouse") return;
      if (bubble.contains(ev.target)) { clearTimeout(hideTimer); return; }
      var t = trigger(ev.target);
      if (!t) return;
      clearTimeout(hideTimer);
      if (t === current) return;
      clearTimeout(showTimer);
      showTimer = setTimeout(function () { show(t); }, 150);
    });
    document.addEventListener("pointerout", function (ev) {
      if (ev.pointerType !== "mouse") return;
      var from = bubble.contains(ev.target) ? bubble : trigger(ev.target);
      var to = ev.relatedTarget;
      if (!from || (to && (from.contains(to) || bubble.contains(to) || (current && current.contains(to))))) return;
      clearTimeout(showTimer);
      if (!pinned) hideTimer = setTimeout(hide, 180);
    });
    document.addEventListener("focusin", function (ev) {
      var t = trigger(ev.target);
      if (t && ev.target.matches(":focus-visible")) show(t);
    });
    document.addEventListener("focusout", function (ev) {
      if (current && current === trigger(ev.target) && !pinned) hide();
    });

    // Touch: a tap opens the bubble, except on controls that do something else, which use a long press.
    document.addEventListener("pointerdown", function (ev) {
      var t = trigger(ev.target);
      held = false;
      if (current && t !== current && !bubble.contains(ev.target)) hide();
      if (ev.pointerType !== "mouse" && t && hasOwnAction(t)) {
        start = { x: ev.clientX, y: ev.clientY };
        holdTimer = setTimeout(function () { held = true; show(t); pinned = true; }, 450);
      }
    });
    ["pointerup", "pointercancel"].forEach(function (name) {
      document.addEventListener(name, function () { clearTimeout(holdTimer); });
    });
    document.addEventListener("pointermove", function (ev) {
      if (start && Math.abs(ev.clientX - start.x) + Math.abs(ev.clientY - start.y) > 10) clearTimeout(holdTimer);
    });
    document.addEventListener("contextmenu", function (ev) {
      if (held && trigger(ev.target)) ev.preventDefault();
    });
    document.addEventListener("click", function (ev) {
      if (held) {
        held = false;
        ev.preventDefault();
        ev.stopPropagation();
        return;
      }
      var t = trigger(ev.target);
      if (!t || hasOwnAction(t)) return;
      ev.preventDefault();
      ev.stopPropagation();
      if (current === t && pinned) { hide(); return; }
      if (current !== t) show(t);
      pinned = true;
    }, true);
    window.addEventListener("keydown", function (ev) {
      if (ev.key !== "Escape" || !current) return;
      hide();
      ev.preventDefault();
      ev.stopImmediatePropagation();
    }, true);
    function follow() {
      if (!current) return;
      var r = current.getBoundingClientRect();
      if (r.bottom < 0 || r.top > window.innerHeight) hide(); else place();
    }
    document.addEventListener("scroll", follow, { capture: true, passive: true });
    window.addEventListener("resize", follow);

    $$("[data-tip]").forEach(function (node) { setTip(node, node.getAttribute("data-tip")); });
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
    initTips();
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

    document.addEventListener("pointerover", function (ev) {
      var row = ev.target.closest && ev.target.closest(".item-main[aria-controls]");
      if (!row) return;
      var list = row.closest("[data-history-url]");
      var item = row.closest(".item");
      if (!list || !item) return;
      prefetchHistory(item.getAttribute("data-id"), list.getAttribute("data-history-url"));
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
        var detail = document.getElementById(row.getAttribute("aria-controls"));
        detail.hidden = open;
        if (!open) ensureDetail(detail).then(function () { loadItemHistory(detail); });
        return;
      }
      var preset = ev.target.closest("[data-preset]");
      if (preset) {
        var form = preset.closest("form");
        form.elements.target.value = preset.getAttribute("data-preset");
        if (page === "reclaim") form.requestSubmit();
        else form.elements.target.dispatchEvent(new Event("input", { bubbles: true }));
        return;
      }
      if (ev.target.closest("[data-reset-preview]")) {
        try { localStorage.removeItem(STORE_KEY); } catch (e) { /* nothing stored */ }
        location.href = location.pathname;
      }
    });
  }

  function ensureDetail(detail) {
    if (!detail || !detail.dataset.detailUrl || detail.dataset.ready === "1") {
      return Promise.resolve();
    }
    if (detail._loading) return detail._loading;
    detail._loading = fetch(detail.dataset.detailUrl, {
      credentials: "same-origin",
      headers: { "Accept": "text/html" }
    }).then(function (resp) {
      if (!resp.ok) throw new Error("HTTP " + resp.status);
      return resp.text();
    }).then(function (html) {
      detail.innerHTML = html;
      detail.dataset.ready = "1";
      var li = detail.closest(".item");
      if (li && window.headroomPaint) window.headroomPaint(li.getAttribute("data-id"));
    }).catch(function () {
      detail._loading = null;
    });
    return detail._loading;
  }

  var historyCache = {};

  function historyUrl(box) {
    return box.dataset.url + "?id=" + encodeURIComponent(box.dataset.id);
  }

  function prefetchHistory(id, url) {
    if (!id || !url || historyCache[id]) return;
    historyCache[id] = fetch(url + "?id=" + encodeURIComponent(id), {
      headers: { "Accept": "application/json" }
    }).then(function (resp) { return resp.json(); }).catch(function () {
      delete historyCache[id];
      return null;
    });
  }

  function loadItemHistory(detail) {
    var box = detail && $("[data-item-history]", detail);
    if (!box || box.dataset.pending !== "1" || box.dataset.loaded === "1") return;
    box.dataset.loaded = "1";
    var pending = historyCache[box.dataset.id] || fetch(historyUrl(box), {
      headers: { "Accept": "application/json" }
    }).then(function (resp) { return resp.json(); });
    pending.then(function (data) {
      if (!data) throw new Error("history");
      var watchers = data.watchers || [];
      if (!watchers.length) {
        box.innerHTML = '<p class="card-sub">No one in the household has played this.</p>';
        box.dataset.pending = "0";
        return;
      }
      var html = '<ul class="watchers">';
      watchers.forEach(function (w) {
        var rows = w.history || [];
        var episode = rows.some(function (h) { return h.episode; });
        html += "<li><details class=\"watcher\"><summary><span class=\"watcher-name\">" +
          escapeHtml(w.name) + "</span> <span class=\"watcher-far\">" +
          escapeHtml(w.progress || "") + "</span></summary><div class=\"history\"><table><thead><tr>" +
          "<th scope=\"col\">Date</th>" + (episode ? "<th scope=\"col\">Episode</th>" : "") +
          "<th scope=\"col\">Watched</th></tr></thead><tbody>";
        rows.forEach(function (h) {
          html += "<tr><td>" + escapeHtml(dayLabel(h.ts)) + "</td>" +
            (episode ? "<td>" + escapeHtml(h.episode || "–") + "</td>" : "") +
            "<td>" + escapeHtml(h.label || (h.complete ? "Watched" : (h.percent ? "Stopped at " + h.percent + "%" : "Started"))) + "</td></tr>";
        });
        html += "</tbody></table></div></details></li>";
      });
      html += "</ul>";
      box.innerHTML = html;
      box.dataset.pending = "0";
    }).catch(function () { box.dataset.loaded = "0"; });
  }

  function dayLabel(ts) {
    if (!ts) return "–";
    var d = new Date(Number(ts) * 1000);
    var months = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
    return d.getUTCDate() + " " + months[d.getUTCMonth()] + " " + d.getUTCFullYear();
  }

  function escapeHtml(value) {
    return String(value || "").replace(/[&<>"']/g, function (ch) {
      return ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[ch];
    });
  }

  /* ---------- what an entry can delete ---------- */

  function seasonsLeft(e) { return e.seasons.filter(function (s) { return !store.removed[s.id]; }); }
  function gone(e) { return e.kind === "movie" ? !!store.removed[e.id] : !seasonsLeft(e).length; }
  function defaultSeasons(e) { return seasonsLeft(e).filter(function (s) { return s["default"]; }); }
  function isRanked(e) {
    return e.status === "ranked" && !gone(e) && (e.kind === "movie" || !!defaultSeasons(e).length);
  }
  // The server ranks the untouched library, so tell it what has been kept or deleted here.
  function planUrl(base, gb, entries) {
    var ids = function (test) {
      return encodeURIComponent(entries.filter(test).map(function (e) { return e.id; }).join(","));
    };
    return base + "?target_gb=" + encodeURIComponent(gb) + "&keep=" + ids(isKept) + "&exclude=" + ids(function (e) {
      return gone(e) || (e.kind === "show" && seasonsLeft(e).length < e.seasons.length);
    });
  }
  function fetchJson(url) {
    return fetch(url, { credentials: "same-origin" }).then(function (res) {
      if (!res.ok) throw new Error("HTTP " + res.status);
      return res.json();
    });
  }

  /* ---------- reclaim ---------- */

  function initReclaim() {
    var list = $("[data-items]");
    if (!list) return;

    var entries = readJson("entries-data", []);
    var lists = { "": list, unranked: $("[data-unranked-list]"), kept: $("[data-kept-list]") };
    var filters = $("[data-filters]"), dock = $("[data-dock]"), sheet = $("[data-sheet]");
    var targetForm = $("[data-target-form]"), targetResult = $("[data-target-result]");
    var selectAll = $("[data-select-all]"), more = $("[data-more]");
    var failNext = params.get("fail") === "1";
    var now = +list.getAttribute("data-now");
    var total = +list.getAttribute("data-total");
    var used = +list.getAttribute("data-used") - removedBytes();
    var selected = {}, chosen = {}, preset = {}, visible = [], limit = PAGE_SIZE, busy = false, shownAt = 0;

    var rows = entries.map(function (e, order) {
      var li = $('.item[data-id="' + e.id + '"]');
      $$("[data-season]", li).forEach(function (s) { if (store.removed[s.getAttribute("data-season")]) s.remove(); });
      var score = $("[data-score]", li);
      return { e: e, id: e.id, li: li, order: order, check: $("[data-select]", li), keep: $("[data-keep]", li),
        score: score, tip: score.getAttribute("data-tip") };
    });
    var byId = {};
    rows.forEach(function (r) { byId[r.id] = r; });
    window.headroomPaint = function (id) {
      var row = byId[id];
      if (!row) return;
      $$("[data-season]", row.li).forEach(function (s) {
        if (store.removed[s.getAttribute("data-season")]) s.remove();
      });
      paintRow(row);
    };

    function picks(e) {
      if (chosen[e.id]) return chosen[e.id];
      var set = {};
      defaultSeasons(e).forEach(function (s) { set[s.id] = true; });
      return set;
    }
    function units(e) {
      if (e.kind === "movie") {
        return store.removed[e.id] ? [] : [{ id: e.id, bytes: e.bytes, kind: "movies", torrent: e.torrent, last: e.last_watched_ts }];
      }
      var set = picks(e);
      return seasonsLeft(e).filter(function (s) { return set[s.id]; }).map(function (s) {
        return { id: s.id, bytes: s.bytes, kind: "tv", number: s.number, role: s.role, torrent: s.torrent, last: s.last_watched_ts };
      });
    }
    function bytesOf(e) { return sum(units(e), "bytes"); }
    function onDisk(e) { return e.kind === "movie" ? e.bytes : sum(seasonsLeft(e), "bytes"); }
    function wholeShow(e) {
      return e.kind === "show" && preset[e.id] === "all" && units(e).length === seasonsLeft(e).length;
    }
    function scopeLabel(e) {
      if (e.kind === "movie") return "";
      if (wholeShow(e)) return "Whole show";
      return seasonLabel(units(e).map(function (u) { return u.number; }));
    }

    function paintRow(r) {
      var e = r.e, u = units(e), bytes = sum(u, "bytes"), disk = onDisk(e), ranked = isRanked(e), kept = isKept(e);
      var usual = e.kind === "movie" ? e.bytes : sum(defaultSeasons(e), "bytes");
      $("[data-size]", r.li).textContent = fmtSize(bytes || usual || disk);
      $("[data-size-note]", r.li).textContent = ranked ? "Deletability " + e.index.toLocaleString() : (e.status === "new" ? "protected" : "not ranked");
      var tip = e.status_tip || r.tip;
      if (!ranked && e.status === "ranked") tip = "Not ranked: nothing before the current season";
      if (e.kind === "show" && bytes && bytes !== usual) {
        tip += "\nYour choice: " + fmtSize(bytes) + " of " + fmtSize(disk) + " on disk";
      }
      setTip(r.score, tip);
      r.check.disabled = !u.length || kept;
      r.keep.setAttribute("aria-pressed", String(kept));
      setTip(r.keep, kept ? "Kept. Press to put it back on the list." : "Keep: leave it off the list");
      if (e.kind === "show") paintSeasons(r, u);
    }

    function paintSeasons(r, u) {
      var e = r.e, inUse = {};
      u.forEach(function (x) { inUse[x.id] = true; });
      var left = seasonsLeft(e), usual = defaultSeasons(e);
      left.forEach(function (s) {
        var box = $('[data-season="' + s.id + '"] [data-season-check]', r.li);
        if (box) box.checked = !!inUse[s.id];
      });

      var isUsual = usual.length && u.length === usual.length && usual.every(function (s) { return inUse[s.id]; });
      var isAll = left.length && u.length === left.length;
      var which = isAll && preset[e.id] === "all" ? "all" : isUsual ? "past" : isAll ? "all" : "";
      $$("[data-action] input", r.li).forEach(function (radio) {
        radio.checked = radio.value === which;
        radio.disabled = radio.value === "past" && !usual.length;
      });

      var numbers = u.map(function (x) { return x.number; });
      var inPlay = u.some(function (x) { return x.role !== "past"; });
      var stays = left.some(function (s) { return !inUse[s.id] && s.role !== "past"; });
      var text = !u.length ? "Tick the seasons to delete." :
        wholeShow(e) ? "Deletes every season and stops Sonarr downloading more." :
        "Deletes " + seasonLabel(numbers) + "." +
          (inPlay ? " Includes a season still being watched or not yet reached." :
            stays ? " Current and upcoming seasons stay." : "");
      var note = $("[data-action-note]", r.li);
      if (note && note.textContent !== text) note.textContent = text;
    }

    function render() {
      var type = filters.elements.type.value, neverOnly = filters.elements.never.checked;
      var counts = { unranked: 0, kept: 0 }, position = 0, matched = 0, extra = 0;
      visible = [];
      rows.forEach(function (r) {
        var e = r.e;
        if (gone(e)) { r.li.remove(); delete selected[r.id]; return; }
        var group = isKept(e) ? "kept" : isRanked(e) ? "" : "unranked";
        lists[group].appendChild(r.li);
        if (!group) position++;
        paintRow(r);
        var show = (type === "all" || e.kind === type) && (!neverOnly || e.never);
        if (show && !group) {
          matched++;
          if (matched > limit && !selected[r.id]) { show = false; extra++; }
        }
        r.li.hidden = !show;
        if (show && group) counts[group]++;
        if (show && !group && units(e).length) visible.push(r);
        if (!show || isKept(e) || !units(e).length) delete selected[r.id];
      });

      ["unranked", "kept"].forEach(function (name) {
        var fold = $('[data-fold="' + name + '"]');
        fold.hidden = !counts[name];
        $("[data-fold-count]", fold).textContent = counts[name];
      });
      list.hidden = !matched;
      more.hidden = !extra;
      more.textContent = "Show " + Math.min(extra, PAGE_SIZE) + " more";
      $(".list-head").hidden = !visible.length;
      $("[data-filter-empty]").hidden = !!(matched || counts.unranked || counts.kept);
      renderSelection();
    }

    function selection() { return rows.filter(function (r) { return selected[r.id]; }); }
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
      selectAll.nextElementSibling.textContent = picked && picked === visible.length ? "Deselect all" : "Select shown";
      dock.hidden = !sel.length;
      $("[data-dock-count]").textContent = sel.length + " selected";
      $("[data-dock-bytes]").textContent = fmtSize(selectionBytes());
    }

    function syncUrl() {
      var q = new URLSearchParams(location.search);
      q.set("type", filters.elements.type.value);
      if (filters.elements.never.checked) q.set("view", "never"); else q.delete("view");
      q.delete("target");
      q.delete("open");
      history.replaceState(null, "", "?" + q.toString());
    }

    /* space target */

    function pickForTarget(gb) {
      targetResult.textContent = "Picking…";
      fetchJson(planUrl(list.getAttribute("data-plan"), gb, entries))
        .then(function (plan) {
          filters.elements.type.value = "all";
          filters.elements.never.checked = false;
          selected = {};
          chosen = {};
          preset = {};
          plan.picked.forEach(function (id) { if (byId[id]) selected[id] = true; });
          limit = PAGE_SIZE;
          render();
          var n = selection().length;
          targetResult.textContent = "";
          if (!n) { targetResult.textContent = "Nothing on the list right now."; return; }
          targetResult.appendChild(el("strong", "", plan.met ?
            "Selected the top " + n + ": " + fmtSize(selectionBytes()) + "." :
            "The whole list is only " + fmtSize(selectionBytes()) + ", so all of it is selected."));
          targetResult.appendChild(document.createTextNode(" Nothing is deleted until you confirm."));
        })
        .catch(function () { targetResult.textContent = "Couldn’t pick items. Try again."; });
    }
    targetForm.addEventListener("submit", function (ev) {
      ev.preventDefault();
      pickForTarget(targetForm.elements.target.value);
    });

    /* list events */

    var type = params.get("type");
    var input = type && filters.querySelector('input[name="type"][value="' + CSS.escape(type) + '"]');
    if (input) input.checked = true;
    filters.elements.never.checked = params.get("view") === "never";

    filters.addEventListener("change", function () {
      limit = PAGE_SIZE;
      targetResult.textContent = "";
      syncUrl();
      render();
    });
    filters.addEventListener("submit", function (ev) { ev.preventDefault(); });
    more.addEventListener("click", function () {
      var before = visible.length;
      limit += PAGE_SIZE;
      render();
      if (visible[before]) $(".item-main", visible[before].li).focus();
    });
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
        preset[r.id] = ev.target.value;
        chosen[r.id] = {};
        (ev.target.value === "all" ? seasonsLeft(r.e) : defaultSeasons(r.e)).forEach(function (s) { chosen[r.id][s.id] = true; });
        paintRow(r);
      } else if (ev.target.matches("[data-season-check]")) {
        var id = ev.target.closest("[data-season]").getAttribute("data-season");
        chosen[r.id] = picks(r.e);
        delete preset[r.id];
        if (ev.target.checked) chosen[r.id][id] = true; else delete chosen[r.id][id];
        paintRow(r);
      }
      if (!units(r.e).length) delete selected[r.id];
      renderSelection();
    });
    $("[data-clear]").addEventListener("click", function () {
      selected = {};
      targetResult.textContent = "";
      render();
    });
    $(".main").addEventListener("click", function (ev) {
      var button = ev.target.closest("button[data-keep]");
      if (!button) return;
      var r = byId[button.closest(".item").getAttribute("data-id")];
      var value = !isKept(r.e);
      var index = visible.indexOf(r);
      store.kept[r.id] = value;
      save();
      postJson("api/keep", { id: r.id, kept: value }).catch(function () {});
      hideTip();
      render();
      // The row may have left the list: keep keyboard focus where the user was.
      if (r.li.offsetParent) button.focus();
      else if (visible.length) visible[Math.min(Math.max(index, 0), visible.length - 1)].keep.focus();
      else $('[data-fold="' + (value ? "kept" : "unranked") + '"] summary').focus();
      showToast(value ? "Keeping " + r.e.title : r.e.title + " is back on the list");
    });

    /* review, confirm, delete */

    var confirmBtn = $("[data-confirm]", sheet), backBtn = $("[data-back]", sheet);

    function selectionPayload(sel) {
      return sel.map(function (r) {
        var seasons = [];
        if (r.e.kind === "show") {
          var picked = chosen[r.id] || picks(r.e);
          seasons = Object.keys(picked);
        }
        return { id: r.id, seasons: seasons };
      });
    }

    function step(name) {
      $$("[data-step]", sheet).forEach(function (s) {
        var on = s.getAttribute("data-step") === name;
        s.hidden = !on;
        if (on) sheet.setAttribute("aria-labelledby", s.getAttribute("data-label"));
      });
      shownAt = Date.now();
      hideTip();
    }
    function allUnits(sel) { return sel.reduce(function (a, r) { return a.concat(units(r.e)); }, []); }
    function torrents(sel) { return allUnits(sel).filter(function (u) { return u.torrent; }).length; }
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
      $("[data-sheet-after]").textContent = total
        ? "Your disk goes from " + Math.round(used / total * 100) +
          "% to " + Math.round((used - bytes) / total * 100) + "% full."
        : "Quota is unknown, so the disk percentage cannot be shown.";

      var ul = $("[data-sheet-list]");
      ul.textContent = "";
      sel.forEach(function (r) {
        var li = el("li");
        var name = el("span", "name", r.e.title);
        if (r.e.kind === "show") name.appendChild(el("span", "tag", scopeLabel(r.e)));
        li.appendChild(name);
        li.appendChild(el("span", "size", fmtSize(bytesOf(r.e))));
        var x = el("button", "icon-btn");
        x.type = "button";
        x.setAttribute("aria-label", "Don’t remove " + r.e.title);
        x.appendChild(icon("close"));
        x.addEventListener("click", function () {
          delete selected[r.id];
          render();
          renderSheet();
          if (sheet.open) $("[data-continue]", sheet).focus();
        });
        li.appendChild(x);
        ul.appendChild(li);
      });

      var count = torrents(sel);
      $("[data-sheet-torrents]").textContent = count ?
        "Files are deleted, and " + plural(count, "torrent") + " removed from Transmission." :
        "Files are deleted from disk.";
      var whole = sel.filter(function (r) { return wholeShow(r.e); });
      var partial = sel.some(function (r) { return r.e.kind === "show" && !wholeShow(r.e); });
      $("[data-sheet-monitor]").textContent = "Unmonitored in " + managersOf(sel).join(" and ") + ".";
      setTip($("[data-sheet-monitor-tip]"), "So nothing is downloaded again." +
        (partial ? "\nFor shows, only the seasons listed. New episodes still download." : "") +
        (whole.length ? "\n" + whole.map(function (r) { return r.e.title; }).join(", ") + " stops downloading altogether." : ""));

      var recent = sel.filter(function (r) {
        return units(r.e).some(function (u) { return u.last && now - u.last < 182 * 86400; });
      });
      var recentNote = $("[data-sheet-recent]");
      recentNote.hidden = !recent.length;
      recentNote.lastElementChild.textContent = "Watched in the last 6 months: " +
        recent.map(function (r) { return r.e.title; }).join(", ") + ".";
    }

    function renderConfirm(planned) {
      var sel = selection(), one = sel.length === 1;
      var first = sel[0];
      var title = !one ? "Permanently delete " + sel.length + " items?" :
        first.e.kind === "movie" ? "Permanently delete “" + first.e.title + "”?" :
        "Permanently delete " + (wholeShow(first.e) ? "all of" : scopeLabel(first.e) + " of") +
          " “" + first.e.title + "”?";
      $("[data-confirm-title]").textContent = title;
      var count = torrents(sel), single = allUnits(sel).length === 1;
      var text = $("[data-confirm-text]");
      text.textContent = "";
      text.appendChild(document.createTextNode((single ? "It" : "They") + " will be deleted from disk" +
        (!count ? "" : single ? " and its torrent removed" : ", along with " + plural(count, "torrent")) +
        ". This frees "));
      text.appendChild(el("strong", "", fmtSize(selectionBytes())));
      text.appendChild(document.createTextNode(" and can’t be undone."));
      if (planned && planned.actions && planned.actions.length) {
        text.appendChild(document.createTextNode(" " + planned.actions.map(function (a) {
          return a.detail;
        }).join(" ")));
      }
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
      confirmBtn.textContent = one ? "Delete" : "Delete " + sel.length + " items";
    }

    function setBusy(on) {
      busy = on;
      confirmBtn.disabled = on;
      backBtn.disabled = on;
    }

    $("[data-review]").addEventListener("click", function () {
      if (!canDelete()) return;
      step("review");
      setBusy(false);
      renderSheet();
      sheet.showModal();
      $("[data-step=review] .sheet-scroll", sheet).scrollTop = 0;
      // Start on the safe choice at every step.
      $("[data-step=review] [data-sheet-close]", sheet).focus();
    });
    $("[data-continue]", sheet).addEventListener("click", function () {
      var button = $("[data-continue]", sheet);
      button.disabled = true;
      postJson("api/remove/plan", { items: selectionPayload(selection()) }).then(function (planned) {
        button.disabled = false;
        renderConfirm(planned);
        step("confirm");
        backBtn.focus();
      }).catch(function (err) {
        button.disabled = false;
        showToast(err.message || "Couldn’t prepare the removal");
      });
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
      hideTip();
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
      function finish(freed) {
        doomed.forEach(function (u) { store.removed[u.id] = { bytes: u.bytes, kind: u.kind }; });
        used -= freed;
        save();
        sel.forEach(function (r) {
          delete chosen[r.id];
          delete preset[r.id];
          doomed.forEach(function (u) {
            var season = $('[data-season="' + u.id + '"]', r.li);
            if (season) season.remove();
          });
        });
        selected = {};
        targetResult.textContent = "";
        render();
        $("[data-done-bytes]").textContent = fmtSize(freed);
        $("[data-done-text]").textContent = plural(sel.length, "item") + " deleted." +
          (total ? " Your disk is now " + Math.round(used / total * 100) + "% full." : "");
        step("done");
        $("#done-title").focus();
      }
      if (failNext) {
        setTimeout(function () {
          setBusy(false);
          failNext = false;
          $("[data-sheet-error]").hidden = false;
          confirmBtn.textContent = "Try again";
          confirmBtn.focus();
        }, 400);
        return;
      }
      postJson("api/remove", { items: selectionPayload(sel) }).then(function (result) {
        setBusy(false);
        finish(result.bytes || sum(doomed, "bytes"));
      }).catch(function (err) {
        setBusy(false);
        var box = $("[data-sheet-error]");
        box.hidden = false;
        var text = $("[data-sheet-error-text]", box);
        if (text) text.textContent = err.message || "Couldn’t finish the removal.";
        confirmBtn.textContent = "Try again";
        confirmBtn.focus();
      });
    });

    render();
    var wanted = parseInt(params.get("target"), 10);
    if (wanted > 0) {
      targetForm.elements.target.value = wanted;
      pickForTarget(wanted);
    }
    var openRow = byId[params.get("open")];
    if (openRow && !gone(openRow.e)) {
      limit = Math.max(limit, openRow.order + 1);
      render();
      var fold = openRow.li.closest("details.fold");
      if (fold) fold.open = true;
      $(".item-main", openRow.li).click();
      openRow.li.scrollIntoView({ block: "center" });
    }
  }

  /* ---------- overview ---------- */

  function initCapacity() {
    var box = $("[data-capacity]");
    if (!box || !removedBytes()) return;
    var d = box.dataset, total = +d.total, used = +d.used - removedBytes();
    if (!total) return;
    var percent = used / total * 100;
    setText("[data-used-text]", fmtSize(used));
    setText("[data-free-text]", fmtSize(total - used) + " free");
    ["movies", "tv"].forEach(function (kind) {
      var seg = $('[data-cat-seg="' + kind + '"]', box);
      var bytes = +seg.dataset.bytes - removedBytes(kind);
      seg.style.flexBasis = (bytes / total * 100).toFixed(2) + "%";
      setTip(seg, seg.getAttribute("data-tip").replace(/:.*/, ": " + fmtSize(bytes)));
    });
    var level = ["critical", "high", "warning"].filter(function (l) { return percent >= +d[l]; })[0];
    var chip = $(".chip", box);
    if (chip && !level) chip.remove();
    else if (chip) {
      chip.className = "tip-btn chip chip-" + level;
      $("span", chip).textContent = { warning: "Getting full", high: "Almost full", critical: "Critically full" }[level];
      setTip(chip, "More than " + Math.round(+d[level]) + "% of the disk is used.");
    }
  }

  function initTop() {
    var box = $("[data-top]");
    if (!box) return;
    var entries = readJson("entries-data", []);
    var byId = {};
    entries.forEach(function (e) { byId[e.id] = e; });
    var position = 0;
    $$("li", box).forEach(function (li) {
      var e = byId[li.getAttribute("data-id")];
      var on = isRanked(e) && !isKept(e);
      if (on) position++;
      li.hidden = !on || position > 5;
      if (on) position++;
    });

    var wrap = $(".next-target"), form = $("[data-target-form]", wrap), out = $("[data-target-result]", wrap), timer, latest = 0;
    function preview() {
      var gb = parseFloat(form.elements.target.value), ticket = ++latest;
      if (!(gb > 0 && gb <= 2000)) { out.textContent = ""; return; }
      fetchJson(planUrl(wrap.getAttribute("data-plan"), gb, entries))
        .then(function (plan) {
          if (ticket !== latest) return;
          out.textContent = "";
          out.appendChild(el("strong", "", !plan.picked.length ? "Nothing on the list." :
            plan.met ? "The top " + plan.picked.length + " free " + fmtSize(plan.bytes) + "." :
            "The whole list frees " + fmtSize(plan.bytes) + "."));
        })
        .catch(function () { if (ticket === latest) out.textContent = ""; });
    }
    form.addEventListener("input", function () {
      clearTimeout(timer);
      timer = setTimeout(preview, 200);
    });
    preview();
  }

  function initOverview() {
    initCapacity();
    initTop();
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

  var CAT_VAR = { movies: "--cat-movies", tv: "--cat-tv", music: "--cat-music", other: "--cat-other", downloads: "--cat-downloads", junk: "--cat-junk" };

  function initSunburst() {
    var box = $("[data-sunburst]"), source = readJson("tree-data", null);
    if (!box || !source) return;
    var svg = $("svg", box), center = $("[data-up]", box);
    var listEl = $("[data-space-list]"), crumbs = $("[data-space-crumbs]");
    var legend = $("[data-space-legend]");
    var chartSrc = ($("[data-chart-src]") || {}).getAttribute ? $("[data-chart-src]").getAttribute("data-chart-src") : "";
    var trail = [], arcs = {}, rowsById = {};
    var tree = source;

    function prune(node, keepBytes) {
      if (!node.children) return store.removed[node.id] ? null : node;
      node.children = node.children.map(function (child) { return prune(child, false); }).filter(Boolean);
      if (!keepBytes) node.bytes = sum(node.children, "bytes");
      return node.bytes ? node : null;
    }
    function prepare(node) {
      var freed = removedBytes();
      var used = node.bytes, free = node.free, total = node.total;
      node.children = (node.children || []).map(function (child) {
        child.keepBytes = true;
        return prune(child, true);
      }).filter(Boolean);
      node.bytes = freed ? Math.max(0, used - freed) : used;
      node.total = total;
      node.free = freed ? Math.max((total || 0) - node.bytes, 0) : free;
      node.name = "All storage";
      return node;
    }
    prepare(source);

    function idOf(n) { return n.id || n.key; }
    function kidsOf(n) { return n.children || []; }
    function canZoom(n) { return !!(n && (n.more || (n.children && n.children.length))); }
    function ordered(n) {
      var kids = kidsOf(n).filter(function (child) { return child.bytes > 0; });
      if (/^show-/.test(n.id || "") || /^season-/.test(n.id || "")) return kids;
      return kids.sort(function (a, b) { return b.bytes - a.bytes; });
    }
    function current() { return trail.length ? trail[trail.length - 1] : tree; }
    function color(category, depth, i) {
      var strength = depth === 1 ? 100 : 78 - (i % 3) * 12;
      var token = CAT_VAR[category] || "--cat-other";
      return "color-mix(in srgb, var(" + token + ") " + strength + "%, var(--surface))";
    }
    function drawLegend() {
      if (!legend) return;
      legend.textContent = "";
      var node = current();
      var rows = ordered(node).slice(0, 8);
      var category = trail.length ? (trail[0].key || "other") : "";
      rows.forEach(function (child, i) {
        var li = el("li");
        var sw = el("i", "swatch");
        var key = trail.length ? category : (child.key || "other");
        sw.style.background = color(key, trail.length ? 2 : 1, i);
        li.appendChild(sw);
        li.appendChild(document.createTextNode(child.name));
        legend.appendChild(li);
      });
    }

    function sector(a0, a1, r0, r1) {
      function p(r, a) { return (r * Math.sin(a)).toFixed(2) + " " + (-r * Math.cos(a)).toFixed(2); }
      if (a1 - a0 > Math.PI * 1.999) a1 = a0 + Math.PI * 1.999;
      var large = a1 - a0 > Math.PI ? 1 : 0;
      return "M" + p(r1, a0) + "A" + r1 + " " + r1 + " 0 " + large + " 1 " + p(r1, a1) +
        "L" + p(r0, a1) + "A" + r0 + " " + r0 + " 0 " + large + " 0 " + p(r0, a0) + "Z";
    }

    var RINGS = [[46, 72], [74, 99]];

    function show(node, note) {
      center.textContent = "";
      center.appendChild(el("b", "", fmtSize(node === tree ? tree.bytes : node.bytes)));
      center.appendChild(el("span", "", node === tree
        ? (tree.total ? "used of " + fmtSize(tree.total) : "quota unknown")
        : node.name));
      if (note) center.appendChild(el("small", "", note));
    }
    function rest() { show(current(), trail.length ? "Back" : ""); }
    function hot(id, node) {
      box.classList.toggle("is-hovering", !!id);
      Object.keys(arcs).forEach(function (k) { arcs[k].classList.toggle("is-hot", k === id); });
      Object.keys(rowsById).forEach(function (k) { rowsById[k].classList.toggle("is-hot", k === id); });
      if (node) show(node, ""); else rest();
    }

    function zoom() {
      if (window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches) return;
      box.classList.remove("is-zooming");
      void box.offsetWidth;
      box.classList.add("is-zooming");
    }

    function ensure(node, done) {
      if (!node || !node.more || node.children || !chartSrc) { done(); return; }
      fetch(chartSrc + "?id=" + encodeURIComponent(idOf(node)), { credentials: "same-origin" })
        .then(function (r) { if (!r.ok) throw new Error("chart"); return r.json(); })
        .then(function (payload) {
          node.children = payload.children || [];
          node.more = false;
          done();
        })
        .catch(function () { done(); });
    }

    function go(path, moveFocus) {
      var target = path.length ? path[path.length - 1] : tree;
      ensure(target, function () {
        trail = path;
        zoom();
        draw();
        if (moveFocus) {
          var focus = $("button.space-row", listEl) || $("button", crumbs);
          if (focus) focus.focus({ preventScroll: true });
        }
      });
    }

    function ring(node, a0, a1, depth, category, path) {
      if (depth > RINGS.length || !kidsOf(node).length) return;
      var denom = depth === 1 && node === tree ? (tree.total || tree.bytes) : node.bytes;
      var scale = denom ? (a1 - a0) / denom : 0;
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
        p.setAttribute("data-tip", child.name + " · " + fmtSize(child.bytes));
        var id = idOf(child), childPath = path.concat(child);
        arcs[id] = p;
        p.addEventListener("pointerenter", function () { hot(id, child); });
        p.addEventListener("click", function () {
          if (canZoom(child)) go(childPath); else hot(id, child);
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
        var used = tree.total ? tree.bytes / tree.total * Math.PI * 2 : Math.PI * 2;
        if (tree.free > 0) svgEl("path", { d: sector(used, Math.PI * 2, RINGS[0][0], RINGS[0][1]), "class": "free-arc" }, svg);
      }
      ring(node, 0, Math.PI * 2, 1, trail.length ? (trail[0].key || "") : "", trail);
      center.disabled = !trail.length;
      rest();
      drawLegend();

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
        var row = el(canZoom(child) ? "button" : "div", "space-row");
        var sw = el("i", "swatch");
        sw.setAttribute("aria-hidden", "true");
        sw.style.background = child.key === "free" ? "var(--track)" :
          color(trail.length ? (trail[0].key || child.key) : (child.key || "other"), 1, i);
        row.appendChild(sw);
        row.appendChild(el("span", "name", child.name));
        row.appendChild(el("span", "size", fmtSize(child.bytes)));
        if (canZoom(child)) {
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

  function initLook() {
    var button = $("[data-partial-review]");
    if (!button) return;
    var status = $("[data-partial-status]");
    button.addEventListener("click", function () {
      var ids = $$("[data-partial]:checked").map(function (input) { return input.value; });
      if (!ids.length) {
        if (status) status.textContent = "Select at least one file.";
        return;
      }
      if (!canDelete()) {
        if (status) status.textContent = document.body.getAttribute("data-delete-tip") || "Deletion is off.";
        return;
      }
      button.disabled = true;
      postJson(button.getAttribute("data-plan"), { ids: ids })
        .then(function (plan) {
          var names = (plan.items || []).map(function (item) { return item.name; }).join(", ");
          var ok = window.confirm("Delete " + plan.count + " leftover file" + (plan.count === 1 ? "" : "s") +
            " (" + fmtSize(plan.bytes) + ")? This cannot be undone.\n" + names);
          if (!ok) {
            button.disabled = false;
            return null;
          }
          return postJson(button.getAttribute("data-delete"), { ids: ids });
        })
        .then(function (result) {
          if (!result) return;
          window.location.reload();
        })
        .catch(function (err) {
          button.disabled = false;
          if (status) status.textContent = err.message || "Could not delete those files.";
        });
    });
  }

  /* ---------- usage over time ---------- */

  function initChart() {
    var box = $("[data-chart]");
    if (!box) return;
    var points = [];
    var estimated = [];
    var estimateNote = "";
    var SERIES = [["movies", "Movies", 1], ["tv", "TV Shows", 2], ["music", "Music", 3], ["other", "Other", 4], ["downloads", "Downloads", 5], ["junk", "Junk & caches", 6]];

    function day(ts, long) {
      var d = new Date(ts * 1000);
      return d.toLocaleDateString([], long ? { day: "numeric", month: "short", year: "numeric" } : { day: "numeric", month: "short" });
    }
    function used(p) {
      var total = 0;
      for (var i = 1; i < p.length - 1; i++) total += p[i];
      return total;
    }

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
        fmtSize(used(last)) + " of " + fmtSize(last[last.length - 1]) + " on " + day(last[0]));

      var TB = 1024 * GiB;
      var max = Math.max.apply(null, points.map(function (p) { return Math.max(used(p), p[p.length - 1]); }));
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
      function bandPath(rows, index) {
        var running = rows.map(function () { return 0; });
        SERIES.forEach(function (s) {
          if (s[2] < index) {
            running = running.map(function (v, i) { return v + rows[i][s[2]]; });
          }
        });
        var topLine = running.map(function (v, i) { return v + rows[i][index]; });
        var d = "";
        rows.forEach(function (p, i) { d += (i ? "L" : "M") + x(p[0]).toFixed(1) + "," + y(topLine[i]).toFixed(1); });
        for (var i = rows.length - 1; i >= 0; i--) d += "L" + x(rows[i][0]).toFixed(1) + "," + y(running[i]).toFixed(1);
        return d + "Z";
      }
      function slice(flag) {
        var rows = [];
        points.forEach(function (p, i) {
          if (!!estimated[i] === flag) rows.push(p);
        });
        if (flag && rows.length && points.length > rows.length) {
          var next = points[rows.length];
          if (next) rows.push(next);
        }
        if (!flag && estimated[0] && rows.length) {
          var prev = points[points.length - rows.length - 1];
          if (prev) rows.unshift(prev);
        }
        return rows;
      }
      var recorded = slice(false);
      var guessed = slice(true);
      SERIES.forEach(function (s) {
        if (guessed.length > 1) {
          svgEl("path", { d: bandPath(guessed, s[2]), "class": "band band-" + s[0] + " is-estimate" }, svg);
        }
        if (recorded.length > 1) {
          svgEl("path", { d: bandPath(recorded, s[2]), "class": "band band-" + s[0] }, svg);
        } else if (guessed.length < 2 && points.length > 1) {
          svgEl("path", { d: bandPath(points, s[2]), "class": "band band-" + s[0] }, svg);
        }
      });
      var cap = "";
      points.forEach(function (p, i) { cap += (i ? "L" : "M") + x(p[0]).toFixed(1) + "," + y(p[p.length - 1]).toFixed(1); });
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
        var bestIndex = 0;
        points.forEach(function (p, i) {
          if (Math.abs(p[0] - t) < Math.abs(points[bestIndex][0] - t)) bestIndex = i;
        });
        var best = points[bestIndex];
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
        if (estimated[bestIndex] && estimateNote) {
          tip.appendChild(el("p", "tip-note", estimateNote));
        }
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
        var idx = Math.round(i * (points.length - 1) / Math.max(n - 1, 1));
        var p = points[idx];
        var tr = el("tr");
        tr.appendChild(el("td", "", day(p[0], true) + (estimated[idx] ? " (estimate)" : "")));
        var cols = [1, 2, 3, 4, 5, 6];
        cols.forEach(function (k) { tr.appendChild(el("td", "", fmtSize(p[k]))); });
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
        .then(function (d) {
          points = d.points || [];
          estimated = d.estimated || [];
          estimateNote = d.estimate_note || "";
          var key = $("[data-estimate-key]");
          if (key) key.hidden = !estimated.some(Boolean);
          draw();
          table();
        })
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
      li.appendChild(node);
      if (item.freeable !== null && item.freeable !== undefined && item.freeable < item.bytes * 0.98) {
        node.classList.add("shares");
        setTip(node, item.freeable < item.bytes * 0.02 ? "Hard-linked elsewhere: deleting it frees nothing." :
          "Deleting it frees " + fmtSize(item.freeable) + "; the rest is hard-linked elsewhere.");
      }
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
          hideTip();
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
      fetch("api/rescan", { method: "POST", headers: { "X-Headroom": "1" } })
        .then(function () {
          button.disabled = false;
          button.textContent = "Rescan";
          label.textContent = "Scan started";
        })
        .catch(function () {
          button.disabled = false;
          button.textContent = "Rescan";
          label.textContent = "Couldn’t start a scan";
        });
    });
  }

  function initRefresh() {
    var button = $("[data-refresh]");
    if (!button) return;
    button.addEventListener("click", function () {
      button.disabled = true;
      button.textContent = "Refreshing…";
      postJson(button.getAttribute("data-url"), {})
        .then(function () { window.setTimeout(function () { location.reload(); }, 1500); })
        .catch(function (err) {
          button.disabled = false;
          button.textContent = "Refresh now";
          window.alert(err.message || "Could not refresh");
        });
    });
  }

  function initReplace() {
    var sheet = $("[data-replace-sheet]");
    if (!sheet) return;
    var body = $("[data-replace-body]", sheet);
    var chosen = null;

    function closeSheet() { if (sheet.open) sheet.close(); }
    $$("[data-replace-close]").forEach(function (btn) { btn.addEventListener("click", closeSheet); });

    function paintReleases(data) {
      chosen = null;
      body.textContent = "";
      if (data.plex_only) {
        body.appendChild(el("p", "", data.message || "Replace needs this title in Radarr or Sonarr."));
        if (data.can_add) {
          var add = el("button", "btn btn-primary", "Add to Radarr");
          add.type = "button";
          add.addEventListener("click", function () {
            if (!canDelete()) { body.appendChild(el("p", "footnote", document.body.getAttribute("data-delete-tip"))); return; }
            postJson(sheet.getAttribute("data-add"), { id: data.id }).then(function (result) {
              body.appendChild(el("p", "", result.message || "Added."));
            }).catch(function (err) { body.appendChild(el("p", "footnote", err.message)); });
          });
          body.appendChild(add);
        }
        return;
      }
      var releases = data.releases || [];
      if (!releases.length) {
        body.appendChild(el("p", "", "No smaller release turned up."));
        return;
      }
      body.appendChild(el("p", "card-sub", "The current file is removed only after the grab. The title stays monitored, and there is a gap until the new file arrives. This cannot be undone."));
      var list = el("ul", "group replace-list");
      releases.forEach(function (release, index) {
        var li = el("li");
        var button = el("button", "replace-pick");
        button.type = "button";
        button.appendChild(el("span", "row-title", (release.recommended ? "Recommended · " : "") + fmtSize(release.bytes)));
        button.appendChild(el("span", "row-sub", [release.resolution, release.codec, release.seeders + " seeders", release.indexer, "saves " + fmtSize(release.saved_bytes)].filter(Boolean).join(" · ")));
        button.addEventListener("click", function () {
          chosen = release;
          $$(".replace-pick", list).forEach(function (node) { node.classList.remove("is-on"); });
          button.classList.add("is-on");
          confirmBtn.disabled = false;
        });
        if (index === 0) {
          chosen = release;
          button.classList.add("is-on");
        }
        li.appendChild(button);
        list.appendChild(li);
      });
      body.appendChild(list);
      var confirmBtn = el("button", "btn btn-primary", "Grab this release");
      confirmBtn.type = "button";
      confirmBtn.addEventListener("click", function () {
        if (!chosen) return;
        if (!canDelete()) {
          body.appendChild(el("p", "footnote", document.body.getAttribute("data-delete-tip") || "Set a password first."));
          return;
        }
        var ok = window.confirm("Grab this release and remove the current file? There will be a gap until the smaller file arrives. This cannot be undone.");
        if (!ok) return;
        confirmBtn.disabled = true;
        postJson(sheet.getAttribute("data-grab"), { id: data.id, guid: chosen.guid, indexer_id: chosen.indexer_id })
          .then(function (result) {
            body.textContent = "";
            body.appendChild(el("p", "", result.message || "Grabbed."));
          })
          .catch(function (err) {
            confirmBtn.disabled = false;
            body.appendChild(el("p", "footnote", err.message || "Could not grab that release."));
          });
      });
      body.appendChild(confirmBtn);
    }

    document.addEventListener("click", function (ev) {
      var button = ev.target.closest("[data-replace]");
      if (!button) return;
      body.textContent = "";
      body.appendChild(el("p", "card-sub", "Searching…"));
      sheet.showModal();
      var url = sheet.getAttribute("data-search") + "?id=" + encodeURIComponent(button.getAttribute("data-id")) +
        (button.getAttribute("data-efficient") === "1" ? "&efficient=1" : "");
      fetch(url, { credentials: "same-origin" }).then(function (resp) { return resp.json(); }).then(paintReleases)
        .catch(function () { body.textContent = "Could not search for a smaller release."; });
    });

    var bulk = $("[data-swap-bulk]");
    if (bulk) {
      bulk.addEventListener("click", function () {
        var picked = $$("[data-swap]:checked");
        if (!picked.length) {
          $("[data-swap-status]").textContent = "Select at least one title.";
          return;
        }
        var saving = picked.reduce(function (sum, input) { return sum + (+input.getAttribute("data-save") || 0); }, 0);
        var ok = window.confirm("Swap " + picked.length + " H.264 file" + (picked.length === 1 ? "" : "s") +
          " for smaller HEVC or AV1 copies? Estimated saving " + fmtSize(saving) +
          ". Each current file is removed after its grab, so there is a gap until the new file arrives. This cannot be undone.");
        if (!ok) return;
        if (!canDelete()) {
          $("[data-swap-status]").textContent = document.body.getAttribute("data-delete-tip") || "Set a password first.";
          return;
        }
        bulk.disabled = true;
        var chain = Promise.resolve();
        picked.forEach(function (input) {
          chain = chain.then(function () {
            var id = input.value;
            $("[data-swap-status]").textContent = "Searching…";
            return fetch(sheet.getAttribute("data-search") + "?id=" + encodeURIComponent(id) + "&efficient=1", { credentials: "same-origin" })
              .then(function (resp) { return resp.json(); })
              .then(function (data) {
                var best = (data.releases || [])[0];
                if (!best) throw new Error("No smaller HEVC or AV1 release for one title.");
                return postJson(sheet.getAttribute("data-grab"), { id: id, guid: best.guid, indexer_id: best.indexer_id });
              });
          });
        });
        chain.then(function () {
          $("[data-swap-status]").textContent = "Grabbed. There is a gap until the smaller files arrive.";
          bulk.disabled = false;
        }).catch(function (err) {
          bulk.disabled = false;
          $("[data-swap-status]").textContent = err.message || "Could not finish the swap.";
        });
      });
    }

    function poll() {
      fetch(sheet.getAttribute("data-status"), { credentials: "same-origin" })
        .then(function (resp) { return resp.json(); })
        .then(function (data) {
          var jobs = data.jobs || {};
          Object.keys(jobs).forEach(function (id) {
            var mark = document.querySelector('[data-id="' + id + '"] [data-replace-pending]');
            if (mark && jobs[id].state !== "done") mark.hidden = false;
          });
        }).catch(function () {});
    }
    poll();
    window.setInterval(poll, 20000);
  }

  initShell();
  initRefresh();
  initReplace();
  if (page === "overview") {
    initOverview();
    initLook();
  }
  if (page === "reclaim") {
    initReclaim();
    document.addEventListener("change", function (event) {
      var select = event.target.closest("[data-current-season]");
      if (!select) return;
      postJson("api/season-current", { id: select.getAttribute("data-show"), season: +select.value })
        .then(function () { window.location.reload(); })
        .catch(function () {});
    });
  }
  if (page === "oversized") initOversized();
  if (page === "storage") {
    initFolders();
    initRescan();
  }
})();
