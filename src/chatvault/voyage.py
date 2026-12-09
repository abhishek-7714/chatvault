"""Voyage AI client: text -> vectors, and reranking, over plain HTTPS.

Standard library only. Works with keys from MongoDB Atlas (Model API Keys,
VOYAGE_API_URL=https://ai.mongodb.com/v1) or from dashboard.voyageai.com (the default URL).
"Too many requests" and server errors are retried with growing waits.
"""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from collections.abc import Callable

VOYAGE_PLATFORM_URL = "https://api.voyageai.com/v1"  # keys made on dashboard.voyageai.com
ATLAS_URL = "https://ai.mongodb.com/v1"  # keys made in Atlas > Model API Keys
DEFAULT_MODEL = "voyage-4"
DEFAULT_DIMENSIONS = 1024
MAX_TEXTS_PER_REQUEST = 1000
RETRY_STATUS = {429, 500, 502, 503, 504}

Vector = list[float]


class VoyageError(RuntimeError):
    pass


def api_key() -> str:
    key = os.environ.get("VOYAGE_API_KEY")
    if not key:
        raise VoyageError("VOYAGE_API_KEY is not set: run `chatvault init` (or put it in .env)")
    return key


def api_url() -> str:
    """Atlas-made and Voyage-made keys live in different accounts with different
    endpoints; VOYAGE_API_URL picks one (default: the Voyage platform)."""
    return os.environ.get("VOYAGE_API_URL", VOYAGE_PLATFORM_URL).rstrip("/")


def post(path: str, body: dict, key: str, *, retries: int = 6, timeout: float = 120,
         opener: Callable = urllib.request.urlopen, sleep: Callable = time.sleep) -> dict:
    """POST JSON, retrying rate limits and server errors with growing waits."""
    req = urllib.request.Request(
        f"{api_url()}{path}", data=json.dumps(body).encode(), method="POST",
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {key}"},
    )
    for attempt in range(retries + 1):
        try:
            with opener(req, timeout=timeout) as resp:
                return json.load(resp)
        except urllib.error.HTTPError as e:
            if e.code not in RETRY_STATUS or attempt == retries:
                detail = e.read().decode(errors="replace")[:300]
                raise VoyageError(f"Voyage {path} failed: HTTP {e.code}: {detail}") from None
            wait = float(e.headers.get("Retry-After") or min(60, 2 ** (attempt + 1)))
        except (TimeoutError, urllib.error.URLError) as e:
            if attempt == retries:
                raise VoyageError(f"Voyage {path} unreachable: {e}") from None
            wait = min(60, 2 ** (attempt + 1))
        sleep(wait)
    raise AssertionError("unreachable")


class VoyageEmbedder:
    """Callable ``texts -> vectors``, the same shape as the local embedders.

    ``input_type`` is "document" for chat pieces and "query" for questions: Voyage
    adds its own matching prompt for each, so no instruction text is needed.
    """

    def __init__(self, model: str = DEFAULT_MODEL, input_type: str = "document",
                 dimensions: int = DEFAULT_DIMENSIONS, key: str | None = None, **post_kwargs):
        self.model, self.input_type, self.dimensions = model, input_type, dimensions
        self.key = key or api_key()
        self.post_kwargs = post_kwargs
        self.tokens_used = 0

    def __call__(self, texts: list[str]) -> list[Vector]:
        if len(texts) > MAX_TEXTS_PER_REQUEST:
            raise ValueError(f"at most {MAX_TEXTS_PER_REQUEST} texts per request")
        data = post("/embeddings", {
            "input": texts, "model": self.model, "input_type": self.input_type,
            "output_dimension": self.dimensions, "truncation": True,
        }, self.key, **self.post_kwargs)
        rows = sorted(data.get("data") or [], key=lambda r: r["index"])
        if len(rows) != len(texts):
            raise VoyageError(f"Voyage returned {len(rows)} vectors for {len(texts)} texts")
        self.tokens_used += (data.get("usage") or {}).get("total_tokens", 0)
        return [r["embedding"] for r in rows]


DEFAULT_RERANKER = "rerank-2.5"


class VoyageReranker:
    """Callable ``(query, documents) -> scores`` in document order (higher = better match)."""

    def __init__(self, model: str = DEFAULT_RERANKER, key: str | None = None, **post_kwargs):
        self.model, self.key, self.post_kwargs = model, key or api_key(), post_kwargs
        self.tokens_used = 0

    def __call__(self, query: str, documents: list[str]) -> list[float]:
        if not documents:
            return []
        data = post("/rerank", {"query": query, "documents": documents, "model": self.model,
                                "truncation": True}, self.key, **self.post_kwargs)
        scores = [0.0] * len(documents)
        for row in data.get("data") or []:
            scores[row["index"]] = row["relevance_score"]
        self.tokens_used += (data.get("usage") or {}).get("total_tokens", 0)
        return scores
