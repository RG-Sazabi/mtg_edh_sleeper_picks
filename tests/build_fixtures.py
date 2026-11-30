"""
Re-record the offline test fixtures under ``tests/fixtures/``. Not run by pytest.

    python tests/build_fixtures.py fetch [FILE ...]  # EDHRec / Archidekt / listing
    python tests/build_fixtures.py extend            # add new pages' cards to sample
    python tests/build_fixtures.py bulk [OUT_DIR]    # full sample from cache/

(run with the project venv's python).

``fetch`` makes polite, spaced requests (one per fixture file) with the app's
User-Agent; name fixture files (e.g. ``edhrec_krenko-mob-boss.json``) to fetch
only those, so re-recording one page never silently changes the others.

``bulk`` reads the real bulk files the app downloaded into ``cache/`` (start the
app once first) and writes a small gzip JSON-Lines sample in the same format:
every card named in the EDHRec / Archidekt fixtures, the commanders, a set of
edge cases (meld, stickers, basics, DFC and "Partner with" commanders, a card
whose cleanest printing has no price), plus the most-played cards of each colour
and a seeded random tail. Each card keeps its cleanest printing and, when
different, its cheapest paper printing; fields the app never reads are stripped
to keep the files small. A full ``bulk`` re-record reshuffles the candidate pool
of every fixture commander (adding a page changes the seeded random tail; a
newer cache also brings new EDHRec ranks, tags and prices), so it can move the
golden Top 10: if it does, regenerate that deliberately (see
``tests/test_scoring.py``) and review the diff. ``bulk OUT_DIR`` writes
elsewhere so a re-record can be checked before it replaces the sample.

``extend`` is the non-disruptive alternative: it keeps every card, printing and
tag already in the sample exactly as recorded, adds the cards of any EDHRec
fixture page not yet covered (plus the tags they need, from today's cache), and
back-fills fields added to ``KEEP`` / ``TAG_KEEP`` (``scryfall_uri``, tag
``description``) on the existing records by printing / tag id. Existing
commanders' weights are untouched; their candidate pools gain only the added
cards, so check the golden test still passes afterwards.
"""

import gzip
import json
import os
import random
import sys
import time

import requests

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from services import bulk  # noqa: E402

FIX = os.path.join(ROOT, "tests", "fixtures")
CACHE = os.path.join(ROOT, "cache")
HEADERS = bulk.HEADERS

EDHREC = "https://json.edhrec.com/pages/commanders/{}.json"
REMOTE = {
    "edhrec_atraxa-praetors-voice.json": EDHREC.format("atraxa-praetors-voice"),
    "edhrec_the-ur-dragon.json": EDHREC.format("the-ur-dragon"),
    "edhrec_thrasios-triton-hero-tymna-the-weaver.json": EDHREC.format(
        "thrasios-triton-hero-tymna-the-weaver"
    ),
    # The M1 evaluation panel (with Atraxa and The Ur-Dragon above).
    "edhrec_vazi-keen-negotiator.json": EDHREC.format("vazi-keen-negotiator"),
    "edhrec_krenko-mob-boss.json": EDHREC.format("krenko-mob-boss"),
    "archidekt_1727139.json": "https://archidekt.com/api/decks/1727139/",
    "scryfall_bulk_data.json": "https://api.scryfall.com/bulk-data",
}

EDGE_CASES = [
    # meld results and their parts
    "Urza, Planeswalker",
    "Urza, Lord Protector",
    "The Mightstone and Weakstone",
    "Brisela, Voice of Nightmares",
    "Gisela, the Broken Blade",
    "Bruna, the Fading Light",
    # basics
    "Plains",
    "Island",
    "Swamp",
    "Mountain",
    "Forest",
    "Wastes",
    "Snow-Covered Forest",
    # commanders: DFC, Partner with pair, vehicle/Grist-style, odd slugs
    "Esika, God of the Tree // The Prismatic Bridge",
    "Pir, Imaginative Rascal",
    "Toothy, Imaginary Friend",
    "Grist, the Hunger Tide",
    "Hearthhull, the Worldseed",
    "Atraxa, Praetors' Voice",
    "The Ur-Dragon",
    "Tymna the Weaver",
    "Thrasios, Triton Hero",
    "Krenko, Mob Boss",
    "Lim-Dûl the Necromancer",
    # the morning's false N/A prices
    "Mana Confluence",
    "Boros Charm",
    "Siege-Gang Commander",
    "Blasphemous Act",
]

KEEP = {
    "object",
    "id",
    "oracle_id",
    "name",
    "lang",
    "released_at",
    "layout",
    "highres_image",
    "mana_cost",
    "cmc",
    "type_line",
    "oracle_text",
    "power",
    "toughness",
    "colors",
    "color_identity",
    "keywords",
    "all_parts",
    "legalities",
    "games",
    "oversized",
    "promo",
    "set",
    "set_type",
    "collector_number",
    "digital",
    "rarity",
    "border_color",
    "frame",
    "frame_effects",
    "full_art",
    "textless",
    "edhrec_rank",
    "scryfall_uri",
    "prices",
    "card_faces",
    "image_uris",
}
TAG_KEEP = ("object", "id", "slug", "type", "description", "parent_ids", "taggings")
FACE_KEEP = {
    "object",
    "name",
    "mana_cost",
    "type_line",
    "oracle_text",
    "power",
    "toughness",
    "colors",
    "image_uris",
}


def fetch(only: list[str] | None = None) -> None:
    os.makedirs(FIX, exist_ok=True)
    unknown = sorted(set(only or []) - set(REMOTE))
    if unknown:
        sys.exit(f"unknown fixture file(s): {unknown}; known: {sorted(REMOTE)}")
    for fname, url in REMOTE.items():
        if only and fname not in only:
            continue
        resp = requests.get(url, headers=HEADERS, timeout=30)
        resp.raise_for_status()
        with open(os.path.join(FIX, fname), "w", encoding="utf-8") as fh:
            json.dump(resp.json(), fh, ensure_ascii=False, separators=(",", ":"))
        print(f"{fname}: {resp.status_code} {len(resp.content):,} bytes")
        time.sleep(1.5)


def _slim(card: dict) -> dict:
    out = {k: v for k, v in card.items() if k in KEEP}
    if "image_uris" in out:
        out["image_uris"] = {"normal": out["image_uris"].get("normal", "")}
    if "legalities" in out:
        out["legalities"] = {"commander": out["legalities"].get("commander")}
    if "prices" in out:
        out["prices"] = {"usd": out["prices"].get("usd")}
    if "all_parts" in out:
        out["all_parts"] = [
            {k: p.get(k) for k in ("object", "component", "name", "type_line")}
            for p in out["all_parts"]
        ]
    if "card_faces" in out:
        faces = []
        for face in out["card_faces"]:
            f = {k: v for k, v in face.items() if k in FACE_KEEP}
            if "image_uris" in f:
                f["image_uris"] = {"normal": f["image_uris"].get("normal", "")}
            faces.append(f)
        out["card_faces"] = faces
    return out


def _fixture_names() -> set[str]:
    names: set[str] = set(EDGE_CASES)
    for fname in REMOTE:
        if not fname.startswith("edhrec_"):
            continue
        with open(os.path.join(FIX, fname), encoding="utf-8") as fh:
            page = json.load(fh)
        jd = page["container"]["json_dict"]
        names.update(jd["card"].get("names") or [jd["card"]["name"]])
        for cl in jd.get("cardlists", []):
            names.update(cv["name"] for cv in cl.get("cardviews", []))
    with open(os.path.join(FIX, "archidekt_1727139.json"), encoding="utf-8") as fh:
        deck = json.load(fh)
    for c in deck["cards"]:
        names.add(c["card"]["oracleCard"]["name"])
    return names


def _best(prints: list[dict]) -> dict:
    """The printing the app displays (same ranking as bulk._build_card_index)."""
    return min(
        prints,
        key=lambda r: (
            bulk._printing_penalty(r),
            0 if r.get("highres_image") else 1,
            bulk._neg(r.get("released_at", "")),
        ),
    )


def _kept_printings(prints: list[dict]) -> list[dict]:
    """The cleanest printing plus, when different, the cheapest paper one."""
    keep = [_best(prints)]
    priced = [
        p
        for p in prints
        if bulk._is_playable_paper(p) and (p.get("prices") or {}).get("usd")
    ]
    if priced:
        cheapest = min(priced, key=lambda p: float(p["prices"]["usd"]))
        if cheapest is not keep[0]:
            keep.append(cheapest)
    return keep


def _cache_printings():
    """Yield every English, indexable printing in cache/ (raw, unslimmed)."""
    for raw in bulk._iter_jsonl(os.path.join(CACHE, "default-cards.jsonl.gz")):
        if raw.get("lang") != "en" or not raw.get("oracle_id"):
            continue
        if raw.get("layout") in bulk._EXCLUDED_LAYOUTS:
            continue  # the app never indexes these (art series share names)
        yield raw


def _write_gz_lines(path: str, lines: list[str]) -> None:
    with gzip.open(path, "wt", encoding="utf-8", compresslevel=9) as fh:
        fh.write("\n".join(lines) + "\n")


def build_bulk(
    out_dir: str = os.path.join(FIX, "bulk"),
    extra_per_color: int = 260,
    extra_random: int = 1800,
) -> None:
    os.makedirs(out_dir, exist_ok=True)
    wanted = _fixture_names()
    printings: dict[str, list[dict]] = {}
    for raw in _cache_printings():
        printings.setdefault(raw["oracle_id"], []).append(_slim(raw))

    by_name: dict[str, str] = {}
    for oid, prints in printings.items():
        name = prints[0]["name"]
        by_name.setdefault(name, oid)
        by_name.setdefault(name.split(" // ")[0], oid)

    chosen = {by_name[n] for n in wanted if n in by_name}
    missing = sorted(n for n in wanted if n not in by_name)

    legal = [
        oid
        for oid, prints in printings.items()
        if (prints[0].get("legalities") or {}).get("commander") == "legal"
        and prints[0].get("layout") not in bulk._EXCLUDED_LAYOUTS
    ]
    # most-played cards of each colour (and colourless), then a random tail
    for colour in ("W", "U", "B", "R", "G", ""):
        group = [
            oid
            for oid in legal
            if (colour in printings[oid][0].get("color_identity", []))
            or (not colour and not printings[oid][0].get("color_identity"))
        ]
        group.sort(key=lambda o: printings[o][0].get("edhrec_rank") or 10**9)
        chosen.update(group[:extra_per_color])
    rng = random.Random(1727139)
    chosen.update(rng.sample(sorted(set(legal) - chosen), extra_random))

    # one sticker sheet, and a card whose cleanest printing is unpriced
    stickers = [o for o, p in printings.items() if p[0].get("type_line") == "Stickers"]
    chosen.update(sorted(stickers)[:2])
    unpriced_cheap = None
    for oid in sorted(chosen):
        prints = printings[oid]
        best = _best(prints)
        paper = [p for p in prints if bulk._is_playable_paper(p)]
        if not (best.get("prices") or {}).get("usd") and any(
            (p.get("prices") or {}).get("usd") for p in paper
        ):
            unpriced_cheap = best["name"]
            break

    lines = []
    for oid in sorted(chosen):
        lines += [
            json.dumps(p, ensure_ascii=False) for p in _kept_printings(printings[oid])
        ]
    _write_gz_lines(os.path.join(out_dir, "default-cards.jsonl.gz"), lines)

    tag_lines = []
    for tag in bulk._iter_jsonl(os.path.join(CACHE, "oracle-tags.jsonl.gz")):
        tag["taggings"] = [
            {"oracle_id": t["oracle_id"]}
            for t in tag.get("taggings") or []
            if t.get("oracle_id") in chosen
        ]
        tag_lines.append(
            json.dumps({k: tag.get(k) for k in TAG_KEEP}, ensure_ascii=False)
        )
    _write_gz_lines(os.path.join(out_dir, "oracle-tags.jsonl.gz"), tag_lines)

    meta = json.load(open(os.path.join(CACHE, "bulk-meta.json"), encoding="utf-8"))
    with open(os.path.join(out_dir, "bulk-meta.json"), "w", encoding="utf-8") as fh:
        json.dump(
            {k: {"updated_at": v["updated_at"]} for k, v in meta.items()}, fh, indent=2
        )
    print(f"{len(chosen)} cards, {len(lines)} printings, {len(tag_lines)} tags")
    print(f"unpriced-display example: {unpriced_cheap}")
    print(f"fixture names not in bulk ({len(missing)}): {missing}")


def extend_bulk() -> None:
    """
    Add the cards of every EDHRec / Archidekt fixture not yet in the sample,
    keeping all existing records byte-for-byte in meaning (see module docstring).
    """
    out_dir = os.path.join(FIX, "bulk")
    cards_path = os.path.join(out_dir, "default-cards.jsonl.gz")
    tags_path = os.path.join(out_dir, "oracle-tags.jsonl.gz")
    existing = list(bulk._iter_jsonl(cards_path))
    have_oids = {r["oracle_id"] for r in existing}
    have_ids = {r["id"] for r in existing}
    have_names: set[str] = set()
    for r in existing:
        have_names.add(r["name"])
        have_names.add(r["name"].split(" // ")[0])
    missing = {n for n in _fixture_names() if n not in have_names}

    # One pass over the cache: printings of the missing names, and today's
    # values of the back-filled fields for the printings already recorded.
    printings: dict[str, list[dict]] = {}
    backfill: dict[str, dict] = {}
    for raw in _cache_printings():
        if raw["id"] in have_ids:
            backfill[raw["id"]] = {k: raw[k] for k in ("scryfall_uri",) if k in raw}
        name = raw.get("name", "")
        if name in missing or name.split(" // ")[0] in missing:
            if raw["oracle_id"] not in have_oids:
                printings.setdefault(raw["oracle_id"], []).append(_slim(raw))
    found = set()
    for prints in printings.values():
        found.add(prints[0]["name"])
        found.add(prints[0]["name"].split(" // ")[0])
    still_missing = sorted(missing - found)

    records = []
    filled = 0
    for r in existing:
        extra = {k: v for k, v in backfill.get(r["id"], {}).items() if k not in r}
        filled += bool(extra)
        records.append({**r, **extra})
    new_oids = set(printings)
    for oid in sorted(new_oids):
        records += _kept_printings(printings[oid])
    # Same order as a full build: by oracle id (existing records keep their
    # relative order, so ties in the pool sort exactly as before).
    records.sort(key=lambda r: r["oracle_id"])
    _write_gz_lines(
        cards_path, [json.dumps(r, ensure_ascii=False) for r in records]
    )

    # Tags: existing tags keep slug / parents / taggings; they gain today's
    # description and taggings for the new cards only. Tags created since the
    # sample was recorded are appended (with only new-card taggings), unless an
    # existing tag already names them as a parent (that would re-parent an
    # existing tag and move existing depths, so it is skipped).
    tags = list(bulk._iter_jsonl(tags_path))
    by_id = {t["id"]: t for t in tags}
    referenced = {p for t in tags for p in t.get("parent_ids") or []}
    added_tags = skipped_tags = new_taggings = 0
    for tag in bulk._iter_jsonl(os.path.join(CACHE, "oracle-tags.jsonl.gz")):
        new = [
            {"oracle_id": t["oracle_id"]}
            for t in tag.get("taggings") or []
            if t.get("oracle_id") in new_oids
        ]
        cur = by_id.get(tag.get("id"))
        if cur is not None:
            if "description" not in cur:
                cur["description"] = tag.get("description")
            cur["taggings"] = (cur.get("taggings") or []) + new
            new_taggings += len(new)
        elif tag.get("id") in referenced:
            skipped_tags += 1
        else:
            slim = {k: tag.get(k) for k in TAG_KEEP}
            slim["taggings"] = new
            tags.append(slim)
            added_tags += 1
            new_taggings += len(new)
    _write_gz_lines(tags_path, [json.dumps(t, ensure_ascii=False) for t in tags])

    print(f"{len(new_oids)} cards added ({len(records) - len(existing)} printings)")
    print(f"{filled} existing printings back-filled; {new_taggings} taggings added")
    print(f"{added_tags} tags added, {skipped_tags} skipped (would re-parent)")
    print(f"fixture names not in bulk ({len(still_missing)}): {still_missing}")


if __name__ == "__main__":
    os.makedirs(os.path.join(FIX, "bulk"), exist_ok=True)
    if sys.argv[1:2] == ["fetch"]:
        fetch(sys.argv[2:])
    elif sys.argv[1:] == ["extend"]:
        extend_bulk()
    elif sys.argv[1:2] == ["bulk"] and len(sys.argv) <= 3:
        build_bulk(*sys.argv[2:])
    else:
        sys.exit(__doc__)
