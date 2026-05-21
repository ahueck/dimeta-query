import sys
import threading
from importlib import resources
from typing import Any, Dict, List, Optional, cast

from lark import Lark, Transformer, exceptions

from .model import MDGenericTuple, MDNode, MDSpecializedNode

_COMMON_LLVM_TYPES = {
    "half",
    "float",
    "double",
    "fp128",
    "x86_fp80",
    "ppc_fp128",
    "ptr",
    "void",
    "label",
    "metadata",
    "null",
    "i1",
    "i8",
    "i16",
    "i32",
    "i64",
}


class MetadataParseError(Exception):
    """Raised when the input text fails to parse as valid LLVM metadata."""

    pass


class MetadataTransformer(Transformer[Any, Any]):
    def __init__(
        self, source_text: str, node_map: Optional[Dict[str, MDNode]] = None
    ) -> None:
        super().__init__()
        self.source_text = source_text
        self.node_map: Dict[str, MDNode] = node_map if node_map is not None else {}

    def _get_or_create_node(self, node_id: str) -> MDNode:
        if node_id not in self.node_map:
            self.node_map[node_id] = MDNode(node_id)
        return self.node_map[node_id]

    def node_id(self, children: List[Any]) -> MDNode:
        # Strips '!' if it was somehow included, but based on grammar
        # "!" (INT | IDENTIFIER), the child is just the INT or IDENTIFIER.
        return self._get_or_create_node(str(children[0]))

    def IDENTIFIER(self, token: Any) -> str:
        s = str(token)
        # Intern DWARF tags, DI nodes, and common LLVM types to save memory.
        # This branch order keeps common fast checks cheap.
        if s.startswith("DW_") or s.startswith("DI"):
            return sys.intern(s)
        if s[:1] == "i" and s[1:].isdigit():
            return sys.intern(s)
        if s in _COMMON_LLVM_TYPES:
            return sys.intern(s)
        return s

    # Streamlined literals via branch aliases
    def null(self, _: List[Any]) -> None:
        return None

    def true(self, _: List[Any]) -> bool:
        return True

    def false(self, _: List[Any]) -> bool:
        return False

    def operand_list(self, items: List[Any]) -> List[Any]:
        return list(items)

    def property_list(self, items: List[Any]) -> Dict[str, Any]:
        return dict(items)

    def property(self, children: List[Any]) -> tuple[str, Any]:
        key, value = children
        return (str(key), value)

    def typed_operand(self, children: List[Any]) -> Any:
        return children[1]

    def int_const(self, children: List[Any]) -> int:
        return int(children[0])

    def float_const(self, children: List[Any]) -> float:
        return float(children[0])

    def string_lit(self, children: List[Any]) -> str:
        # Tokens can be (ESCAPED_STRING,) or ("!", ESCAPED_STRING)
        # We only care about the ESCAPED_STRING token.
        s = str(children[-1])
        return s[1:-1] if s.startswith('"') and s.endswith('"') else s

    def flags(self, items: List[Any]) -> str:
        # items is a list of IDENTIFIER tokens
        return " | ".join(str(item) for item in items)

    def tuple(self, children: List[Any]) -> MDGenericTuple:
        ops = children[0] if children else []
        for op in ops:
            if isinstance(op, MDNode):
                op.ref_count += 1
        return MDGenericTuple(ops)

    def specialized_node(self, children: List[Any]) -> MDSpecializedNode:
        identifier = children[0]
        payload = children[1] if len(children) > 1 else None
        if isinstance(payload, dict):
            for val in payload.values():
                if isinstance(val, MDNode):
                    val.ref_count += 1
                elif isinstance(val, list):
                    for item in val:
                        if isinstance(item, MDNode):
                            item.ref_count += 1
        elif isinstance(payload, list):
            for item in payload:
                if isinstance(item, MDNode):
                    item.ref_count += 1

        node = MDSpecializedNode(str(identifier), payload)
        return node

    # Explicit branch handlers for metadata_def aliases
    def distinct_def(self, children: List[Any]) -> MDNode:
        node = cast(MDNode, children[0])
        payload = children[1]
        node._target = payload
        node.is_distinct = True
        node.raw_text = self.source_text
        return node

    def normal_def(self, children: List[Any]) -> MDNode:
        node = cast(MDNode, children[0])
        payload = children[1]
        node._target = payload
        node.is_distinct = False
        node.raw_text = self.source_text
        return node

    def metadata_defs(self, children: List[Any]) -> List[MDNode]:
        return [cast(MDNode, child) for child in children]


_GRAMMAR = resources.files(__package__).joinpath("grammar.lark").read_text()
_PARSER = Lark(
    _GRAMMAR,
    start=["metadata_def", "metadata_defs", "property_list", "operand_list"],
    parser="lalr",
    propagate_positions=False,
)

_TLS = threading.local()


def _get_inline_parser() -> tuple[MetadataTransformer, Lark]:
    transformer = getattr(_TLS, "transformer", None)
    parser = getattr(_TLS, "parser", None)
    if transformer is None or parser is None:
        transformer = MetadataTransformer("")
        parser = Lark(
            _GRAMMAR,
            start=["metadata_def", "metadata_defs", "property_list", "operand_list"],
            parser="lalr",
            propagate_positions=False,
            transformer=transformer,
        )
        _TLS.transformer = transformer
        _TLS.parser = parser
    return transformer, parser


def parse_metadata(line: str, node_map: Optional[Dict[str, MDNode]] = None) -> MDNode:
    """
    Parses a single metadata definition line and updates the node_map.
    Returns the resolved MDNode.
    """
    if node_map is None:
        node_map = {}
    try:
        transformer, parser = _get_inline_parser()
        transformer.source_text = line
        transformer.node_map = node_map
        return cast(MDNode, parser.parse(line, start="metadata_def"))
    except exceptions.LarkError as e:
        raise MetadataParseError(f"Failed to parse metadata: {e}") from e


def parse_metadata_chunk(
    lines: List[str], node_map: Optional[Dict[str, MDNode]] = None
) -> List[MDNode]:
    """
    Parses multiple metadata definition lines in one Lark invocation.
    Returns the resolved MDNode list in input order.
    """
    if not lines:
        return []
    if node_map is None:
        node_map = {}

    chunk_text = "\n".join(lines)
    try:
        transformer, parser = _get_inline_parser()
        transformer.source_text = ""
        transformer.node_map = node_map
        nodes = cast(List[MDNode], parser.parse(chunk_text, start="metadata_defs"))
    except exceptions.LarkError as e:
        raise MetadataParseError(f"Failed to parse metadata chunk: {e}") from e

    if len(nodes) != len(lines):
        raise MetadataParseError(
            "Failed to parse metadata chunk: parsed node count mismatch"
        )

    for node, line in zip(nodes, lines, strict=False):
        node.raw_text = line
    return nodes


def validate_graph(node_map: Dict[str, MDNode]) -> List[str]:
    """
    Checks for any MDNode instances that were referenced but never defined.
    Returns a list of unresolved node IDs.
    """
    unresolved = []
    for node_id, node in node_map.items():
        if node._target is None:
            unresolved.append(node_id)
    return unresolved
