from types import SimpleNamespace
from typing import Any

from .graph_manager import drop_node
from .matchers import (
    composite_type,
    has_child,
    has_element,
    has_flag,
    has_name,
    has_property,
    has_scope,
    has_type,
    local_variable,
    node,
)
from .model import MDGenericTuple, MDNode, MDSpecializedNode, UnresolvedProxyError
from .modifiers import demangle, fuzzy
from .parser import MetadataParseError, parse_metadata, validate_graph
from .query import BaseMatcher, MatchResult, evaluate_query
from .version import __version__


def _missing_run_tui(*_: Any, **__: Any) -> None:
    raise ImportError("Textual TUI dependencies are not installed")


tui: Any
try:
    from . import tui as tui
except Exception:
    tui = SimpleNamespace(run_tui=_missing_run_tui)

__all__ = [
    "__version__",
    "parse_metadata",
    "validate_graph",
    "MetadataParseError",
    "MDNode",
    "MDSpecializedNode",
    "MDGenericTuple",
    "UnresolvedProxyError",
    "drop_node",
    "MatchResult",
    "evaluate_query",
    "BaseMatcher",
    "node",
    "local_variable",
    "composite_type",
    "has_name",
    "has_flag",
    "has_type",
    "has_scope",
    "has_element",
    "has_child",
    "has_property",
    "fuzzy",
    "demangle",
    "tui",
]
