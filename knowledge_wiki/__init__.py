"""Reusable Knowledge Wiki kit (docs/ → wiki/ markdown + distill + query)."""

from knowledge_wiki.backend import CallableBackend, StorageBackend, configure, get_backend
from knowledge_wiki import distill, service, wiki_query

__all__ = [
    "CallableBackend",
    "StorageBackend",
    "configure",
    "get_backend",
    "service",
    "distill",
    "wiki_query",
]

__version__ = "0.2.0"
