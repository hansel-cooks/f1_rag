"""Vector stores: Qdrant over its REST API (plain httpx, no SDK) and an in-memory twin for tests.

Points are keyed by ``chunks.id``. The payload holds only what search filters need plus the
content hash; chunk text and citations are always read back from PostgreSQL.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime
from typing import Protocol

import httpx


@dataclass
class SearchFilter:
    kinds: list[str] | None = None
    season: int | None = None
    families: list[str] | None = None
    issue_ids: list[int] | None = None
    event_id: str | None = None
    driver_id: str | None = None
    include_synthetic: bool = False
    available_before: datetime | None = None  # as-of cutoff: published on or before


@dataclass
class Point:
    id: int
    vector: list[float]
    payload: dict[str, object] = field(default_factory=dict)


@dataclass
class ScoredPoint:
    id: int
    score: float
    payload: dict[str, object]


class VectorStoreError(RuntimeError):
    """The vector store is unreachable or rejected a request."""


class VectorStore(Protocol):
    collection: str

    def ensure(self, dim: int) -> None: ...
    def upsert(self, points: list[Point]) -> None: ...
    def delete(self, ids: list[int]) -> None: ...
    def hashes(self) -> dict[int, tuple[str, str]]: ...
    def payloads(self) -> dict[int, dict[str, object]]: ...
    def set_payload(self, id: int, payload: dict[str, object]) -> None: ...
    def count(self) -> int: ...
    def search(self, vector: list[float], limit: int, flt: SearchFilter) -> list[ScoredPoint]: ...
    def vectors(self, ids: list[int]) -> dict[int, list[float]]: ...


def collection_name(embedder_name: str) -> str:
    slug = "".join(c if c.isalnum() else "-" for c in embedder_name.lower()).strip("-")
    return f"rc_chunks__{slug}"


def _ts(dt: datetime) -> float:
    return dt.timestamp()


def matches(payload: dict[str, object], flt: SearchFilter) -> bool:
    """Reference semantics of SearchFilter (used by MemoryStore, mirrored by to_qdrant)."""
    if not flt.include_synthetic and payload.get("is_synthetic"):
        return False
    if flt.kinds and payload.get("kind") not in flt.kinds:
        return False
    if flt.season is not None and payload.get("season") != flt.season:
        return False
    if flt.families and payload.get("family") not in flt.families:
        return False
    if flt.issue_ids and payload.get("issue_id") not in flt.issue_ids:
        return False
    if flt.event_id and payload.get("event_id") != flt.event_id:
        return False
    if flt.driver_id and flt.driver_id not in (payload.get("driver_ids") or []):  # type: ignore[operator]
        return False
    if flt.available_before is not None:
        ts = payload.get("available_ts")
        if not isinstance(ts, int | float) or ts > _ts(flt.available_before):
            return False
    return True


def to_qdrant(flt: SearchFilter) -> dict[str, object]:
    must: list[dict[str, object]] = []
    if not flt.include_synthetic:
        must.append({"key": "is_synthetic", "match": {"value": False}})
    if flt.kinds:
        must.append({"key": "kind", "match": {"any": flt.kinds}})
    if flt.season is not None:
        must.append({"key": "season", "match": {"value": flt.season}})
    if flt.families:
        must.append({"key": "family", "match": {"any": flt.families}})
    if flt.issue_ids:
        must.append({"key": "issue_id", "match": {"any": flt.issue_ids}})
    if flt.event_id:
        must.append({"key": "event_id", "match": {"value": flt.event_id}})
    if flt.driver_id:
        must.append({"key": "driver_ids", "match": {"value": flt.driver_id}})
    if flt.available_before is not None:
        must.append({"key": "available_ts", "range": {"lte": _ts(flt.available_before)}})
    return {"must": must}


class MemoryStore:
    def __init__(self, collection: str = "memory") -> None:
        self.collection = collection
        self.points: dict[int, Point] = {}
        self.dim: int | None = None

    def ensure(self, dim: int) -> None:
        if self.dim is not None and self.dim != dim:
            raise VectorStoreError(f"collection has dim {self.dim}, embedder has {dim}")
        self.dim = dim

    def upsert(self, points: list[Point]) -> None:
        for p in points:
            self.points[p.id] = p

    def delete(self, ids: list[int]) -> None:
        for i in ids:
            self.points.pop(i, None)

    def hashes(self) -> dict[int, tuple[str, str]]:
        return {i: (str(p.payload.get("content_hash")), str(p.payload.get("payload_hash")))
                for i, p in self.points.items()}

    def payloads(self) -> dict[int, dict[str, object]]:
        return {i: dict(p.payload) for i, p in self.points.items()}

    def set_payload(self, id: int, payload: dict[str, object]) -> None:
        self.points[id].payload = dict(payload)

    def count(self) -> int:
        return len(self.points)

    def search(self, vector: list[float], limit: int, flt: SearchFilter) -> list[ScoredPoint]:
        scored = []
        for p in self.points.values():
            if matches(p.payload, flt):
                dot = sum(a * b for a, b in zip(vector, p.vector, strict=True))
                na = math.sqrt(sum(a * a for a in vector)) or 1.0
                nb = math.sqrt(sum(b * b for b in p.vector)) or 1.0
                scored.append(ScoredPoint(p.id, dot / (na * nb), p.payload))
        scored.sort(key=lambda s: (-s.score, s.id))
        return scored[:limit]

    def vectors(self, ids: list[int]) -> dict[int, list[float]]:
        return {i: list(self.points[i].vector) for i in ids if i in self.points}


_KEYWORD_FIELDS = ("kind", "family", "event_id", "driver_ids", "content_hash")
_INTEGER_FIELDS = ("season", "issue_id")


class QdrantStore:
    def __init__(self, url: str, collection: str, timeout: float = 10.0,
                 transport: httpx.BaseTransport | None = None) -> None:
        self.collection = collection
        self._http = httpx.Client(base_url=url.rstrip("/"), timeout=timeout, transport=transport)

    def close(self) -> None:
        self._http.close()

    def _req(self, method: str, path: str, json: object | None = None,
             ok404: bool = False) -> dict[str, object] | None:
        try:
            r = self._http.request(method, f"/collections/{self.collection}{path}", json=json)
        except httpx.HTTPError as e:
            raise VectorStoreError(f"qdrant unreachable: {type(e).__name__}") from e
        if ok404 and r.status_code == 404:
            return None
        if r.status_code >= 400:
            raise VectorStoreError(f"qdrant {method} {path or '/'} -> {r.status_code}: {r.text[:300]}")
        body: dict[str, object] = r.json()
        return body

    def ensure(self, dim: int) -> None:
        info = self._req("GET", "", ok404=True)
        if info is None:
            self._req("PUT", "", {"vectors": {"size": dim, "distance": "Cosine"}})
            for f in _KEYWORD_FIELDS:
                self._req("PUT", "/index?wait=true", {"field_name": f, "field_schema": "keyword"})
            for f in _INTEGER_FIELDS:
                self._req("PUT", "/index?wait=true", {"field_name": f, "field_schema": "integer"})
            self._req("PUT", "/index?wait=true", {"field_name": "is_synthetic",
                                                   "field_schema": "bool"})
            self._req("PUT", "/index?wait=true", {"field_name": "available_ts",
                                                   "field_schema": "float"})
            return
        size = info["result"]["config"]["params"]["vectors"]["size"]  # type: ignore[index, call-overload]
        if size != dim:
            raise VectorStoreError(f"collection {self.collection} has dim {size}, embedder has {dim}")

    def upsert(self, points: list[Point]) -> None:
        if points:
            self._req("PUT", "/points?wait=true", {"points": [
                {"id": p.id, "vector": p.vector, "payload": p.payload} for p in points]})

    def delete(self, ids: list[int]) -> None:
        if ids:
            self._req("POST", "/points/delete?wait=true", {"points": ids})

    def set_payload(self, id: int, payload: dict[str, object]) -> None:
        self._req("PUT", "/points/payload?wait=true", {"payload": payload, "points": [id]})

    def hashes(self) -> dict[int, tuple[str, str]]:
        return {i: (str(p.get("content_hash")), str(p.get("payload_hash")))
                for i, p in self._scroll(["content_hash", "payload_hash"]).items()}

    def payloads(self) -> dict[int, dict[str, object]]:
        return self._scroll(True)

    def _scroll(self, with_payload: object) -> dict[int, dict[str, object]]:
        out: dict[int, dict[str, object]] = {}
        offset: object = None
        while True:
            body: dict[str, object] = {"limit": 1000, "with_payload": with_payload,
                                       "with_vector": False}
            if offset is not None:
                body["offset"] = offset
            res = self._req("POST", "/points/scroll", body, ok404=True)
            if res is None:
                return out
            result = res["result"]
            for p in result["points"]:  # type: ignore[index]
                out[int(p["id"])] = dict(p.get("payload") or {})
            offset = result.get("next_page_offset")  # type: ignore[attr-defined]
            if offset is None:
                return out

    def count(self) -> int:
        res = self._req("POST", "/points/count", {"exact": True}, ok404=True)
        return 0 if res is None else int(res["result"]["count"])  # type: ignore[index, call-overload]

    def search(self, vector: list[float], limit: int, flt: SearchFilter) -> list[ScoredPoint]:
        res = self._req("POST", "/points/search", {"vector": vector, "limit": limit,
                                                   "filter": to_qdrant(flt), "with_payload": True},
                        ok404=True)
        if res is None:
            return []
        return [ScoredPoint(int(p["id"]), float(p["score"]), p.get("payload") or {})
                for p in res["result"]]  # type: ignore[attr-defined]

    def vectors(self, ids: list[int]) -> dict[int, list[float]]:
        if not ids:
            return {}
        res = self._req("POST", "/points", {"ids": ids, "with_vector": True, "with_payload": False},
                        ok404=True)
        if res is None:
            return {}
        return {int(p["id"]): [float(x) for x in p["vector"]]
                for p in res["result"] if p.get("vector")}  # type: ignore[attr-defined]
