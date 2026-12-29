"""Optional LLVM IR syntax-highlighting support for the TUI.

This module is imported by ``tui.py`` and isolates the tree-sitter LLVM
dependency. If ``tree-sitter-llvm`` (and therefore ``tree-sitter``) is not
available, or the bundled highlight query cannot be read, the loaders
return ``None`` and the TUI falls back to plain text everywhere.

The highlight query is read from ``llvm-highlights.scm`` shipped inside
this package. The file starts as a copy of the upstream
``tree_sitter_llvm`` query and is extended with additional captures for
LLVM debug-info metadata (see the file for details).

Two entry points are exposed:

* :func:`load_llvm_language_and_query` returns ``(Language, query_text)``
  for the Textual ``TextArea`` syntax highlighter, which compiles the
  query itself when ``language="llvm"`` is set on the widget.

* :func:`highlight_llvm_to_content` produces a Textual ``Content`` with
  pre-styled spans for *any* string of LLVM-ish text. This is used to
  highlight the results pane (``p``/``m`` output) and the diff view's
  per-line code, both of which take a ``Content`` rather than a live
  tree-sitter parse.
"""

from __future__ import annotations

import bisect
import logging
import sys
import warnings
from functools import lru_cache
from importlib.resources import files
from typing import TYPE_CHECKING

from textual.content import Content, Span

if TYPE_CHECKING:
    from tree_sitter import Language
    from tree_sitter import Query as TSQuery

logger = logging.getLogger(__name__)
_last_load_error: str | None = None


def get_llvm_highlight_error() -> str | None:
    """Return the diagnostic message from the last failed highlighter load."""
    return _last_load_error


class ByteToCharMap:
    """Efficient mapping from UTF-8 byte offsets to character offsets.

    Instead of a full lookup table, this stores only the locations of
    multi-byte characters and uses binary search to resolve offsets.
    This is O(M) memory (where M is number of multi-byte chars) and
    O(log M) lookup time.
    """

    def __init__(self, text: str):
        self._mb_chars: list[tuple[int, int, int]] = []
        curr_byte = 0
        for char_idx, ch in enumerate(text):
            if ord(ch) < 128:
                curr_byte += 1
            else:
                b_len = len(ch.encode("utf-8"))
                self._mb_chars.append((curr_byte, char_idx, b_len))
                curr_byte += b_len
        self._starts = [m[0] for m in self._mb_chars]

    def __getitem__(self, byte_offset: int) -> int:
        if not self._starts:
            return byte_offset
        # Find the latest multi-byte character starting at or before byte_offset
        idx = bisect.bisect_right(self._starts, byte_offset) - 1
        if idx == -1:
            return byte_offset
        b_start, c_idx, b_len = self._mb_chars[idx]
        if byte_offset < b_start + b_len:
            # Inside the multi-byte character
            return c_idx
        # After the multi-byte character; everything between here and the
        # next entry (if any) is single-byte ASCII.
        return c_idx + 1 + (byte_offset - (b_start + b_len))


@lru_cache(maxsize=1)
def load_llvm_language_and_query() -> tuple["Language", str] | None:
    """Return ``(Language, highlight_query)`` or ``None`` if unavailable.

    All failure modes (missing dependency, ABI mismatch, missing query
    file, broken binding) are caught and reported as ``None`` so the
    caller can degrade gracefully to a plain TextArea. The diagnostic
    reason is logged and exposed via :func:`get_llvm_highlight_error`.
    """
    global _last_load_error
    _last_load_error = None
    py_ver = f"{sys.version_info.major}.{sys.version_info.minor}"

    try:
        import tree_sitter_llvm
        from tree_sitter import Language
    except Exception as exc:
        _last_load_error = (
            f"LLVM highlighting unavailable: failed to import tree-sitter ({exc}). "
            f"If running a .pyz zipapp, ensure it matches Python {py_ver}."
        )
        logger.warning("%s", _last_load_error)
        return None

    try:
        scm = (files("dimeta_query") / "llvm-highlights.scm").read_text(
            encoding="utf-8"
        )
    except Exception as exc:
        _last_load_error = (
            "LLVM highlighting unavailable: "
            f"failed to read llvm-highlights.scm ({exc})."
        )
        logger.warning("%s", _last_load_error)
        return None

    try:
        # tree_sitter_llvm.language() returns a PyCapsule encoded as int,
        # which Language() accepts but emits a DeprecationWarning. The
        # package exposes no alternative entry point as of 1.1.0.
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            lang = Language(tree_sitter_llvm.language())
    except Exception as exc:
        _last_load_error = (
            f"LLVM highlighting unavailable: failed to initialize LLVM grammar ({exc})."
        )
        logger.warning("%s", _last_load_error)
        return None

    return lang, scm


# Mapping from tree-sitter capture names (as they appear in our extended
# llvm-highlights.scm) to Textual theme-variable styles. Variables resolve
# at render time so the highlights adapt to the active app theme.
#
# Palette intentionally mirrors textual.highlight.HighlightTheme.STYLES so
# diff-view output for LLVM looks consistent with Pygments output for
# other languages.
_CAPTURE_STYLES: dict[str, str] = {
    "type": "$text-primary",
    "type.builtin": "$text-primary bold",
    "keyword": "$text-accent",
    "keyword.function": "$text-accent",
    "keyword.operator": "$text-accent",
    "keyword.control": "$text-error",
    "keyword.control.return": "$text-error",
    "function": "$text-primary",
    "string": "$text-success",
    "cstring": "$text-success",
    "number": "$text-warning",
    "float": "$text-warning",
    "constant.numeric.integer": "$text-warning",
    "constant.numeric.float": "$text-warning",
    "constant.builtin": "bold $text-success 80%",
    "constant.builtin.boolean": "bold $text-success 80%",
    "comment": "$text 60%",
    "operator": "$text-secondary",
    "punctuation.bracket": "$text 80%",
    "punctuation.delimiter": "$text 80%",
    "variable": "$text-primary",
    "variable.parameter": "$text-primary",
    "label": "$text-warning",
    "constructor": "$text-accent",
    "tag": "$text-accent",
    "yaml.field": "$text-accent bold",
    # `error` and any unknown captures intentionally have no style so
    # they render in the base body style.
}


@lru_cache(maxsize=1)
def _get_cached_language_and_query() -> tuple["Language", "TSQuery"] | None:
    """Lazily load and compile the LLVM tree-sitter query, with caching."""
    loaded = load_llvm_language_and_query()
    if loaded is None:
        return None
    lang, query_src = loaded
    try:
        from tree_sitter import Query

        return lang, Query(lang, query_src)
    except Exception:
        return None


def highlight_llvm_to_content(text: str) -> Content:
    """Return a Textual ``Content`` with tree-sitter LLVM spans applied.

    If the LLVM grammar / query cannot be loaded, returns a plain
    ``Content`` wrapping the original text (no spans). Tree-sitter is
    error-tolerant, so feeding non-LLVM text (e.g. help messages, error
    strings, ASCII-tree decorated metadata) is safe — anything the
    parser can't classify simply yields no captures and renders plain.
    """
    if not text:
        return Content(text)

    cached = _get_cached_language_and_query()
    if cached is None:
        return Content(text)
    lang, query = cached

    try:
        from tree_sitter import Parser, QueryCursor
    except Exception:
        return Content(text)

    try:
        parser = Parser(lang)
        tree = parser.parse(text.encode("utf-8"))
        cursor = QueryCursor(query)
        captures = cursor.captures(tree.root_node)
    except Exception:
        return Content(text)

    # Textual ``Span`` indices are *character* offsets, but tree-sitter
    # reports *byte* offsets. For pure-ASCII text these coincide; for
    # text containing multi-byte UTF-8 sequences (e.g. the box-drawing
    # characters from format_ascii_tree's tree prefixes) we need a
    # byte->char translation table or every span downstream of the first
    # multibyte char is misaligned.
    b2c = None if text.isascii() else ByteToCharMap(text)

    spans: list[Span] = []
    for capture_name, nodes in captures.items():
        style = _CAPTURE_STYLES.get(capture_name)
        if style is None:
            continue
        for node in nodes:
            if b2c is None:
                start, end = node.start_byte, node.end_byte
            else:
                start, end = b2c[node.start_byte], b2c[node.end_byte]
            spans.append(Span(start, end, style))

    return Content(text, spans=spans)
