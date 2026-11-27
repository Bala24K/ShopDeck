"""
Listing -> attribute observations with provenance (deterministic rules).

Sources, most trusted first (Method in parentheses):
  variant options   (STRUCTURED)  "Size: M", "Color: Black" -> variant axes
  structured fields (STRUCTURED)  labelled API/feed fields
  spec table        (SPEC_TABLE)  labelled rows from the product page
  title             (TEXT)        "16GB DDR5", "RTX 4060", "100% Cotton"
  description       (TEXT, lower confidence)

Rules that keep guesses out:
  * every value goes through attributes.normalize() (units, bounds, enums)
  * in prose, a number is attributed only when an alias is next to it
    ("16GB RAM", "512GB SSD"); a bare "8GB" after "RTX 4060" (graphics
    memory) is not RAM. If two numbers claim one attribute, the closer one
    wins and the other is dropped. Plausibility bounds alone never assign a
    number from prose (they do in the user's own query, see query/parser)
  * an enum named twice with different values in one source is skipped
  * across sources, the most trusted method wins; equally trusted sources
    that disagree leave the value *unverified* and flagged as a conflict
  * the listing's category comes from its own text; the search's category
    is only used when the listing text doesn't contradict it (an excluded
    phrase such as "laptop bag" means the listing is not a laptop)

LLM extraction is not used: it is only to be enabled per attribute once it
measurably beats these rules on the labelled evaluation set (app/evaluation).
"""
from __future__ import annotations

import re

from app.discovery.attributes import InvalidValue, find_values, normalize, parse_composition
from app.discovery.categories import AttrType, CategorySpec, Method, Role, get_registry
from app.discovery.connectors.base import RawListing
from app.discovery.persistence import Extracted
from app.discovery import units

EXTRACTOR_ID = "rules-v1"
CONFIDENCE = {("structured", Method.STRUCTURED): 0.95, ("variant_options", Method.STRUCTURED): 0.95,
              ("spec_table", Method.SPEC_TABLE): 0.9, ("title", Method.TEXT): 0.75, ("description", Method.TEXT): 0.6}
GPU_MEMORY_CONTEXT = re.compile(r"(rtx|gtx|rx|arc|graphics|gpu|vram)\s*[\w ]{0,12}$")


def _find(phrase: str, text: str):
    return re.finditer(r"(?<![a-z0-9])" + re.escape(phrase.lower()) + r"(?![a-z0-9])", text)


def _label_match(label: str, spec) -> bool:
    lab = re.sub(r"[^a-z0-9 ]+", " ", label.lower()).strip()
    lab = re.sub(r"\s+", " ", lab)
    return any(lab == a or lab.rstrip("s") == a for a in (*spec.aliases, spec.label.lower(), spec.key.replace("_", " ")))


# ------------------------------------------------------------------ category

def listing_category(raw: RawListing, hint: str | None, registry=None) -> str | None:
    from app.discovery.query.parser import detect_category

    registry = registry or get_registry()
    text = " ".join(filter(None, [raw.title, raw.retailer_category, " ".join(raw.tags[:20])])).lower()
    detected, _, _, _ = detect_category(text, registry)
    hint_spec = registry.maybe(hint)
    if detected is not None and not detected.abstract:
        if hint_spec is None or detected.key == hint or detected.key.startswith(hint + ".") or hint.startswith(detected.key + "."):
            return detected.key
        return detected.key          # the listing is something else (e.g. a laptop bag in a laptop search)
    if hint_spec is None:
        return detected.key if detected else None
    if any(next(_find(ph, text), None) for ph in hint_spec.exclude):
        return None
    if detected is not None and detected.abstract and not hint.startswith(detected.key):
        return None
    return hint


# ------------------------------------------------------------------ observations

def _obs(spec, nv, raw_value, source, method, variant=None) -> dict:
    return {"attribute_key": spec.key, "raw_value": str(raw_value)[:500], "value": nv.value, "unit": nv.unit,
            "source": source, "method": method.name.lower(), "confidence": CONFIDENCE.get((source, method), 0.5),
            "verified": nv.verified, "variant_source_id": variant}


def _labelled(cat: CategorySpec, fields: dict, source: str, method: Method) -> list[dict]:
    out = []
    for label, value in fields.items():
        if value in (None, "", [], {}):
            continue
        matched = None
        for spec in cat.attributes:
            if not _label_match(str(label), spec):
                continue
            try:
                nv = normalize(spec, value, method=method)
            except InvalidValue:
                continue
            out.append(_obs(spec, nv, f"{label}: {value}", source, method))
            matched = spec
            break
        if matched is not None and matched.type is AttrType.TEXT:
            # A free-text row can also pin down a related enum ("Processor Name:
            # Core i5 1335U" -> cpu_family), if the label shares a word with it.
            words = set(re.findall(r"[a-z]+", str(label).lower()))
            for spec in cat.attributes:
                if spec.type is not AttrType.ENUM or spec is matched:
                    continue
                if not words & {w for a in spec.aliases for w in a.split()}:
                    continue
                try:
                    nv = normalize(spec, value, method=method)
                except InvalidValue:
                    continue
                out.append(_obs(spec, nv, f"{label}: {value}", source, method))
    return out


def _variants(cat: CategorySpec, raw: RawListing, ex: Extracted) -> list[dict]:
    out = []
    variant_specs = [a for a in cat.attributes if a.role is Role.VARIANT]
    for v in raw.variants:
        axes = {}
        for opt_name, opt_value in v.options.items():
            spec = next((a for a in variant_specs if _label_match(opt_name, a)), None)
            if spec is None:
                continue
            try:
                nv = normalize(spec, opt_value, method=Method.STRUCTURED)
            except InvalidValue:
                continue
            axes[spec.key] = nv.value
            out.append(_obs(spec, nv, f"{opt_name}: {opt_value}", "variant_options", Method.STRUCTURED, v.source_variant_id))
        if axes:
            ex.variant_axes[v.source_variant_id] = axes
    return out


def _prose(cat: CategorySpec, text: str, source: str, *, require_alias_for_enums: bool = False) -> list[dict]:
    if not text:
        return []
    low = re.sub(r"\s+", " ", text.lower())
    out: list[dict] = []
    for spec in cat.attributes:
        if spec.type is AttrType.COMPOSITION:
            if (comp := parse_composition(low)):
                m = re.search(r"\d{1,3}\s*%[^.;\n]{0,60}", low)
                out.append(_obs(spec, normalize(spec, comp, method=Method.TEXT), m.group(0) if m else low[:80], source, Method.TEXT))
        elif spec.type in (AttrType.ENUM, AttrType.MULTI_ENUM) and spec.role is not Role.VARIANT:
            hits = find_values(low, spec)
            if require_alias_for_enums:
                hits = [h for h in hits if any(re.search(r"(?<![a-z0-9])" + re.escape(a) + r"s?(?![a-z0-9])", low[max(0, h[1] - 25): h[2] + 25]) for a in spec.aliases)]
            values = sorted({v for v, _, _ in hits})
            if not values or (spec.type is AttrType.ENUM and len(values) > 1):
                continue
            nv = normalize(spec, values if spec.type is AttrType.MULTI_ENUM else values[0], method=Method.TEXT)
            out.append(_obs(spec, nv, ", ".join(low[s:e] for _, s, e in hits[:3]), source, Method.TEXT))
        elif spec.type is AttrType.BOOLEAN:
            for alias in sorted(spec.aliases, key=len, reverse=True):
                m = next(_find(alias, low), None)
                if not m:
                    continue
                if re.search(r"(?<![a-z])(no|without|not|non)\s*-?\s*$", low[max(0, m.start() - 10): m.start()]):
                    nv = normalize(spec, False, method=Method.TEXT)
                else:
                    nv = normalize(spec, True, method=Method.TEXT)
                out.append(_obs(spec, nv, low[max(0, m.start() - 10): m.end()], source, Method.TEXT))
                break
    out.extend(_prose_numbers(cat, low, source))
    return out


def _prose_numbers(cat: CategorySpec, low: str, source: str) -> list[dict]:
    from app.discovery.query.parser import _alias_distance

    by_dim: dict[str, list] = {}
    for spec in cat.attributes:
        if spec.type is AttrType.NUMBER and spec.dimension != "count":
            by_dim.setdefault(spec.dimension, []).append(spec)
    claims: dict[str, tuple[int, dict]] = {}
    for dim, specs in by_dim.items():
        pos = 0
        for q in units.find_quantities(low, dim):
            s = low.find(q.raw.lower(), pos)
            if s == -1:
                continue
            e = s + len(q.raw)
            pos = e
            ranked = sorted((d[0], spec.key, spec) for spec in specs
                            if (d := _alias_distance(low, s, e, spec.aliases + (spec.label.lower(),), window=14)) is not None)
            if dim == "data_size" and GPU_MEMORY_CONTEXT.search(low[max(0, s - 24): s]) and not (ranked and ranked[0][0] <= 3):
                continue  # "RTX 4060 8GB": graphics memory, unless an alias is right there ("16GB DDR5")
            if not ranked and len(specs) == 1:
                # Only one attribute of this dimension in the category (e.g.
                # 15.6" can only be the laptop's screen): no alias needed,
                # bounds still apply ("3.5GHz" is rejected as a refresh rate).
                ranked = [(99, specs[0].key, specs[0])]
            if not ranked or (len(ranked) > 1 and ranked[0][0] == ranked[1][0]):
                continue
            dist, _, spec = ranked[0]
            try:
                nv = normalize(spec, q.raw, method=Method.TEXT)
            except InvalidValue:
                continue
            prev = claims.get(spec.key)
            if prev is None or dist < prev[0]:
                claims[spec.key] = (dist, _obs(spec, nv, low[max(0, s - 10): e + 14].strip(), source, Method.TEXT))
    return [o for _, o in claims.values()]


def _derived(cat: CategorySpec, observations: list[dict]) -> list[dict]:
    """Values that follow logically from another observation, at the same
    trust level and labelled source="derived:<attribute>":
      composition {"cotton": 100} -> material ["cotton"]
    Nothing is derived the other way ("cotton" never implies 100%)."""
    out = []
    keys = {a.key: a for a in cat.attributes}
    if "composition" in keys and "material" in keys:
        for o in [o for o in observations if o["attribute_key"] == "composition"]:
            fibres = sorted(o["value"])
            try:
                nv = normalize(keys["material"], fibres, method=Method[o["method"].upper()])
            except InvalidValue:
                continue
            out.append({**_obs(keys["material"], nv, o["raw_value"], o["source"], Method[o["method"].upper()]),
                        "source": "derived:composition", "confidence": o["confidence"]})
    return out


# ------------------------------------------------------------------ merge

def summarize(observations: list[dict]) -> dict:
    """Best value per attribute: highest method, then confidence. Listing-level
    values that disagree at the same trust level are kept unverified and
    flagged. Variant observations summarise to the set of values offered."""
    summary: dict[str, dict] = {}
    variant_values: dict[str, list] = {}
    for o in observations:
        if o.get("variant_source_id"):
            vals = variant_values.setdefault(o["attribute_key"], [])
            if o["value"] not in vals:
                vals.append(o["value"])
    for key, vals in variant_values.items():
        try:
            vals = sorted(vals)
        except TypeError:
            pass
        summary[key] = {"v": vals, "verified": True, "m": "structured", "src": "variant_options", "c": 0.95, "variants": True}
    best: dict[str, list[dict]] = {}
    for o in observations:
        if o.get("variant_source_id") or o["attribute_key"] in summary:
            continue
        best.setdefault(o["attribute_key"], []).append(o)
    for key, obs in best.items():
        obs.sort(key=lambda o: (-Method[o["method"].upper()], -o["confidence"]))
        top = obs[0]
        same_level = [o for o in obs if o["method"] == top["method"]]
        conflict = any(o["value"] != top["value"] for o in same_level)
        summary[key] = {"v": top["value"], "u": top["unit"], "verified": bool(top["verified"] and not conflict),
                        "m": top["method"], "src": top["source"], "c": top["confidence"]}
        if conflict:
            summary[key]["conflict"] = sorted({str(o["value"]) for o in same_level})
    return summary


def extract_listing(raw: RawListing, category_hint: str | None, registry=None) -> Extracted:
    registry = registry or get_registry()
    key = listing_category(raw, category_hint, registry)
    ex = Extracted(category_key=key, extractor=EXTRACTOR_ID, identifiers=dict(raw.identifiers))
    cat = registry.maybe(key)
    if cat is None:
        ex.status = "basic"
        return ex
    ex.schema_version = cat.version
    observations = _variants(cat, raw, ex)
    observations += _labelled(cat, raw.structured, "structured", Method.STRUCTURED)
    observations += _labelled(cat, raw.spec_table, "spec_table", Method.SPEC_TABLE)
    observations += _prose(cat, raw.title, "title")
    observations += _prose(cat, raw.description or "", "description", require_alias_for_enums=True)
    observations += _derived(cat, observations)
    ex.observations = observations
    ex.attrs = summarize(observations)
    ex.status = "detailed" if raw.detail_fetched else "basic"
    return ex
