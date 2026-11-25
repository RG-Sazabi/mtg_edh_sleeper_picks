"""
Card detail view (Milestone 1, WP-5): everything the detail overlay shows for one
card in the context of one commander view.

Pure computation over an already resolved view (``pipeline.resolve``) and the
in-memory bulk store: no network, no new scoring. The card is scored exactly as
its tile was (same model, same effective inactive set), so the total, the Fit and
the contributors match what the user clicked on, on every tab.

Two parts carry the logic:

- the **breakdown**: every weighted feature the card carries, active ones first in
  the tooltip's order, then the ones switched off (muted in Diagnostics or off by
  default), each with its weight and, for oracle tags, Scryfall's description;
- **"plays like"** (``comparables``): the reference cards (M1: the commander's
  EDHRec recommendations; M2: the user's deck) that share the most positively
  weighted active features with the card. It is the experienced player's quick
  sanity check ("a cheaper Hardened Scales"), so the shared features are returned
  with each comparable.
"""

import re
from collections.abc import Iterable, Mapping

from services import analysis, bulk, edhrec, scryfall, tag_policy

COMPARABLES_N = 3
# Scryfall layouts whose second face is printed on the back of the card; their
# back image lives at the same URL with /front/ replaced by /back/.
BACK_FACE_LAYOUTS = frozenset({"transform", "modal_dfc", "battle", "reversible_card"})
SPLIT_LAYOUTS = frozenset({"split"})
FACE_TEXT_SEP = "\n//\n"  # bulk._oracle_text joins faces with a "//" line
FACE_NAME_SEP = " // "
EDHREC_SITE = "https://edhrec.com"

_ORACLE_ID_RE = re.compile(r"^[0-9a-fA-F-]{8,64}$")
_MD_LINK_RE = re.compile(r"\[([^\]]*)\]\([^)]*\)")
_MANA_SYMBOL_RE = re.compile(r"\{([^}]+)\}")

STATE_ACTIVE = "active"
STATE_MUTED = "muted"
STATE_DEFAULT_OFF = "off by default"


def is_plausible_oracle_id(oracle_id: str) -> bool:
    """Cheap shape check before a lookup (Scryfall ids are UUIDs)."""
    return bool(oracle_id) and bool(_ORACLE_ID_RE.match(oracle_id))


# --------------------------------------------------------------------------
# Comparables ("plays like")
# --------------------------------------------------------------------------


def _ref_features(card: dict, model) -> tuple[str, ...]:
    raw = analysis.raw_features(
        card,
        level=model.level,
        include_types=model.include_types,
        config=model.config,
    )
    return model.canonical(raw)


def comparables(
    card_feats: Iterable[str],
    reference_cards: Iterable[dict],
    model,
    inactive: frozenset[str] | None,
    n: int = COMPARABLES_N,
    exclude: Iterable[str] = (),
) -> list[dict]:
    """
    Up to ``n`` reference cards that play most like a card with ``card_feats``.

    similarity = sum of ``w_f`` over the features both carry that are active
    (not in ``inactive``; ``None`` = the model's default set) and have
    ``w_f > 0``. Reference cards sharing nothing positive are dropped, so the
    result is empty when nothing is comparable. Ties go to the higher
    ``edhrec_inclusion``, then the name. Names in ``exclude`` (compared via
    ``analysis.normalize_name``; pass the card's own name) are never returned.

    Each entry: ``{name, oracle_id, image_uri, edhrec_inclusion, in_deck,
    similarity, shared: [[feature, weight], ...]}`` with ``shared`` sorted by
    weight descending. Pure; reference cards are not modified.
    """
    weights = model.weights
    if inactive is None:
        inactive = model.default_inactive
    positive = {
        f for f in card_feats if weights.get(f, 0.0) > 0 and f not in inactive
    }
    if not positive or n <= 0:
        return []
    excluded = {analysis.normalize_name(name) for name in exclude}
    seen: set[str] = set()
    scored = []
    for ref in reference_cards:
        key = analysis.normalize_name(ref.get("name", ""))
        if not key or key in excluded or key in seen:
            continue
        seen.add(key)
        shared = sorted(
            ((f, weights[f]) for f in set(_ref_features(ref, model)) & positive),
            key=lambda fw: (-fw[1], fw[0]),
        )
        if not shared:
            continue
        similarity = sum(w for _, w in shared)
        scored.append((similarity, ref, shared))
    scored.sort(
        key=lambda s: (
            -s[0],
            -(s[1].get("edhrec_inclusion") or 0.0),
            s[1].get("name", ""),
        )
    )
    return [
        {
            "name": ref.get("name", ""),
            "oracle_id": ref.get("oracle_id", "") or "",
            "image_uri": ref.get("image_uri", "") or "",
            "edhrec_inclusion": ref.get("edhrec_inclusion") or 0.0,
            "in_deck": bool(ref.get("in_deck")),
            "similarity": similarity,
            "shared": [[f, w] for f, w in shared],
        }
        for similarity, ref, shared in scored[:n]
    ]


# --------------------------------------------------------------------------
# Breakdown
# --------------------------------------------------------------------------


def feature_parts(feature: str) -> tuple[str, str]:
    """``"otag:ramp"`` -> ``("otag", "ramp")``; no prefix -> ``("", feature)``."""
    kind, sep, name = feature.partition(":")
    return (kind, name) if sep else ("", feature)


def plain_description(text: str) -> str:
    """Scryfall tag descriptions use Markdown links (``[sweeper](sweeper)``);
    keep the link text only."""
    return _MD_LINK_RE.sub(r"\1", text or "").strip()


def feature_description(feature: str) -> str:
    """Scryfall's description for an oracle-tag feature, else ``""``."""
    kind, name = feature_parts(feature)
    return plain_description(bulk.tag_description(name)) if kind == "otag" else ""


def breakdown(
    feats: Iterable[str],
    model,
    inactive: frozenset[str],
    mute: frozenset[str] = frozenset(),
) -> dict:
    """
    The full score breakdown of a card with canonical features ``feats``.

    ``rows``: one per weighted feature, active ones first (sorted like the tile
    tooltip: |weight| descending, ties in feature order), then the inactive ones
    (same order). Each row: ``feature, kind, name, weight, sign ("+" / "-"),
    active, state ("active" / "muted" / "off by default"), description,
    deny_category``. A feature in ``inactive`` is "muted" when the user muted it
    (``mute``) and "off by default" otherwise (the model's default set).

    ``total`` is the model's score under ``inactive`` (respects any length
    normalisation); ``active_sum`` the plain sum of the active weights;
    ``normalised`` is True when they differ (``norm`` names how: "sqrt" =
    ``active_sum / sqrt(active_count)``).

    With ``collapse_identical`` a group of identical-carrier features is one
    row (named as the model's breakdown names it; ``also`` lists the card's
    other members of the group). A switched-off member of a group that is
    counted through another member is not listed as off: re-enabling it would
    add nothing. ``deny_category`` / ``deny_reason`` are the row feature's own
    (a denied member keeps its category even when it is not the group's
    representative).
    """
    feats = tuple(feats)
    weights = model.weights
    denylist = model.config.apply_denylist
    active = model.breakdown_features(feats, inactive)
    carried = [f for f in feats if f in weights]
    group_of = model.group_members
    counted = {group_of(f) for f, _ in active}
    off: list[tuple[str, float]] = []
    seen_off: set[tuple[str, ...]] = set()
    for f in carried:
        if f not in inactive:
            continue
        group = group_of(f)
        if group in counted or group in seen_off:
            continue
        seen_off.add(group)
        off.append((f, weights[f]))
    off.sort(key=lambda fw: abs(fw[1]), reverse=True)
    rows = []
    for f, w in active + off:
        kind, name = feature_parts(f)
        is_active = f not in inactive
        if is_active:
            state = STATE_ACTIVE
        elif f in mute:
            state = STATE_MUTED
        else:
            state = STATE_DEFAULT_OFF
        rule = tag_policy.feature_rule(f) if denylist else None
        group = group_of(f)
        also = [m for m in carried if m != f and m in group]
        rows.append({
            "feature": f,
            "kind": kind,
            "name": name,
            "weight": w,
            "sign": "-" if w < 0 else "+",
            "active": is_active,
            "state": state,
            "description": feature_description(f),
            "deny_category": rule.category if rule else "",
            "deny_reason": rule.reason if rule else "",
            "also": [feature_parts(m)[1] for m in also],
        })
    total = model.score_features(feats, inactive)
    active_sum = sum(w for _, w in active)
    return {
        "rows": rows,
        "total": total,
        "active_sum": active_sum,
        "normalised": abs(total - active_sum) > 1e-9,
        "norm": model.config.length_norm,
        "active_count": len(active),
        "inactive_count": len(off),
    }


# --------------------------------------------------------------------------
# Faces, mana symbols, links
# --------------------------------------------------------------------------


def mana_symbols(cost: str) -> list[str]:
    """``"{2}{G}{U/P}"`` -> ``["2", "G", "U/P"]`` (empty for no cost)."""
    return _MANA_SYMBOL_RE.findall(cost or "")


def faces(rec: Mapping) -> list[dict]:
    """
    One entry per face: ``{name, mana_cost, mana_symbols, type_line,
    oracle_text}``. Rules text is split on the ``//`` line the bulk store joins
    faces with; names, costs and type lines on `` // ``. A part missing for a
    face is left empty; a single-faced card gives one entry.
    """
    texts = (rec.get("oracle_text") or "").split(FACE_TEXT_SEP)
    names = (rec.get("name") or "").split(FACE_NAME_SEP)
    costs = (rec.get("mana_cost") or "").split(FACE_NAME_SEP)
    types = (rec.get("type_line") or "").split(FACE_NAME_SEP)
    count = max(len(texts), len(names))

    def part(items: list[str], i: int) -> str:
        if len(items) == 1 and count > 1 and i > 0:
            return ""  # one shared value (e.g. a single cost line) shown once
        return items[i].strip() if i < len(items) else ""

    out = []
    for i in range(count):
        cost = part(costs, i)
        out.append({
            "name": part(names, i) or (rec.get("name") or ""),
            "mana_cost": cost,
            "mana_symbols": mana_symbols(cost),
            "type_line": part(types, i),
            "oracle_text": part(texts, i),
        })
    return out


def images(rec: Mapping) -> dict:
    """``{front, back, back_note}``: ``back`` is the back-face image for layouts
    printed on two sides (derived from the front image URL), ``""`` otherwise;
    ``back_note`` explains a multi-face card shown with one image only."""
    front = rec.get("image_uri") or ""
    layout = rec.get("layout") or ""
    back = ""
    if layout in BACK_FACE_LAYOUTS and "/front/" in front:
        back = front.replace("/front/", "/back/", 1)
    note = ""
    if not back and layout == "meld":
        note = "Meld card: the melded back half is a separate card."
    return {"front": front, "back": back, "back_note": note}


def edhrec_card_url(name: str, layout: str = "") -> str:
    """EDHRec card page. Card slugs follow the commander slug rule
    (``edhrec.slugify``: front face for double-faced / adventure cards), except
    split cards, whose page carries both halves ("Fire // Ice" -> fire-ice)."""
    name = name or ""
    if layout in SPLIT_LAYOUTS:
        name = name.replace(FACE_NAME_SEP, " ")
    slug = edhrec.slugify(name)
    return f"{EDHREC_SITE}/cards/{slug}" if slug else ""


def edhrec_commander_url(slug: str, tag: str = "") -> str:
    path = f"{EDHREC_SITE}/commanders/{edhrec.slugify(slug)}"
    return f"{path}/{tag}" if tag and edhrec.is_safe_scope_slug(tag) else path


# --------------------------------------------------------------------------
# The whole detail context
# --------------------------------------------------------------------------


def detail_card(
    resolved, rec: Mapping
) -> tuple[dict, tuple[str, ...], tuple[str, ...]]:
    """
    The card dict for ``rec`` as a tile shows it, plus its canonical and raw
    features:
    bulk details, the display scope's EDHRec data joined by name (every key of
    the inclusion index, prefixed ``edhrec_``), "in EDHRec list" / "in deck"
    flags, and score / Fit / contributors from the pool's model under the
    view's effective inactive set (``Resolved.score_display_card``).
    """
    card = {
        "name": rec["name"],
        "edhrec_category": "",
        "edhrec_synergy": 0.0,
        "edhrec_inclusion": 0.0,
        "buzzword_score": 0.0,
    }
    card.update(scryfall._details_from_record(rec))
    key = analysis.normalize_name(rec["name"])
    hit = resolved.incl_index.get(key)
    if hit:
        for field, value in hit.items():
            card[f"edhrec_{field}"] = value
    resolved.score_display_card(card)
    card["in_edhrec"] = key in resolved.edhrec_names
    model = resolved.model
    raw = analysis.raw_features(
        card, level=model.level, include_types=model.include_types,
        config=model.config,
    )
    return card, model.canonical(raw), raw


def build_detail(resolved, oracle_id: str) -> dict | None:
    """
    Template context for ``_card_detail.html``, or ``None`` when no card has
    ``oracle_id``. ``resolved`` is ``pipeline.resolve(view, sel)``.

    Keys: ``card`` (tile-shaped dict), ``rec_layout``, ``faces``, ``images``,
    ``oracle_text``, ``mana_cost``, ``breakdown``, ``unweighted`` (features the
    card carries that this commander's model does not weight), ``plays_like``
    (``comparables`` over the EDHRec recommendations), ``pool_size``,
    ``is_commander``, ``links`` ``{scryfall, edhrec_card, edhrec_commander}``,
    ``commander`` (name), ``sample`` (WP-4's sample context when the view has
    one, else None).
    """
    if not is_plausible_oracle_id(oracle_id):
        return None
    rec = bulk.card_by_oracle_id(oracle_id)
    if rec is None:
        return None
    card, feats, raw = detail_card(resolved, rec)
    model = resolved.model
    weighted = set(feats)
    unweighted = [f for f in raw if f not in weighted]
    view = resolved.view
    is_commander = analysis.normalize_name(rec["name"]) in {
        analysis.normalize_name(c.get("name", ""))
        for c in [resolved.info, *resolved.commanders]
        if c
    }
    return {
        "card": card,
        "rec_layout": rec.get("layout") or "",
        "faces": faces(rec),
        "images": images(rec),
        "oracle_text": rec.get("oracle_text") or "",
        "mana_cost": rec.get("mana_cost") or "",
        "breakdown": breakdown(feats, model, resolved.inactive, resolved.sel.mute),
        "unweighted": unweighted,
        "plays_like": comparables(
            feats,
            resolved.edhrec_cards,
            model,
            resolved.inactive,
            n=COMPARABLES_N,
            exclude=[rec["name"]],
        ),
        "pool_size": len(resolved.ranking),
        "is_commander": is_commander,
        "links": {
            "scryfall": rec.get("scryfall_uri") or "",
            "edhrec_card": edhrec_card_url(rec["name"], rec.get("layout") or ""),
            "edhrec_commander": edhrec_commander_url(view.slug, view.tag),
        },
        "commander": (resolved.info or {}).get("name", ""),
        "sample": getattr(resolved, "sample", None),
    }
