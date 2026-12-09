"""Pluggable chunking strategies. Importing this package registers the built-ins."""

from chatvault.chunk import strategies  # noqa: F401  (registers built-in strategies)
from chatvault.chunk.base import (
    REGISTRY,
    Chunk,
    Piece,
    Strategy,
    estimate_tokens,
    get,
    register,
)

__all__ = ["REGISTRY", "Chunk", "Piece", "Strategy", "estimate_tokens", "get", "register"]
