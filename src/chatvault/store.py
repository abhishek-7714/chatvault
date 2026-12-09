"""MongoDB Atlas storage for chats and their pieces (with vectors).

Two collections:
  chats   one document per chat: title, source, dates, and a fingerprint of what was
          indexed (pieces + model + chunk method), used to skip unchanged chats.
  pieces  one document per piece: text, chat id, times, and the vector as compact
          float32 binary (4 bytes per number instead of ~13 for a BSON number list).
"""

from __future__ import annotations

import os
from collections.abc import Iterable, Sequence

from bson.binary import Binary, BinaryVectorDtype

VECTOR_INDEX = "pieces_vector"
DEFAULT_DB = "chatvault"


def to_binary(vector: Sequence[float]) -> Binary:
    return Binary.from_vector(list(vector), BinaryVectorDtype.FLOAT32)


def from_binary(value: Binary) -> list[float]:
    return list(value.as_vector().data)


def connect_db(uri: str | None = None, db_name: str | None = None, *, read_only: bool = False):
    from pymongo import MongoClient

    # searches prefer a read-only user when one is configured
    uri = uri or (read_only and os.environ.get("MONGODB_SEARCH_URI")) or os.environ.get("MONGODB_URI")
    if not uri:
        raise RuntimeError("MONGODB_URI is not set: run `chatvault init` (or put it in .env)")
    client = MongoClient(uri, appname="chatvault")
    return client[db_name or os.environ.get("MONGODB_DB", DEFAULT_DB)]


class MongoStore:
    """The few operations the ingestor needs, so tests can swap in a fake."""

    def __init__(self, db):
        self.chats, self.pieces = db["chats"], db["pieces"]

    def fingerprints(self, chat_ids: Iterable[str]) -> dict[str, str]:
        cursor = self.chats.find({"_id": {"$in": list(chat_ids)}}, {"fingerprint": 1})
        return {d["_id"]: d.get("fingerprint", "") for d in cursor}

    def replace_chat(self, chat: dict, pieces: list[dict]) -> None:
        """Swap a chat's pieces; the chat document (with its fingerprint) goes last,
        so a crash part-way leaves the old fingerprint and the chat is redone next run."""
        self.pieces.delete_many({"conversation_id": chat["_id"]})
        if pieces:
            self.pieces.insert_many(pieces, ordered=False)
        self.chats.replace_one({"_id": chat["_id"]}, chat, upsert=True)

    def ensure_indexes(self, dimensions: int) -> None:
        """A normal index for per-chat deletes, plus the Atlas vector search index."""
        from pymongo.operations import SearchIndexModel

        self.pieces.create_index("conversation_id")
        existing = {i["name"] for i in self.pieces.list_search_indexes()}
        if VECTOR_INDEX in existing:
            return
        self.pieces.create_search_index(SearchIndexModel(
            name=VECTOR_INDEX, type="vectorSearch",
            definition={"fields": [
                {"type": "vector", "path": "embedding", "numDimensions": dimensions,
                 "similarity": "cosine"},
                {"type": "filter", "path": "source"},
                {"type": "filter", "path": "strategy"},
            ]},
        ))
