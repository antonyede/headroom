"""Design-preview blueprint: sample library data, no live services."""

from __future__ import annotations

from flask import Blueprint, abort, current_app, jsonify, render_template, request, url_for

from .. import __version__
from . import model

bp = Blueprint("preview", __name__, url_prefix="/preview")

STATES = ("ready", "loading", "empty", "error")
PAGES = {
    "overview": "preview/overview.html",
    "reclaim": "preview/reclaim.html",
    "oversized": "preview/oversized.html",
    "storage": "preview/storage.html",
}


def _state():
    value = (request.args.get("state") or "ready").strip().lower()
    return value if value in STATES else "ready"


def _cfg():
    return current_app.config["HEADROOM_CFG"]


def _thresholds():
    cfg = _cfg()
    return {"warning": cfg.warning, "high": cfg.high, "critical": cfg.critical}


def _level(percent):
    from ..app import level_for
    return level_for(percent, _cfg())


def _poster_url(entry_id):
    return url_for("preview.art", entry_id=entry_id)


def _context(active):
    state = _state()
    data = model.page_data(state)
    links = model.link_settings(_cfg())
    entries, oversized = model.decorate(
        data["entries"], data["oversized"], links, _poster_url)
    quota = dict(data["quota_raw"])
    quota["level"] = _level(data["percent_raw"])
    return {
        "version": __version__,
        "state": state,
        "active": active,
        "now": data["now"],
        "quota": quota,
        "thresholds": _thresholds(),
        "entries": entries,
        "oversized": oversized,
        "summary": data["summary"],
        "tree": data["tree"],
        "report": data["report"],
        "scan": data["scan"],
    }


@bp.route("/")
def overview():
    return render_template(PAGES["overview"], **_context("overview"))


@bp.route("/reclaim")
def reclaim():
    return render_template(PAGES["reclaim"], **_context("reclaim"))


@bp.route("/oversized")
def oversized():
    return render_template(PAGES["oversized"], **_context("oversized"))


@bp.route("/storage")
def storage():
    return render_template(PAGES["storage"], **_context("storage"))


@bp.route("/api/directories")
def api_directories():
    path = request.args.get("path", "")
    return jsonify(model.directories_payload(path))


@bp.route("/api/history")
def api_history():
    rng = request.args.get("range", "90d")
    return jsonify(model.history_payload(rng))


@bp.route("/api/plan")
def api_plan():
    target, exclude, keep_ids, error = model.parse_plan_args(
        request.args.get("target_gb"), request.args.get("exclude"),
        request.args.get("keep"), "keep" in request.args)
    if error:
        return jsonify({"error": error}), 400
    return jsonify(model.plan(target, exclude, keep_ids=keep_ids))


@bp.route("/art/<entry_id>")
def art(entry_id):
    """Placeholder poster. This is the seam where real art will later be
    proxied from Tautulli pms_image_proxy, so tokens never reach the browser.
    """
    spec = model.art_spec(entry_id)
    if spec is None:
        abort(404)
    return render_template("preview/poster.svg", **spec), 200, {
        "Content-Type": "image/svg+xml",
    }


@bp.app_template_filter("size")
def size_filter(value):
    return model.format_size(value)


@bp.app_template_filter("ago")
def ago_filter(value):
    return model.format_ago(value)


@bp.app_template_filter("day")
def day_filter(value):
    return model.format_day(value)
