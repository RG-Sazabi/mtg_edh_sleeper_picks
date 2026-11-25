import logging
import os
import threading
import time

from flask import Flask, render_template, request, redirect, url_for, jsonify

from services import (
    archidekt,
    bulk,
    card_detail,
    edhrec,
    pipeline,
    scryfall,
    tag_policy,
)

app = Flask(__name__)
logging.basicConfig(level=logging.INFO)


@app.context_processor
def inject_data_snapshot():
    # Footer "Card data as of ..." line (base.html). snapshot_info() is pure — it
    # never triggers or waits on a bulk load, so every page renders instantly.
    return {"data_snapshot": bulk.snapshot_info()}


@app.route("/", methods=["GET", "POST"])
def index():
    if request.method == "POST":
        # Archidekt deck-URL branch (issue #33). Checked first; falls through to
        # the commander/partner name flow when the deck field is empty. Routing
        # carries ?deck=<id> for issue #34 (deck-scoped scoring), which the
        # commander route currently ignores.
        archidekt_url = request.form.get("archidekt_url", "").strip()
        if archidekt_url:
            deck_id = archidekt.parse_deck_id(archidekt_url)
            deck = archidekt.get_deck(deck_id) if deck_id else None
            if not deck:
                return (
                    render_template(
                        "error.html",
                        message="Couldn't read that Archidekt deck. Check the "
                        "URL is a public archidekt.com deck link.",
                    ),
                    400,
                )
            names = deck["commander_names"]
            if not names or len(names) > 2:
                return (
                    render_template(
                        "error.html",
                        message="Couldn't find a commander in that deck. The "
                        "deck needs a card in its Commander category.",
                    ),
                    400,
                )
            if len(names) == 2:
                slug = edhrec.resolve_pairing_slug(names[0], names[1])
            else:
                slug = edhrec.slugify(names[0])
            return redirect(url_for("commander", slug=slug, deck=deck["deck_id"]))

        name = request.form.get("commander", "").strip()
        partner = request.form.get("partner", "").strip()
        if name:
            # A partner pairing routes through one combined EDHRec slug; the whole
            # scoring/Slept On pipeline then treats it as a single commander.
            if partner:
                slug = edhrec.resolve_pairing_slug(name, partner)
            else:
                slug = edhrec.slugify(name)
            return redirect(url_for("commander", slug=slug))
    return render_template("index.html")


@app.route("/commanders.json")
def commanders_json():
    # Commander-name list for the search-bar autocomplete. First hit on a cold
    # server warms the bulk store (seconds); the page renders without waiting on it.
    scryfall.warm_up()
    return jsonify(bulk.commander_names())


@app.route("/partners")
def partners():
    # Partner-eligibility + legal-pairing pool for the second autocomplete.
    # {'eligible': bool, 'kind': str, 'partners': [name, ...]}.
    scryfall.warm_up()
    name = request.args.get("name", "").strip()
    return jsonify(bulk.partner_eligibility(name))


def _canonical_redirect(error):
    # EDHRec answered the slug with a redirect stub (reversed partner pairing):
    # send the browser one hop to the same route on the canonical slug, keeping
    # the query string. None when the error is a real error.
    if not getattr(error, "redirect_slug", ""):
        return None
    args = dict(request.view_args or {})
    args["slug"] = error.redirect_slug
    url = url_for(request.endpoint, **args)
    query = request.query_string.decode("utf-8", "replace")
    return redirect(f"{url}?{query}" if query else url, code=302)


def _prefs() -> dict:
    # Remembered filters (sleeper_prefs cookie, written by filters.js): the
    # defaults for any selection param the URL leaves out.
    return pipeline.parse_prefs_cookie(request.cookies.get(pipeline.PREFS_COOKIE))


@app.route("/commander/<slug>")
def commander(slug):
    # Scope params (theme/budget/bracket/level/include_types/deck) are validated
    # into ViewParams, with a warning per dropped value; selection params (N,
    # price, pauper, inclusion cap, hide-in-deck, mutes) are clamped, falling back
    # to the sleeper_prefs cookie for filters the URL omits. The whole
    # view is built by services/pipeline.py; ?refresh=1 refetches EDHRec + deck.
    view, warnings = pipeline.parse_view_params(slug, request.args)
    sel = pipeline.parse_selection_params(request.args, _prefs())
    refresh = request.args.get("refresh", "") == "1"
    started = time.perf_counter()
    result = pipeline.build_commander_view(
        view, sel, refresh=refresh, warnings=warnings
    )
    if isinstance(result, pipeline.ViewError):
        moved = _canonical_redirect(result)
        if moved:
            return moved
        return render_template("error.html", message=result.message), result.status
    context = result.template_context()
    built = time.perf_counter()
    page = render_template("commander.html", **context)
    app.logger.info(
        "commander %s: built %.0f ms, rendered %.0f ms",
        slug,
        (built - started) * 1000,
        (time.perf_counter() - built) * 1000,
    )
    return page


@app.route("/commander/<slug>/panel/<panel>")
def commander_panel(slug, panel):
    # One panel body as an HTML fragment, already filtered on the server (PRD
    # section 5): panel in slept-on | edhrec | deck; same view + selection params
    # as the page. Errors come back as a fragment with data-error and the page
    # route's status codes.
    started = time.perf_counter()
    view, _ = pipeline.parse_view_params(slug, request.args)
    sel = pipeline.parse_selection_params(request.args, _prefs())
    result = pipeline.build_panel(view, sel, panel)
    ms = round((time.perf_counter() - started) * 1000)
    moved = _canonical_redirect(result)
    if moved:
        return moved
    if isinstance(result, pipeline.ViewError):
        body = render_template(
            "_panel_fragment.html", panel=panel, error=result.message, ms=ms
        )
        status = result.status
    else:
        body = render_template("_panel_fragment.html", error="", ms=ms, **result)
        status = 200
    app.logger.info(
        "panel %s/%s: %d, built %d ms, total %.0f ms",
        slug,
        panel,
        status,
        ms,
        (time.perf_counter() - started) * 1000,
    )
    return body, status, {"Cache-Control": "no-store"}


@app.route("/commander/<slug>/card/<oracle_id>")
def commander_card(slug, oracle_id):
    # Card detail overlay (WP-5) as an HTML fragment: one card in the context of
    # a commander view. Same view params as the page and panels, plus mute /
    # allow, so the breakdown matches the tile. Unknown commander or card ->
    # a small error fragment (data-error) with the status, never a 500.
    started = time.perf_counter()
    view, _ = pipeline.parse_view_params(slug, request.args)
    sel = pipeline.parse_selection_params(request.args, _prefs())
    resolved = pipeline.resolve(view, sel)
    detail = None
    moved = _canonical_redirect(resolved)
    if moved:
        return moved
    if isinstance(resolved, pipeline.ViewError):
        error, status = resolved.message, resolved.status
    else:
        detail = card_detail.build_detail(resolved, oracle_id)
        error, status = ("", 200) if detail else ("Card not found.", 404)
    ms = round((time.perf_counter() - started) * 1000)
    if detail:
        body = render_template("_card_detail.html", error="", ms=ms, **detail)
    else:
        body = render_template("_card_detail.html", error=error, ms=ms)
    app.logger.info(
        "card %s/%s: %d, built %d ms, total %.0f ms",
        slug,
        oracle_id,
        status,
        ms,
        (time.perf_counter() - started) * 1000,
    )
    return body, status, {"Cache-Control": "no-store"}


def _warm_up_and_check_tags():
    # Startup: build the bulk store, then warn about deny rules that match no tag
    # (a Scryfall rename or re-parenting would otherwise silently disable one;
    # PRD 6.2 / R10).
    scryfall.warm_up()
    for rule in tag_policy.unmatched_rules():
        app.logger.warning(
            "tag denylist rule matches no oracle tag (renamed upstream?): %s %r",
            rule.kind,
            rule.value,
        )


if __name__ == "__main__":
    # Debug (reloader + Werkzeug debugger) stays ON by default so `python app.py`
    # behaves as before; set FLASK_DEBUG=0 (or false/no/off) to turn it off.
    # FLASK_DEBUG is the variable `flask run` already honours.
    debug = os.environ.get("FLASK_DEBUG", "1").strip().lower() not in (
        "0",
        "false",
        "no",
        "off",
    )
    # Warm the bulk store on startup so the first autocomplete keystroke doesn't
    # pay the bulk load (first run: ~87MB gzip download, then a few seconds of
    # parsing on every start). Run it in a daemon thread so the server
    # still binds immediately (and code-reload stays snappy); ensure_loaded() is
    # thread-safe, so an early request that races the warm-up just waits on it.
    # With the reloader on (debug), only the request-serving child sets
    # WERKZEUG_RUN_MAIN=true — warm there, not in the parent, to avoid loading
    # the bulk files twice.
    if not debug or os.environ.get("WERKZEUG_RUN_MAIN") == "true":
        threading.Thread(target=_warm_up_and_check_tags, daemon=True).start()
    app.run(debug=debug)
