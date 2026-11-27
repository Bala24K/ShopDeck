"""
Discovery API.

  GET  /discover/categories, /discover/categories/{key}   category schemas for the UI
  POST /discover/interpret       natural language -> StructuredQuery (+ schema)
  POST /discover/validate        re-validate a user-edited StructuredQuery
  GET  /discover/retailers       configured sources, status, capabilities
  POST /discover/search          start a search (query text or edited structure)
  GET  /discover/search/{id}     session + ranked results (sort, paging)
  GET  /discover/search/{id}/events   SSE progress (Last-Event-ID resume)
  POST /discover/search/{id}/cancel
  GET  /discover/sessions        the user's research history
  GET/POST/DELETE /discover/shortlist
  GET  /discover/listings/{id}   one listing with price history and observations
  POST /discover/matches/{id}    correct a product-match decision (Phase 5)
  POST /discover/search/{id}/ask grounded answer about this session's results (RAG over listing documents)
"""
from __future__ import annotations

import asyncio
import json
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.events import _resolve_user_id
from app.database.session import SessionLocal, get_db
from app.discovery import service
from app.discovery.categories import get_registry
from app.discovery.connectors import registry as connector_registry
from app.discovery.connectors.base import RetailerConfig
from app.discovery.query import QueryValidationError, StructuredQuery, interpret, validate_structured
from app.discovery.query.assistant import assist, configured_assistant
from app.models.discovery import AttributeObservation, Listing, PriceObservation, ResearchSession, Retailer, ShortlistItem
from app.models.user import User
from app.security.auth import get_current_user_optional

router = APIRouter(prefix="/discover", tags=["discover"])


class InterpretRequest(BaseModel):
    query: str = Field(min_length=1, max_length=500)
    category: str | None = None


class SearchRequestBody(BaseModel):
    query: str | None = Field(default=None, max_length=500)
    structured: StructuredQuery | None = None
    category: str | None = None
    retailers: list[str] | None = Field(default=None, max_length=20)
    session_id: UUID | None = None


class ShortlistBody(BaseModel):
    listing_id: UUID
    session_id: UUID | None = None
    note: str | None = Field(default=None, max_length=1000)


def category_summary(key: str) -> dict:
    """What the UI needs to render editable requirement chips and comparison columns."""
    spec = get_registry().get(key)
    return {
        "key": spec.key, "label": spec.label, "version": spec.version, "parent": spec.parent,
        "comparison": list(spec.comparison),
        "attributes": [
            {"key": a.key, "label": a.label, "type": a.type.value, "dimension": a.dimension,
             "values": list(a.values), "hard_filterable": a.hard_filterable, "ranking": a.ranking,
             "role": a.role.value, "higher_is_better": a.higher_is_better, "min": a.minimum, "max": a.maximum}
            for a in spec.attributes
        ],
        "qualities": [{"key": q.key, "phrases": list(q.phrases)} for q in spec.qualities],
        "use_cases": [{"key": u.key, "phrases": list(u.phrases)} for u in spec.use_cases],
    }


@router.get("/categories")
def list_categories():
    return {"categories": [{"key": c.key, "label": c.label, "parent": c.parent, "abstract": c.abstract} for c in get_registry().all()]}


@router.get("/categories/{key}")
def get_category(key: str):
    if get_registry().maybe(key) is None:
        raise HTTPException(404, "unknown category")
    return category_summary(key)


def _interpret(text: str, category: str | None) -> StructuredQuery:
    if category and get_registry().maybe(category) is None:
        raise HTTPException(422, f"unknown category {category!r}")
    try:
        sq = interpret(text, category=category)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return assist(sq, configured_assistant())


@router.post("/interpret")
def interpret_query(body: InterpretRequest):
    sq = _interpret(body.query, body.category)
    return {"query": sq.model_dump(mode="json"), "category": category_summary(sq.category) if sq.category else None}


@router.post("/validate")
def validate_query(body: StructuredQuery):
    try:
        sq = validate_structured(body)
    except QueryValidationError as exc:
        raise HTTPException(422, {"errors": exc.errors}) from exc
    return {"query": sq.model_dump(mode="json")}


@router.get("/retailers")
def list_retailers(db: Session = Depends(get_db)):
    out = []
    types = connector_registry.connector_types()
    for row in db.execute(select(Retailer).order_by(Retailer.name)).scalars():
        caps = None
        if row.connector_type in types:
            try:
                connector = connector_registry.build(RetailerConfig.from_row(row))
                caps = connector.capabilities().to_dict()
                connector.close()
            except Exception:  # noqa: BLE001
                caps = None
        out.append({"key": row.key, "name": row.name, "connector": row.connector_type, "status": row.status,
                    "status_detail": row.status_detail, "region": row.region, "currency": row.currency,
                    "categories": row.categories, "capabilities": caps, "access_check": row.access_check,
                    "access_checked_at": row.access_checked_at.isoformat() + "Z" if row.access_checked_at else None})
    return {"retailers": out}


@router.post("/search", status_code=202)
def start_search(body: SearchRequestBody, db: Session = Depends(get_db), user: User = Depends(get_current_user_optional)):
    if body.structured is not None:
        try:
            sq = validate_structured(body.structured)
        except QueryValidationError as exc:
            raise HTTPException(422, {"errors": exc.errors}) from exc
    elif body.query:
        sq = _interpret(body.query, body.category)
    else:
        raise HTTPException(422, "query or structured is required")
    session = service.start_search(db, user_id=user.id, sq=sq, retailer_keys=body.retailers, session_id=body.session_id)
    return {"session_id": str(session.id), "query": sq.model_dump(mode="json"),
            "category": category_summary(sq.category) if sq.category else None}


def _own_session(db: Session, session_id: UUID, user_id: UUID) -> ResearchSession:
    s = db.get(ResearchSession, session_id)
    if s is None or s.user_id != user_id:
        raise HTTPException(404, "research session not found")
    return s


@router.get("/search/{session_id}")
def get_results(session_id: UUID, sort: str = Query("best"), limit: int = Query(60, ge=1, le=200), offset: int = Query(0, ge=0),
                matches_only: bool = Query(False), db: Session = Depends(get_db), user: User = Depends(get_current_user_optional)):
    s = _own_session(db, session_id, user.id)
    return service.results(db, s, sort=sort, limit=limit, offset=offset, include_partial=not matches_only)


@router.post("/search/{session_id}/cancel")
def cancel(session_id: UUID, db: Session = Depends(get_db), user: User = Depends(get_current_user_optional)):
    _own_session(db, session_id, user.id)
    return {"cancelled": service.cancel_search(session_id)}


def _sse(event: str, data, event_id: str | None = None) -> str:
    head = f"event: {event}\n" + (f"id: {event_id}\n" if event_id else "")
    return head + "data: " + json.dumps(data, default=str) + "\n\n"


@router.get("/search/{session_id}/events")
async def search_events(session_id: UUID, request: Request, access_token: str | None = Query(None)):
    """Replays and tails this search's events. Event ids are sequence numbers,
    so a reconnect with Last-Event-ID resumes without duplicates. If this
    process doesn't hold the search (another API process, or a restart), a
    single `snapshot` event with the persisted progress is sent and the
    stream ends; the client then polls GET /discover/search/{id}."""
    user_id = await run_in_threadpool(_resolve_user_id, access_token)

    def snapshot():
        with SessionLocal() as db:
            s = db.get(ResearchSession, session_id)
            if s is None or s.user_id != user_id:
                return None
            return service.serialize_session(s)

    snap = await run_in_threadpool(snapshot)
    if snap is None:
        raise HTTPException(404, "research session not found")
    try:
        seq = int(request.headers.get("last-event-id") or 0)
    except ValueError:
        seq = 0

    async def generate():
        nonlocal seq
        yield "retry: 3000\n\n"
        log_ = service.event_log(session_id)
        if log_ is None:
            yield _sse("snapshot", snap)
            return
        idle = 0
        while True:
            if await request.is_disconnected():
                return
            events = await run_in_threadpool(log_.wait_after, seq, 1.0)
            for e in events:
                seq = e["seq"]
                yield _sse(e["type"], e, str(seq))
                if e["type"] == "done":
                    return
            idle = 0 if events else idle + 1
            if idle and idle % 15 == 0:
                yield ": keep-alive\n\n"
            if idle > 120:
                return

    return StreamingResponse(generate(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


class AskBody(BaseModel):
    question: str = Field(min_length=2, max_length=2000)
    top_k: int = Field(6, ge=1, le=20)
    listing_ids: list[UUID] | None = Field(default=None, max_length=200,
                                           description="A subset of the session's results (default: all of them)")


@router.post("/search/{session_id}/ask")
def ask_about_results(session_id: UUID, body: AskBody, request: Request, db: Session = Depends(get_db),
                      user: User = Depends(get_current_user_optional)):
    """RAG over the knowledge documents generated from this session's
    listings (overview, specs with provenance, variants, description,
    reviews, review themes). Citations link back to the retailer's page."""
    from app.api.rag import rag_engine
    from app.rag.schemas import RAGQueryRequest

    s = _own_session(db, session_id, user.id)
    found = service.session_listing_ids(s)
    if body.listing_ids is not None:
        allowed = set(found)
        found = [i for i in body.listing_ids if i in allowed]
    if not found:
        raise HTTPException(409, "this search has no results to ask about yet")
    req = RAGQueryRequest(question=body.question, top_k=body.top_k, scope="research", listing_ids=found[:200])
    return rag_engine.ask(db, request=req, user=user, ip_address=request.client.host if request.client else None)


@router.get("/sessions")
def list_sessions(limit: int = Query(30, ge=1, le=100), db: Session = Depends(get_db), user: User = Depends(get_current_user_optional)):
    rows = db.execute(select(ResearchSession).where(ResearchSession.user_id == user.id)
                      .order_by(ResearchSession.updated_at.desc()).limit(limit)).scalars().all()
    return {"sessions": [service.serialize_session(s) for s in rows]}


@router.get("/shortlist")
def get_shortlist(db: Session = Depends(get_db), user: User = Depends(get_current_user_optional)):
    rows = db.execute(select(ShortlistItem, Listing).join(Listing, Listing.id == ShortlistItem.listing_id)
                      .where(ShortlistItem.user_id == user.id).order_by(ShortlistItem.created_at.desc())).all()
    retailers = {r.id: r for r in db.execute(select(Retailer)).scalars()}
    return {"items": [{"id": str(item.id), "note": item.note, "session_id": str(item.session_id) if item.session_id else None,
                       "listing": service.serialize_listing(listing, retailers)} for item, listing in rows]}


@router.post("/shortlist", status_code=201)
def add_to_shortlist(body: ShortlistBody, db: Session = Depends(get_db), user: User = Depends(get_current_user_optional)):
    if db.get(Listing, body.listing_id) is None:
        raise HTTPException(404, "listing not found")
    if body.session_id:
        _own_session(db, body.session_id, user.id)
    item = ShortlistItem(user_id=user.id, listing_id=body.listing_id, session_id=body.session_id, note=body.note)
    db.add(item)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "already shortlisted") from None
    return {"id": str(item.id)}


@router.delete("/shortlist/{listing_id}", status_code=204)
def remove_from_shortlist(listing_id: UUID, db: Session = Depends(get_db), user: User = Depends(get_current_user_optional)):
    item = db.execute(select(ShortlistItem).where(ShortlistItem.user_id == user.id, ShortlistItem.listing_id == listing_id)).scalar_one_or_none()
    if item is None:
        raise HTTPException(404, "not shortlisted")
    db.delete(item)
    db.commit()


class MatchCorrection(BaseModel):
    outcome: str = Field(pattern="^(same_product|variant|similar|unrelated)$")
    accept: bool = True


@router.get("/listings/{listing_id}/matches")
def listing_matches(listing_id: UUID, db: Session = Depends(get_db)):
    from sqlalchemy import or_
    from app.models.discovery import MatchDecision

    rows = db.execute(select(MatchDecision).where(or_(MatchDecision.left_listing_id == listing_id,
                                                      MatchDecision.right_listing_id == listing_id))
                      .order_by(MatchDecision.confidence.desc()).limit(50)).scalars().all()
    return {"matches": [{"id": str(m.id), "other_listing_id": str(m.right_listing_id if m.left_listing_id == listing_id else m.left_listing_id),
                         "outcome": m.outcome, "status": m.status, "confidence": m.confidence, "signals": m.signals,
                         "decided_by": "system" if m.decided_by.startswith("system:") else "person"} for m in rows]}


@router.post("/matches/{match_id}")
def correct_match(match_id: UUID, body: MatchCorrection, db: Session = Depends(get_db), user: User = Depends(get_current_user_optional)):
    from app.discovery.matching import correct
    from app.models.discovery import MatchDecision

    decision = db.get(MatchDecision, match_id)
    if decision is None:
        raise HTTPException(404, "match decision not found")
    correct(db, decision, outcome=body.outcome, accept=body.accept, user_id=user.id)
    db.commit()
    return {"id": str(decision.id), "outcome": decision.outcome, "status": decision.status}


@router.get("/listings/{listing_id}")
def get_listing(listing_id: UUID, db: Session = Depends(get_db)):
    l = db.get(Listing, listing_id)
    if l is None:
        raise HTTPException(404, "listing not found")
    retailers = {r.id: r for r in db.execute(select(Retailer)).scalars()}
    history = db.execute(select(PriceObservation).where(PriceObservation.listing_id == listing_id)
                         .order_by(PriceObservation.observed_at.desc()).limit(500)).scalars().all()
    observations = db.execute(select(AttributeObservation).where(AttributeObservation.listing_id == listing_id)
                              .order_by(AttributeObservation.attribute_key)).scalars().all()
    return {
        "listing": service.serialize_listing(l, retailers),
        "price_history": [{"observed_at": p.observed_at.isoformat() + "Z", "price": float(p.price) if p.price is not None else None,
                           "currency": p.currency, "availability": p.availability, "variant_id": str(p.variant_id) if p.variant_id else None,
                           "source": p.source} for p in history],
        "observations": [{"attribute": o.attribute_key, "raw": o.raw_value, "value": o.value, "unit": o.unit, "source": o.source,
                          "method": o.method, "confidence": o.confidence, "verified": o.verified, "extractor": o.extractor,
                          "observed_at": o.observed_at.isoformat() + "Z"} for o in observations],
    }
