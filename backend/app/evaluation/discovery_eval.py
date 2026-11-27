"""
Category evaluation for discovery (no database, no network).

    python -m app.evaluation.discovery_eval [--out ../bench/results/discovery_eval.json]

For each suite in app/evaluation/discovery/*.json it measures:
  category accuracy        query -> category
  constraint P/R           (attribute, op, value, hard) triples from the user's own words
                           (use-case preferences such as 'daily running' -> cushioning are an
                           intended separate layer and not scored here)
  budget accuracy          max budget parsed
  quality-wish P/R         "durable", "comfortable", ...
  unit normalisation       quantity / money cases
  listing category         listing -> category (incl. "not this category")
  attribute extraction     per value: precision, recall, and WRONG values
                           (a stated value extracted incorrectly) separately
                           from missing ones, because wrong values are what
                           mislead users
  hard-filter status       match / partial / excluded confusion matrix
  matching                 pair outcome accuracy, same_product precision
  review themes            polarity accuracy; every quote must be an exact
                           substring at its offsets
  latency / memory         per-item timings, tracemalloc peak

Ground truth status is reported with the results: the bundled labels are
drafts written by the implementer and have NOT been independently verified.
"""
from __future__ import annotations

import argparse
import json
import statistics
import time
import tracemalloc
from decimal import Decimal
from pathlib import Path

DATA = Path(__file__).parent / "discovery"


def _norm_value(v):
    if isinstance(v, float):
        return round(v, 3)
    if isinstance(v, list):
        return tuple(sorted(_norm_value(x) for x in v))
    if isinstance(v, dict):
        return tuple(sorted((k, _norm_value(x)) for k, x in v.items()))
    return v


def _pr(tp: int, fp: int, fn: int) -> dict:
    p = tp / (tp + fp) if tp + fp else None
    r = tp / (tp + fn) if tp + fn else None
    return {"precision": round(p, 3) if p is not None else None, "recall": round(r, 3) if r is not None else None,
            "tp": tp, "fp": fp, "fn": fn}


def _raw_listing(item: dict):
    from app.discovery.connectors.base import RawListing, RawVariant
    return RawListing(
        source_product_id=item["id"], title=item["title"], url=f"https://eval.invalid/{item['id']}",
        description=item.get("description"), spec_table=item.get("spec_table", {}),
        variants=[RawVariant(f"{item['id']}-{i}", options=v["options"]) for i, v in enumerate(item.get("variants", []))],
        detail_fetched=bool(item.get("spec_table")),
    )


def evaluate_suite(path: Path) -> dict:
    from app.discovery import units
    from app.discovery.extraction import extract_listing
    from app.discovery.query import evaluate, interpret
    from app.discovery.categories import get_registry

    suite = json.loads(path.read_text(encoding="utf-8"))
    out: dict = {"suite": path.stem, "category": suite["category"], "ground_truth_status": suite["status"],
                 "verified_by": suite.get("verified_by")}

    # ---------------------------------------------------------- queries
    cat_ok, b_ok, timings = 0, 0, []
    c_tp = c_fp = c_fn = 0
    q_tp = q_fp = q_fn = 0
    errors = []
    parsed = []
    for q in suite["queries"]:
        t0 = time.perf_counter()
        sq = interpret(q["text"])
        timings.append((time.perf_counter() - t0) * 1000)
        parsed.append(sq)
        cat_ok += sq.category == q["category"]
        want_max = q.get("budget_max")
        got_max = float(sq.budget.max) if sq.budget and sq.budget.max is not None else None
        b_ok += (want_max is None and got_max is None) or (want_max is not None and got_max == float(want_max))
        expected = {(a, op, _norm_value(v), hard) for a, op, v, hard in q["constraints"]}
        predicted = {(c.attribute, c.op, _norm_value(c.value), c.hard) for c in sq.constraints if c.source == "query"}
        c_tp += len(expected & predicted)
        c_fp += len(predicted - expected)
        c_fn += len(expected - predicted)
        if expected != predicted:
            errors.append({"query": q["text"], "missing": sorted(map(str, expected - predicted)), "extra": sorted(map(str, predicted - expected))})
        qe, qp = set(q.get("qualities", [])), {w.key for w in sq.qualities}
        q_tp, q_fp, q_fn = q_tp + len(qe & qp), q_fp + len(qp - qe), q_fn + len(qe - qp)
    n = len(suite["queries"])
    out["queries"] = {"n": n, "category_accuracy": round(cat_ok / n, 3), "budget_accuracy": round(b_ok / n, 3),
                      "constraints": _pr(c_tp, c_fp, c_fn), "quality_wishes": _pr(q_tp, q_fp, q_fn),
                      "interpret_ms": {"mean": round(statistics.mean(timings), 2), "max": round(max(timings), 2)},
                      "errors": errors}

    # ---------------------------------------------------------- units
    u_ok = 0
    u_err = []
    for u in suite.get("units", []):
        if "money" in u:
            hits = units.find_money(u["text"])
            ok = bool(hits) and hits[0][0].amount == Decimal(str(u["money"]))
        else:
            qv = units.parse_quantity(u["text"], dimension=u["dimension"])
            ok = qv is not None and abs(qv.value - u["value"]) < 1e-6
        u_ok += ok
        if not ok:
            u_err.append(u["text"])
    out["units"] = {"n": len(suite.get("units", [])), "accuracy": round(u_ok / max(1, len(suite.get("units", []))), 3), "errors": u_err}

    # ---------------------------------------------------------- listings
    reg = get_registry()
    lc_ok = 0
    a_tp = a_fp = a_fn = wrong = 0
    unverified_extracted = 0
    ex_times = []
    attrs_by_id = {}
    a_err = []
    for item in suite["listings"]:
        t0 = time.perf_counter()
        ex = extract_listing(_raw_listing(item), suite["category"])
        ex_times.append((time.perf_counter() - t0) * 1000)
        attrs_by_id[item["id"]] = ex.attrs
        lc_ok += ex.category_key == item["expected_category"]
        expected = item["expected"]
        got = {k: v["v"] for k, v in ex.attrs.items()}
        unverified_extracted += sum(1 for v in ex.attrs.values() if not v.get("verified"))
        for k, v in expected.items():
            if k not in got:
                a_fn += 1
                a_err.append(f"{item['id']}: missing {k}")
            elif _norm_value(got[k]) == _norm_value(v):
                a_tp += 1
            else:
                wrong += 1
                a_fp += 1
                a_fn += 1
                a_err.append(f"{item['id']}: {k}={got[k]!r}, expected {v!r}")
        for k in got:
            if k not in expected:
                a_fp += 1
                a_err.append(f"{item['id']}: unexpected {k}={got[k]!r}")
    out["listings"] = {"n": len(suite["listings"]), "category_accuracy": round(lc_ok / len(suite["listings"]), 3),
                       "attributes": {**_pr(a_tp, a_fp, a_fn), "wrong_values": wrong, "unverified_values": unverified_extracted},
                       "extract_ms": {"mean": round(statistics.mean(ex_times), 2), "max": round(max(ex_times), 2)},
                       "errors": a_err}

    # ---------------------------------------------------------- hard filters
    statuses = ("match", "partial", "excluded")
    confusion = {e: {p: 0 for p in statuses} for e in statuses}
    f_err = []
    for f in suite.get("filters", []):
        sq = parsed[f["query"]]
        ev = evaluate([c for c in sq.constraints if c.hard], attrs_by_id[f["listing"]])
        confusion[f["expected"]][ev.status] += 1
        if ev.status != f["expected"]:
            f_err.append(f"q{f['query']} {f['listing']}: {ev.status}, expected {f['expected']}")
    total = sum(sum(r.values()) for r in confusion.values())
    pred_match = sum(confusion[e]["match"] for e in statuses)
    pred_excl = sum(confusion[e]["excluded"] for e in statuses)
    out["hard_filters"] = {
        "n": total, "accuracy": round(sum(confusion[s][s] for s in statuses) / total, 3) if total else None,
        "match_precision": round(confusion["match"]["match"] / pred_match, 3) if pred_match else None,
        "match_recall": round(confusion["match"]["match"] / sum(confusion["match"].values()), 3) if sum(confusion["match"].values()) else None,
        "excluded_precision": round(confusion["excluded"]["excluded"] / pred_excl, 3) if pred_excl else None,
        "confusion_expected_x_predicted": confusion, "errors": f_err,
    }

    # ---------------------------------------------------------- matching
    out["matching"] = _evaluate_matches(suite.get("matches", []), suite["category"])

    # ---------------------------------------------------------- reviews
    from app.discovery.reviews import _sentence_at, find_mentions, validate_quote
    spec = reg.get(suite["category"])
    themes = {t.key: t for t in spec.review_themes}
    r_ok = quotes_ok = quotes = 0
    r_err = []
    for r in suite.get("reviews", []):
        mentions = find_mentions(r["text"], themes[r["theme"]])
        pol = mentions[0][0] if mentions else None
        r_ok += pol == r["polarity"]
        if pol != r["polarity"]:
            r_err.append(f"{r['text']!r}: {pol}, expected {r['polarity']}")
        for _, s, e in mentions:
            qs, qe = _sentence_at(r["text"], s, e)
            quotes += 1
            quotes_ok += validate_quote(r["text"], r["text"][qs:qe], qs, qe)
    out["reviews"] = {"n": len(suite.get("reviews", [])), "polarity_accuracy": round(r_ok / max(1, len(suite.get("reviews", []))), 3),
                      "quotes_checked": quotes, "quote_attribution_correct": quotes_ok, "errors": r_err}
    return out


def _evaluate_matches(pairs: list[dict], category: str) -> dict:
    import uuid

    from app.discovery.matching import decide
    from app.models.discovery import Listing

    def listing(d):
        attrs = {k: {"v": v, "verified": True} for k, v in (d.get("attrs") or {}).items()}
        return Listing(id=uuid.uuid4(), title=d["title"], brand=d.get("brand"), category_key=category, attrs=attrs)

    def ids(d):
        return {"gtins": {d["gtin"]} if d.get("gtin") else set(), "mpn": (d.get("mpn") or "").lower() or None}

    from difflib import SequenceMatcher
    ok = same_pred = same_correct = 0
    errs = []
    for p in pairs:
        a, b = listing(p["a"]), listing(p["b"])
        # trigram similarity is computed by Postgres in production; the evaluator
        # approximates it in-process (SequenceMatcher ratio on lower-case titles).
        sim = SequenceMatcher(None, p["a"]["title"].lower(), p["b"]["title"].lower()).ratio()
        d = decide(a, b, ids(p["a"]), ids(p["b"]), sim)
        outcome = d.outcome if d else "unrelated"
        ok += outcome == p["expected"]
        if outcome == "same_product":
            same_pred += 1
            same_correct += p["expected"] == "same_product"
        if outcome != p["expected"]:
            errs.append(f"{p['a']['title']!r} vs {p['b']['title']!r}: {outcome}, expected {p['expected']}")
    return {"n": len(pairs), "accuracy": round(ok / len(pairs), 3) if pairs else None,
            "same_product_precision": round(same_correct / same_pred, 3) if same_pred else None, "errors": errs,
            "note": "title similarity approximated in-process (SequenceMatcher), not pg_trgm"}


def run(paths: list[Path]) -> dict:
    tracemalloc.start()
    t0 = time.perf_counter()
    suites = [evaluate_suite(p) for p in paths]
    elapsed = time.perf_counter() - t0
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    return {"suites": suites, "elapsed_s": round(elapsed, 3), "tracemalloc_peak_mb": round(peak / 2**20, 2),
            "ground_truth": "DRAFT: implementer-written labels, not independently verified. Treat numbers as a regression baseline, not as accuracy claims."}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out")
    args = ap.parse_args(argv)
    result = run(sorted(DATA.glob("*.json")))
    for s in result["suites"]:
        q, l, h, m, r = s["queries"], s["listings"], s["hard_filters"], s["matching"], s["reviews"]
        print(f"\n== {s['suite']} ({s['category']})")
        print(f"  queries   n={q['n']} category={q['category_accuracy']} budget={q['budget_accuracy']} "
              f"constraints P/R={q['constraints']['precision']}/{q['constraints']['recall']} qualities P/R={q['quality_wishes']['precision']}/{q['quality_wishes']['recall']}")
        print(f"  units     n={s['units']['n']} accuracy={s['units']['accuracy']}")
        print(f"  listings  n={l['n']} category={l['category_accuracy']} attributes P/R={l['attributes']['precision']}/{l['attributes']['recall']} wrong={l['attributes']['wrong_values']}")
        print(f"  filters   n={h['n']} accuracy={h['accuracy']} match P/R={h['match_precision']}/{h['match_recall']} excluded P={h['excluded_precision']}")
        print(f"  matching  n={m['n']} accuracy={m['accuracy']} same_product P={m['same_product_precision']}")
        print(f"  reviews   n={r['n']} polarity={r['polarity_accuracy']} quotes {r['quote_attribution_correct']}/{r['quotes_checked']}")
        for section in ("queries", "listings", "hard_filters", "matching", "reviews"):
            for e in s[section].get("errors", [])[:8]:
                print(f"    ! {section}: {e}")
    print(f"\nelapsed {result['elapsed_s']} s, tracemalloc peak {result['tracemalloc_peak_mb']} MB")
    print(result["ground_truth"])
    if args.out:
        Path(args.out).write_text(json.dumps(result, indent=2, default=str), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
