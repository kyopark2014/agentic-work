"""Expose the hyphenated ``llm-wiki/`` folder as importable package ``llm_wiki``."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

LLM_WIKI_DIR = Path(__file__).resolve().parent.parent / "llm-wiki"


def load_llm_wiki():
    if "llm_wiki" in sys.modules:
        return sys.modules["llm_wiki"]
    spec = importlib.util.spec_from_file_location(
        "llm_wiki",
        LLM_WIKI_DIR / "__init__.py",
        submodule_search_locations=[str(LLM_WIKI_DIR)],
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules["llm_wiki"] = module
    spec.loader.exec_module(module)
    return module
