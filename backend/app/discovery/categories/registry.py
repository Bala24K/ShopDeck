"""
Category registry: loads every definition, resolves inheritance, and
mirrors the resolved schemas into the `categories` table so rows can
reference a category key and record which schema version they were
validated against.

Resolution: a child's effective attributes / use cases / qualities / review
themes are its parent's (recursively) with the child's entries overriding by
key. The child's own version bumps whenever its resolved schema changes
(enforced by test: the stored hash of a version must not change).
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import replace
from datetime import datetime, timezone
from functools import lru_cache

from app.discovery.categories.schema import AttributeSpec, CategorySpec, RankingProfile


def _merge(parent: tuple, own: tuple) -> tuple:
    by_key = {x.key: x for x in parent}
    for x in own:
        by_key[x.key] = x
    return tuple(by_key.values())


class CategoryRegistry:
    def __init__(self, specs: list[CategorySpec]):
        raw = {}
        for s in specs:
            if s.key in raw:
                raise ValueError(f"duplicate category {s.key}")
            raw[s.key] = s
        for s in raw.values():
            if s.parent and s.parent not in raw:
                raise ValueError(f"{s.key}: unknown parent {s.parent}")
        self._raw = raw
        self._resolved: dict[str, CategorySpec] = {}
        for key in raw:
            self._resolve(key, ())

    def _resolve(self, key: str, seen: tuple) -> CategorySpec:
        if key in self._resolved:
            return self._resolved[key]
        if key in seen:
            raise ValueError(f"category cycle through {key}")
        spec = self._raw[key]
        if spec.parent:
            p = self._resolve(spec.parent, seen + (key,))
            spec = replace(
                spec,
                attributes=_merge(p.attributes, spec.attributes),
                use_cases=_merge(p.use_cases, spec.use_cases),
                qualities=_merge(p.qualities, spec.qualities),
                review_themes=_merge(p.review_themes, spec.review_themes),
                ranking=spec.ranking or p.ranking,
                comparison=spec.comparison or p.comparison,
            )
        spec = replace(spec, ranking=spec.ranking or RankingProfile())
        keys = [a.key for a in spec.attributes]
        unknown = [c for c in spec.comparison if c not in keys]
        if unknown:
            raise ValueError(f"{key}: comparison lists unknown attributes {unknown}")
        for q in spec.qualities:
            themes = {t.key for t in spec.review_themes}
            if missing := [t for t in q.review_themes if t not in themes]:
                raise ValueError(f"{key}: quality {q.key} references unknown themes {missing}")
        self._resolved[key] = spec
        return spec

    # ------------------------------------------------------------ lookup
    def get(self, key: str) -> CategorySpec:
        try:
            return self._resolved[key]
        except KeyError:
            raise KeyError(f"unknown category {key!r}") from None

    def maybe(self, key: str | None) -> CategorySpec | None:
        return self._resolved.get(key) if key else None

    def all(self) -> list[CategorySpec]:
        return list(self._resolved.values())

    def leaves(self) -> list[CategorySpec]:
        return [c for c in self._resolved.values() if not c.abstract]

    def children(self, key: str) -> list[CategorySpec]:
        return [c for c in self._resolved.values() if c.parent == key]

    def attribute(self, category_key: str, attribute_key: str) -> AttributeSpec | None:
        return next((a for a in self.get(category_key).attributes if a.key == attribute_key), None)

    @staticmethod
    def schema_hash(spec: CategorySpec) -> str:
        return hashlib.sha256(json.dumps(spec.to_dict(), sort_keys=True, default=str).encode()).hexdigest()


@lru_cache(maxsize=1)
def get_registry() -> CategoryRegistry:
    from app.discovery.categories.defs import ALL_CATEGORIES
    return CategoryRegistry(ALL_CATEGORIES)


def sync_categories(db, registry: CategoryRegistry | None = None) -> int:
    """Upsert every resolved category into the `categories` table. A stored
    (key, version) whose hash differs from the code means a definition was
    edited without bumping its version: refuse rather than silently
    reinterpret data validated under the old schema."""
    from sqlalchemy import select
    from sqlalchemy.dialects.postgresql import insert

    from app.models.discovery import Category

    registry = registry or get_registry()
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    existing = {c.key: c for c in db.execute(select(Category)).scalars()}
    changed = 0
    for spec in registry.all():
        h = registry.schema_hash(spec)
        row = existing.get(spec.key)
        if row is not None and row.version == spec.version and row.schema_hash != h:
            raise ValueError(
                f"category {spec.key} v{spec.version} changed without a version bump "
                f"(stored {row.schema_hash[:12]}, code {h[:12]})"
            )
        if row is not None and row.version > spec.version:
            raise ValueError(f"category {spec.key}: code version {spec.version} is older than stored {row.version}")
        if row is None or row.schema_hash != h:
            db.execute(
                insert(Category)
                .values(key=spec.key, parent_key=spec.parent, label=spec.label, version=spec.version,
                        schema_hash=h, schema=spec.to_dict(), updated_at=now)
                .on_conflict_do_update(
                    index_elements=["key"],
                    set_={"parent_key": spec.parent, "label": spec.label, "version": spec.version,
                          "schema_hash": h, "schema": spec.to_dict(), "updated_at": now},
                )
            )
            changed += 1
    db.commit()
    return changed
