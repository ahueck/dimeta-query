"""Textual-based TUI for dimeta-query.

The TUI is an alternative front-end to the same command set exposed by the
classic REPL in ``cli.py``. All actual command logic is delegated to the
existing ``_handle_*`` helpers in ``cli.py`` and their stdout output is
captured into the results pane.

This module is imported lazily by ``cli.main`` so that users without the
``[tui]`` extra installed can still use the project (``pip install
dimeta-query[tui]`` enables this module).
"""

from __future__ import annotations

import contextlib
import io
import os
import re
import tempfile
from collections import deque
from typing import Any, Callable, Deque, Dict, Iterable, List, Optional

from textual import events
from textual.app import App, ComposeResult, SystemCommand
from textual.binding import Binding
from textual.containers import VerticalScroll
from textual.content import Content
from textual.events import Click, MouseDown, MouseMove, MouseUp
from textual.screen import Screen
from textual.widget import Widget
from textual.widgets import Footer, Header, Input, TextArea
from textual_diff_view import DiffView

from . import cli as cli_module
from ._highlight import (
    get_llvm_highlight_error,
    highlight_llvm_to_content,
    load_llvm_language_and_query,
)
from .history import HistoryManager
from .ir import IRManager
from .version import __version__

# Commands that mutate IRManager state and therefore require a source-view refresh.
_MUTATING_COMMANDS = frozenset({"drop", "sweep", "undo", "redo"})

# Commands whose output is a metadata tree/list affected by the Types-only toggle.
_TREE_VIEW_COMMANDS = frozenset({"p", "m"})

# Regex for metadata (!1), variable (%var), or global (@global) references.
# Supports quoted identifiers as well.
_LLVM_REF_RE = re.compile(r"([!%@](?:\"[^\"]*\"|[a-zA-Z0-9._-]+))")

SOURCE_VIEW_BACKEND = "windowed-textarea"
WINDOWED_SOURCE_VIEW_LINES = 5000
WINDOWED_SOURCE_VIEW_MARGIN = 500


class LlvmDiffView(DiffView):
    """DiffView that highlights LLVM IR via our tree-sitter query.

    Falls back to upstream Pygments-based highlighting for other
    languages (none in practice since this widget is only used for
    ``.ll`` content, but the fallback keeps it well-behaved).
    """

    @classmethod
    def highlight(
        cls,
        code: str,
        path: str,
        language: str,
        ansi: bool = False,
        dark: bool = False,
    ) -> Content:
        if language == "llvm" or (path and path.endswith(".ll")):
            return highlight_llvm_to_content(code)
        return super().highlight(code, path, language, ansi=ansi, dark=dark)


class DraggableSplitter(Widget):
    """A 1-line horizontal splitter the user can drag to resize the pane above."""

    DEFAULT_CSS = """
    DraggableSplitter {
        height: 1;
        width: 100%;
        background: #2b2b2b;
        color: #888888;
        content-align: center middle;
    }
    DraggableSplitter:hover {
        background: #4a4a4a;
        color: #ffffff;
    }
    """

    def __init__(self, target_id: str) -> None:
        super().__init__()
        self.target_id = target_id
        self._dragging = False

    def render(self) -> str:
        return "═══════════════"

    def on_mouse_down(self, event: MouseDown) -> None:
        self.capture_mouse()
        self._dragging = True

    def on_mouse_up(self, event: MouseUp) -> None:
        self.release_mouse()
        self._dragging = False

    def on_mouse_move(self, event: MouseMove) -> None:
        if not self._dragging:
            return
        target_pane = self.app.query_one(f"#{self.target_id}")
        min_height = 2
        max_height = max(min_height, self.app.size.height - 11)
        new_height = event.screen_y - 1
        target_pane.styles.height = max(min_height, min(new_height, max_height))


class SourceTextArea(TextArea):
    """TextArea with a lightweight scroll callback hook for source panes."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.on_source_scroll: Optional[Callable[[], None]] = None
        self._source_scroll_callback_pending = False

    def watch_scroll_y(self, old_value: float, new_value: float) -> None:
        super().watch_scroll_y(old_value, new_value)
        if self.on_source_scroll is None or self._source_scroll_callback_pending:
            return

        self._source_scroll_callback_pending = True

        def _run_scroll_callback() -> None:
            self._source_scroll_callback_pending = False
            if self.on_source_scroll is not None:
                self.on_source_scroll()

        # Defer to the message loop to avoid mutating scroll state while
        # Textual's animator is iterating active animations.
        self.call_later(_run_scroll_callback)


class FullTextAreaSourceView:
    def __init__(self, text_area: TextArea) -> None:
        self.text_area = text_area

    def set_content(self, source_text: str, source_lines: List[str]) -> None:
        self.text_area.load_text(source_text)

    def get_target_document_location(self, event: Click) -> tuple[int, int]:
        row, col = self.text_area.get_target_document_location(event)
        return int(row), int(col)

    def get_cursor_location(self) -> tuple[int, int]:
        row, col = self.text_area.cursor_location
        return int(row), int(col)

    def get_scroll_offset(self) -> tuple[float, float]:
        offset = self.text_area.scroll_offset
        return offset.x, offset.y

    def restore_view(
        self, cursor: tuple[int, int], scroll: tuple[float, float]
    ) -> None:
        line_count = self.text_area.document.line_count
        if line_count > 0:
            row = min(cursor[0], line_count - 1)
            line_text = self.text_area.document.get_line(row)
            col = min(cursor[1], len(line_text))
            try:
                self.text_area.move_cursor((row, col))
            except Exception:
                pass
        try:
            self.text_area.scroll_to(x=scroll[0], y=scroll[1], animate=False)
        except Exception:
            pass

    def select_text(self, row: int, col: int, length: int) -> None:
        if self.text_area.document.line_count == 0:
            return
        row = max(0, min(row, self.text_area.document.line_count - 1))
        line_text = self.text_area.document.get_line(row)
        start_col = max(0, min(col, len(line_text)))
        end_col = max(start_col, min(start_col + max(0, length), len(line_text)))
        self.text_area.move_cursor((row, start_col))
        self.text_area.move_cursor((row, end_col), select=True, center=True)


class WindowedTextAreaSourceView:
    def __init__(
        self, text_area: TextArea, window_lines: int, margin_lines: int
    ) -> None:
        self.text_area = text_area
        self.window_lines = max(100, window_lines)
        self.margin_lines = max(1, margin_lines)
        self._lines: List[str] = []
        self._window_start = 0
        self._window_end = 0
        self._suppress_scroll_callback = False
        if isinstance(self.text_area, SourceTextArea):
            self.text_area.on_source_scroll = self.maybe_shift_window_for_scroll

    def _clamp_row(self, row: int) -> int:
        if not self._lines:
            return 0
        return max(0, min(row, len(self._lines) - 1))

    def _load_window_around(self, row: int) -> None:
        if not self._lines:
            self.text_area.load_text("")
            self._window_start = 0
            self._window_end = 0
            return

        row = self._clamp_row(row)
        half = self.window_lines // 2
        start = max(0, row - half)
        end = min(len(self._lines), start + self.window_lines)
        start = max(0, end - self.window_lines)

        self._load_window_start(start)

    def _load_window_start(
        self, start: int, preserve_global_scroll_y: Optional[int] = None
    ) -> None:
        if not self._lines:
            self._suppress_scroll_callback = True
            try:
                self.text_area.load_text("")
                self.text_area.line_number_start = 1
            finally:
                self._suppress_scroll_callback = False
            self._window_start = 0
            self._window_end = 0
            return

        start = max(0, min(start, max(0, len(self._lines) - self.window_lines)))
        end = min(len(self._lines), start + self.window_lines)
        start = max(0, end - self.window_lines)

        self._window_start = start
        self._window_end = end
        self._suppress_scroll_callback = True
        try:
            self.text_area.load_text("\n".join(self._lines[start:end]))
            self.text_area.line_number_start = self._window_start + 1
            if preserve_global_scroll_y is not None:
                local_y = max(0.0, float(preserve_global_scroll_y - self._window_start))
                local_y = min(local_y, float(self.text_area.max_scroll_y))
                self.text_area.scroll_to(y=local_y, animate=False)
        finally:
            self._suppress_scroll_callback = False

    def _ensure_row_loaded(self, row: int) -> None:
        if not self._lines:
            return
        row = self._clamp_row(row)
        if self._window_start <= row < self._window_end:
            return
        self._load_window_around(row)

    def _global_to_local(self, row: int, col: int) -> tuple[int, int]:
        return row - self._window_start, col

    def _local_to_global(self, row: int, col: int) -> tuple[int, int]:
        return row + self._window_start, col

    def set_content(self, source_text: str, source_lines: List[str]) -> None:
        self._lines = list(source_lines)
        self._load_window_around(0)

    def maybe_shift_window_for_scroll(self) -> None:
        if self._suppress_scroll_callback or not self._lines:
            return
        if len(self._lines) <= self.window_lines:
            return

        local_y = int(self.text_area.scroll_y)
        max_y = int(self.text_area.max_scroll_y)
        global_y = self._window_start + local_y
        shift = max(1, self.window_lines // 2)

        near_bottom = local_y >= max(0, max_y - self.margin_lines)
        near_top = local_y <= self.margin_lines

        if near_bottom and self._window_end < len(self._lines):
            new_start = min(
                len(self._lines) - self.window_lines, self._window_start + shift
            )
            if new_start != self._window_start:
                self._load_window_start(new_start, preserve_global_scroll_y=global_y)
        elif near_top and self._window_start > 0:
            new_start = max(0, self._window_start - shift)
            if new_start != self._window_start:
                self._load_window_start(new_start, preserve_global_scroll_y=global_y)

    def get_target_document_location(self, event: Click) -> tuple[int, int]:
        local_row, col = self.text_area.get_target_document_location(event)
        return self._local_to_global(local_row, col)

    def get_cursor_location(self) -> tuple[int, int]:
        local = self.text_area.cursor_location
        return self._local_to_global(local[0], local[1])

    def get_scroll_offset(self) -> tuple[float, float]:
        offset = self.text_area.scroll_offset
        return offset.x, self._window_start + offset.y

    def restore_view(
        self, cursor: tuple[int, int], scroll: tuple[float, float]
    ) -> None:
        row = self._clamp_row(cursor[0])
        self._ensure_row_loaded(row)
        local_row, local_col = self._global_to_local(row, cursor[1])
        local_row = max(
            0, min(local_row, max(0, self.text_area.document.line_count - 1))
        )
        line_text = self.text_area.document.get_line(local_row)
        local_col = max(0, min(local_col, len(line_text)))
        try:
            self.text_area.move_cursor((local_row, local_col))
        except Exception:
            pass
        try:
            desired_y = max(
                0.0,
                min(
                    scroll[1] - self._window_start,
                    float(self.text_area.document.line_count),
                ),
            )
            self.text_area.scroll_to(x=scroll[0], y=desired_y, animate=False)
        except Exception:
            pass

    def select_text(self, row: int, col: int, length: int) -> None:
        if not self._lines:
            return
        row = self._clamp_row(row)
        self._ensure_row_loaded(row)
        local_row, local_col = self._global_to_local(row, col)
        local_row = max(
            0, min(local_row, max(0, self.text_area.document.line_count - 1))
        )
        line_text = self.text_area.document.get_line(local_row)
        start_col = max(0, min(local_col, len(line_text)))
        end_col = max(start_col, min(start_col + max(0, length), len(line_text)))
        self.text_area.move_cursor((local_row, start_col))
        self.text_area.move_cursor((local_row, end_col), select=True, center=True)


class DimetaApp(App[None]):
    """Interactive Textual UI for exploring and mutating LLVM IR metadata."""

    TITLE = f"dimeta-query v{__version__}"

    CSS = """
    Screen {
        layout: vertical;
    }

    #source-view {
        height: 3fr;
        border: round #325b84;
    }

    #results-container {
        height: 1fr;
        min-height: 5;
        border: round #119283;
    }

    #results-view {
        height: 1fr;
        border: none;
        padding: 0;
    }

    /* Suppress the focus border on the read-only results view. */
    #results-view:focus {
        border: none;
    }

    #command-input {
        height: 3;
        min-height: 3;
        border: round #4a4a4a;
    }
    """

    BINDINGS = [
        Binding("ctrl+q", "quit", "Quit", show=True),
        Binding("ctrl+l", "clear_results", "Clear", show=True),
        Binding("ctrl+z", "undo", "Undo", show=True),
        Binding("ctrl+y", "redo", "Redo", show=True),
        Binding("ctrl+s", "save_inplace", "Save", show=True),
        Binding("ctrl+t", "enable_type_only", "Types: OFF", show=True),
        Binding("ctrl+t", "disable_type_only", "Types: ON", show=True),
        Binding("f1", "show_help", "Help", show=True),
        Binding("alt+z", "toggle_results_wrap", "Toggle results wrap", show=False),
        Binding("n", "source_search_next", "Next", show=False),
        Binding("N", "source_search_prev", "Prev", show=False),
        Binding("/", "start_source_search", "Search", show=False),
        Binding(":", "focus_command", "Command", show=False),
    ]

    def __init__(
        self,
        manager: IRManager,
        history: HistoryManager,
        sandbox_globals: Dict[str, Any],
        opened_file: str,
    ) -> None:
        super().__init__()
        self.manager = manager
        self.history = history
        self.sandbox_globals = sandbox_globals
        self.opened_file = opened_file

        # User-typed command history for Up/Down recall in the input.
        self._cmd_history: Deque[str] = deque(maxlen=200)
        self._cmd_history_idx: Optional[int] = None
        self._cmd_history_draft: str = ""

        # Temp files mounted into DiffView; cleaned up on next command/unmount.
        self._pending_temp_files: List[str] = []

        # TUI-only source search state.
        self._source_search_query: Optional[str] = None
        self._source_search_last_loc: Optional[tuple[int, int]] = None

        # Metadata tree view filter state (Full vs. Types-only).
        self._type_only: bool = False
        self._last_viewable_command: Optional[tuple[str, Dict[str, Any], str]] = None
        self._render_seq: int = 0
        self._results_wrap: bool = False

        self._source_text = self._render_source_text()
        self._source_lines = self._source_text.splitlines()
        self._source_view: FullTextAreaSourceView | WindowedTextAreaSourceView

    # ------------------------------------------------------------------
    # Compose / layout
    # ------------------------------------------------------------------
    def compose(self) -> ComposeResult:
        yield Header(show_clock=False)

        source_ta = self._make_llvm_textarea(
            self._source_text if SOURCE_VIEW_BACKEND == "full-textarea" else "",
            id="source-view",
            show_line_numbers=True,
            source_hook=True,
        )
        if SOURCE_VIEW_BACKEND == "windowed-textarea":
            self._source_view = WindowedTextAreaSourceView(
                source_ta,
                window_lines=WINDOWED_SOURCE_VIEW_LINES,
                margin_lines=WINDOWED_SOURCE_VIEW_MARGIN,
            )
            self._source_view.set_content(self._source_text, self._source_lines)
        else:
            self._source_view = FullTextAreaSourceView(source_ta)
        yield source_ta

        yield DraggableSplitter(target_id="source-view")

        with VerticalScroll(
            id="results-container",
            can_focus=False,
            can_focus_children=True,
        ):
            yield self._make_llvm_textarea(
                "Welcome to dimeta-query TUI. Press F1 for help, Ctrl+Q to quit.",
                id="results-view",
                show_line_numbers=False,
                show_cursor=True,
                can_focus=True,
                highlight_cursor_line=False,
                language=None,
                soft_wrap=self._results_wrap,
            )

        yield Input(
            placeholder="dimeta-query> ", id="command-input", select_on_focus=False
        )
        yield Footer()

    @staticmethod
    def _make_llvm_textarea(
        text: str,
        *,
        id: str,
        show_line_numbers: bool,
        show_cursor: bool = True,
        can_focus: bool = True,
        highlight_cursor_line: bool = True,
        language: Optional[str] = "llvm",
        source_hook: bool = False,
        soft_wrap: bool = True,
    ) -> TextArea:
        """Build a read-only TextArea with optional highlighting attached."""
        text_area_cls = SourceTextArea if source_hook else TextArea
        text_area = text_area_cls(
            text,
            read_only=True,
            show_line_numbers=show_line_numbers,
            show_cursor=show_cursor,
            highlight_cursor_line=highlight_cursor_line,
            soft_wrap=soft_wrap,
            id=id,
        )
        text_area.can_focus = can_focus

        # Always try to register the LLVM highlighter if available, so that
        # we can toggle it on later even if starting as plain text.
        llvm_registered = False
        llvm = load_llvm_language_and_query()
        if llvm is not None:
            lang, query = llvm
            try:
                text_area.register_language("llvm", lang, query)
                llvm_registered = True
            except Exception as exc:
                import logging

                logging.getLogger(__name__).warning(
                    "Failed to register LLVM language with TextArea: %s", exc
                )

        if language == "llvm":
            if llvm_registered:
                text_area.language = "llvm"
        elif language is not None:
            text_area.language = language

        return text_area

    def on_mount(self) -> None:
        self._refresh_subtitle()
        if SOURCE_VIEW_BACKEND == "full-textarea":
            self._source_view.set_content(self._source_text, self._source_lines)
        highlight_error = get_llvm_highlight_error()
        if highlight_error is not None:
            self.notify(
                highlight_error,
                title="LLVM highlighting disabled",
                severity="warning",
                timeout=8,
            )
        try:
            self.query_one("#command-input", Input).focus()
        except Exception:
            pass

    async def on_click(self, event: Click) -> None:
        """Jump to definition on left-click, or print metadata on right-click."""
        try:
            source_ta = self.query_one("#source-view", TextArea)
            results_ta = self.query_one("#results-view", TextArea)
        except Exception:
            return

        is_source_click = event.widget is source_ta or event.control is source_ta
        is_results_click = event.widget is results_ta or event.control is results_ta

        if not (is_source_click or is_results_click):
            return

        if event.button not in (1, 3):
            return

        if is_source_click:
            row, col = self._source_view.get_target_document_location(event)
            try:
                line = self._source_lines[row]
            except Exception:
                return
        else:
            # Results click: use the TextArea's own location logic.
            row, col = results_ta.get_target_document_location(event)
            try:
                line = results_ta.document.get_line(row)
            except Exception:
                return

        ref: Optional[str] = None
        for m in _LLVM_REF_RE.finditer(line):
            if m.start() <= col < m.end():
                ref = m.group()
                break

        if not ref:
            return

        if event.button == 1:
            # Left-click: Jump to definition in source view.
            # When clicking in results, we skip local scope search by passing row=-1.
            jump_row = row if is_source_click else -1
            if self._jump_to_definition(source_ta, ref, jump_row):
                source_ta.focus()
                event.stop()
            elif is_source_click:
                await self._show_text(f"No definition found for {ref}.", language=None)
        elif event.button == 3 and is_source_click:
            # Right-click: Print metadata details (only from source view).
            if ref.startswith("!"):
                await self._run_captured("p", self._default_flags(), ref)
                event.stop()

    def _jump_to_definition(self, ta: TextArea, ref: str, row: int) -> bool:
        """Find and jump to the definition of ref (!N, %var, or @global)."""
        lines = self._source_lines
        if not lines:
            return False

        # 1. Local search for % (arguments or assignments)
        if ref.startswith("%"):
            s = next(
                (
                    r
                    for r in range(row, -1, -1)
                    if lines[r].strip().startswith("define ")
                ),
                -1,
            )
            if s != -1:
                e = next(
                    (
                        r
                        for r in range(row, len(lines))
                        if lines[r].strip().startswith("}")
                    ),
                    len(lines) - 1,
                )
                line = lines[s]
                if ref in line:
                    col = line.find(ref)
                    self._source_view.select_text(s, col, len(ref))
                    return True

                def_pat = re.compile(rf"^\s*{re.escape(ref)}\s*=")
                for r in range(s + 1, e + 1):
                    if def_pat.search(lines[r]):
                        col = lines[r].find(ref)
                        if col != -1:
                            self._source_view.select_text(r, col, len(ref))
                            return True

        # 2. Global search fallback for %, or primary for !, @
        patterns = [
            re.compile(rf"^define\s+.*{re.escape(ref)}\s*\("),
            re.compile(rf"^{re.escape(ref)}\s*="),
            re.compile(rf"^declare\s+.*{re.escape(ref)}\s*\("),
        ]
        for pat in patterns:
            for r, line in enumerate(lines):
                if pat.search(line):
                    col = line.find(ref)
                    if col == -1:
                        col = 0
                    self._source_view.select_text(r, col, len(ref))
                    return True
        return False

    @staticmethod
    def _find_in_lines(
        lines: List[str],
        query: str,
        *,
        start_row: int,
        start_col: int,
        forward: bool,
    ) -> Optional[tuple[int, int]]:
        if not lines or not query:
            return None

        row_count = len(lines)
        start_row = max(0, min(start_row, row_count - 1))

        if forward:
            for r in range(start_row, row_count):
                col = start_col if r == start_row else 0
                idx = lines[r].find(query, max(0, col))
                if idx != -1:
                    return r, idx
            for r in range(0, start_row):
                idx = lines[r].find(query)
                if idx != -1:
                    return r, idx
            return None

        for r in range(start_row, -1, -1):
            if r == start_row:
                upto = len(lines[r]) if start_col >= len(lines[r]) else start_col + 1
                idx = lines[r].rfind(query, 0, max(0, upto))
            else:
                idx = lines[r].rfind(query)
            if idx != -1:
                return r, idx
        for r in range(row_count - 1, start_row, -1):
            idx = lines[r].rfind(query)
            if idx != -1:
                return r, idx
        return None

    def _refresh_subtitle(self) -> None:
        self.sub_title = (
            f"{os.path.basename(self.opened_file)} — {len(self.manager.node_map)} nodes"
        )

    def _render_source_text(self) -> str:
        """Build the source-view contents: IR lines + serialized metadata.

        Matches IRManager.save_file's serialization so the source view
        previews what `unparse` would write.
        """
        return self.manager.unparse()

    async def _refresh_source_view(self) -> None:
        """Reload source pane from manager state, preserving cursor/scroll."""
        self._source_search_query = None
        self._source_search_last_loc = None
        try:
            self.query_one("#source-view", TextArea)
        except Exception:
            return

        prev_cursor = self._source_view.get_cursor_location()
        prev_scroll = self._source_view.get_scroll_offset()

        self._source_text = self._render_source_text()
        self._source_lines = self._source_text.splitlines()
        self._source_view.set_content(self._source_text, self._source_lines)
        self._source_view.restore_view(prev_cursor, prev_scroll)

    # ------------------------------------------------------------------
    # Bindings & Actions
    # ------------------------------------------------------------------
    def get_system_commands(self, screen: Screen[Any]) -> Iterable[SystemCommand]:
        yield from super().get_system_commands(screen)
        state = "ON" if self._results_wrap else "OFF"
        yield SystemCommand(
            f"Toggle results word wrap ({state})",
            "Enable or disable soft word wrapping in the results pane (Alt+Z)",
            self.action_toggle_results_wrap,
        )

    def action_toggle_results_wrap(self) -> None:
        self._results_wrap = not self._results_wrap
        try:
            results_ta = self.query_one("#results-view", TextArea)
            results_ta.soft_wrap = self._results_wrap
        except Exception:
            pass
        state = "ON" if self._results_wrap else "OFF"
        self.notify(f"Results word wrap: {state}", timeout=2)

    def check_action(
        self, action: str, parameters: tuple[object, ...]
    ) -> Optional[bool]:
        if action == "enable_type_only":
            return not self._type_only
        if action == "disable_type_only":
            return self._type_only
        return True

    async def action_enable_type_only(self) -> None:
        await self.set_type_only(True)

    async def action_disable_type_only(self) -> None:
        await self.set_type_only(False)

    async def set_type_only(self, enabled: bool) -> None:
        if self._type_only == enabled:
            return
        self._type_only = enabled
        self.refresh_bindings()
        if self._last_viewable_command is not None:
            cmd, base_flags, payload = self._last_viewable_command
            await self._run_captured(cmd, dict(base_flags), payload)

    async def action_source_search_next(self) -> None:
        if self._source_search_query:
            await self._run_source_search(self._source_search_query, forward=True)

    async def action_source_search_prev(self) -> None:
        if self._source_search_query:
            await self._run_source_search(self._source_search_query, forward=False)

    async def action_start_source_search(self) -> None:
        input_widget = self.query_one("#command-input", Input)
        input_widget.value = "/"
        input_widget.focus()
        input_widget.cursor_position = 1

    async def action_focus_command(self) -> None:
        self.query_one("#command-input", Input).focus()

    async def action_quit(self) -> None:
        self._cleanup_temp_files()
        self.exit()

    async def action_clear_results(self) -> None:
        await self._clear_results()

    async def action_undo(self) -> None:
        await self._run_captured("undo", {}, "")

    async def action_redo(self) -> None:
        await self._run_captured("redo", {}, "")

    async def action_save_inplace(self) -> None:
        flags = self._default_flags()
        flags["overwrite"] = True
        await self._run_captured("unparse", flags, "")

    async def action_show_help(self) -> None:
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            cli_module.print_help()
        await self._show_text(buf.getvalue() or "(no help)", language=None)
        # Append TUI-only commands to the help output.
        ta = self.query_one("#results-view", TextArea)
        tui_help = (
            "\nTUI-only Commands:\n"
            "  /<text>          Search source pane\n"
            "  n                Jump to next match (when source is focused)\n"
            "  N                Jump to previous match (when source is focused)\n"
            "  :                Focus command input\n"
            "  Ctrl+T           Toggle Full / Types-only metadata tree view\n"
            "  Alt+Z            Toggle word wrap in the results pane (also in Ctrl+P)\n"
        )
        ta.load_text(ta.text + tui_help)
        ta.scroll_end(animate=False)

    # ------------------------------------------------------------------
    # Command history (Up/Down inside the Input)
    # ------------------------------------------------------------------
    def on_key(self, event: events.Key) -> None:
        try:
            input_widget = self.query_one("#command-input", Input)
        except Exception:
            return
        if not input_widget.has_focus:
            return

        if event.key == "up":
            if not self._cmd_history:
                return
            if self._cmd_history_idx is None:
                self._cmd_history_draft = input_widget.value
                self._cmd_history_idx = len(self._cmd_history) - 1
            elif self._cmd_history_idx > 0:
                self._cmd_history_idx -= 1
            input_widget.value = self._cmd_history[self._cmd_history_idx]
            input_widget.cursor_position = len(input_widget.value)
            event.stop()
        elif event.key == "down":
            if self._cmd_history_idx is None:
                return
            if self._cmd_history_idx < len(self._cmd_history) - 1:
                self._cmd_history_idx += 1
                input_widget.value = self._cmd_history[self._cmd_history_idx]
            else:
                self._cmd_history_idx = None
                input_widget.value = self._cmd_history_draft
            input_widget.cursor_position = len(input_widget.value)
            event.stop()

    # ------------------------------------------------------------------
    # Command dispatch
    # ------------------------------------------------------------------
    async def on_input_submitted(self, event: Input.Submitted) -> None:
        line = event.value.strip()
        event.input.value = ""
        self._cmd_history_idx = None
        self._cmd_history_draft = ""
        if not line:
            return

        if line.startswith("/"):
            self._cmd_history.append(line)
            await self._run_source_search(line[1:])
            return

        self._cmd_history.append(line)

        cmd, flags, payload = cli_module.parse_repl_line(line)

        if cmd in ("exit", "quit"):
            self._cleanup_temp_files()
            self.exit()
            return

        if cmd == "help":
            await self.action_show_help()
            return

        if cmd == "diff" and not payload:
            await self._run_inline_diff()
            return

        await self._run_captured(cmd, flags, payload)

    async def _run_source_search(self, query: str, forward: bool = True) -> None:
        """Find the needle in the source pane, selecting the match."""
        if not query:
            return

        try:
            ta = self.query_one("#source-view", TextArea)
        except Exception:
            return

        lines = self._source_lines
        if not lines:
            return

        if (
            query == self._source_search_query
            and self._source_search_last_loc is not None
        ):
            start_row, start_col = self._source_search_last_loc
            start_col = start_col + 1 if forward else start_col - 1
        else:
            start_row, start_col = self._source_view.get_cursor_location()

        match = self._find_in_lines(
            lines,
            query,
            start_row=start_row,
            start_col=start_col,
            forward=forward,
        )

        if match is None:
            await self._show_text(f'No match for "{query}".', language=None)
            self._source_search_query = None
            self._source_search_last_loc = None
            return

        row, col = match
        self._source_search_query = query
        self._source_search_last_loc = match
        self._source_view.select_text(row, col, len(query))

        await self._show_text(
            f'Found "{query}" at line {row + 1}, column {col}.',
            language=None,
        )
        # Shift focus to source for n/N navigation.
        ta.focus()

    async def _run_captured(
        self, cmd: str, flags: Dict[str, Any], payload: str
    ) -> None:
        """Dispatch a command through cli.dispatch_command, capturing stdout."""
        # Ensure missing flag keys exist so dispatch_command can index them.
        base_flags = {k: v for k, v in (flags or {}).items() if k != "type_only"}
        merged_flags = self._default_flags()
        merged_flags.update(base_flags)
        if cmd in _TREE_VIEW_COMMANDS:
            merged_flags["type_only"] = self._type_only

        self._render_seq += 1
        seq = self._render_seq

        def execute_task() -> tuple[bool, str]:
            buf = io.StringIO()
            try:
                with contextlib.redirect_stdout(buf):
                    recognized = cli_module.dispatch_command(
                        cmd,
                        merged_flags,
                        payload,
                        self.manager,
                        self.history,
                        self.sandbox_globals,
                        self.opened_file,
                    )
                    if not recognized:
                        print(f"Unknown command: '{cmd}'. Press F1 for help.")
            except Exception as e:
                print(f"Unexpected error: {e}", file=buf)
            return recognized, buf.getvalue()

        worker = self.run_worker(execute_task, thread=True)
        recognized, output = await worker.wait()

        if seq != self._render_seq:
            if cmd in _MUTATING_COMMANDS:
                self._refresh_subtitle()
                await self._refresh_source_view()
            return

        if not output:
            output = "(no output)"

        # Selectively disable highlighting for non-IR output (errors, status).
        language: Optional[str] = "llvm"
        if not recognized or any(
            output.startswith(p)
            for p in (
                "Error:",
                "Query Error:",
                "Execution Error:",
                "Success:",
                "Undone:",
                "Redone:",
            )
        ):
            language = None

        is_viewable = cmd in _TREE_VIEW_COMMANDS and language == "llvm"
        await self._show_text(
            output,
            language=language,
            keep_viewable_command=is_viewable,
        )
        if is_viewable:
            self._last_viewable_command = (cmd, base_flags, payload)

        self._refresh_subtitle()
        if cmd in _MUTATING_COMMANDS:
            await self._refresh_source_view()

    async def _run_inline_diff(self) -> None:
        """Render an inline diff of the on-disk file vs the in-memory graph."""
        self._cleanup_temp_files()

        opened_basename = os.path.basename(self.opened_file)
        opened_stem, _ = os.path.splitext(opened_basename)
        tmp_path: Optional[str] = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                delete=False,
                prefix=f"dimeta-query-tmp-{opened_stem}-",
                suffix=".ll",
                dir=tempfile.gettempdir(),
            ) as tmp:
                tmp_path = tmp.name

            self._pending_temp_files.append(tmp_path)
            self.manager.save_file(tmp_path, validate=False)

            with open(self.opened_file, "r") as f:
                code_original = f.read()
            with open(tmp_path, "r") as f:
                code_modified = f.read()
        except Exception as e:
            await self._show_text(f"Diff Error: {e}", language=None)
            return

        diff_widget = LlvmDiffView(
            path_original=self.opened_file,
            path_modified=tmp_path or "modified.ll",
            code_original=code_original,
            code_modified=code_modified,
            auto_split=True,
            annotations=True,
            wrap=True,
        )

        # Hide the persistent results TextArea and mount the diff widget
        # alongside it in the VerticalScroll. Calling _clear_results would
        # remove any previous DiffView; do that first.
        self._render_seq += 1
        self._last_viewable_command = None
        await self._remove_diff_widgets()
        result_text_area = self.query_one("#results-view", TextArea)
        result_text_area.display = False
        container = self.query_one("#results-container", VerticalScroll)
        await container.mount(diff_widget)

    # ------------------------------------------------------------------
    # Results pane helpers
    # ------------------------------------------------------------------
    async def _remove_diff_widgets(self) -> None:
        """Tear down any LlvmDiffView previously mounted in the results pane."""
        container = self.query_one("#results-container", VerticalScroll)
        for w in list(container.query(DiffView)):
            await w.remove()

    async def _clear_results(self) -> None:
        self._render_seq += 1
        self._last_viewable_command = None
        await self._remove_diff_widgets()
        result_text_area = self.query_one("#results-view", TextArea)
        result_text_area.display = True
        result_text_area.load_text("")
        result_text_area.scroll_home(animate=False)

    async def _show_text(
        self,
        text: str,
        language: Optional[str] = "llvm",
        *,
        keep_viewable_command: bool = False,
    ) -> None:
        if not keep_viewable_command:
            self._last_viewable_command = None
        await self._remove_diff_widgets()
        result_text_area = self.query_one("#results-view", TextArea)
        result_text_area.display = True
        result_text_area.language = language
        # Textual's TextArea applies tree-sitter LLVM highlighting via its
        # registered language; we just load the text.
        result_text_area.load_text(text)
        result_text_area.scroll_home(animate=False)

    # ------------------------------------------------------------------
    # Misc
    # ------------------------------------------------------------------
    @staticmethod
    def _default_flags() -> Dict[str, Any]:
        return {
            "verbose": False,
            "depth": -1,
            "force": False,
            "summary": False,
            "flat": False,
            "all": False,
            "reduce": False,
            "overwrite": False,
            "type_only": False,
        }

    def _cleanup_temp_files(self) -> None:
        for path in self._pending_temp_files:
            try:
                if os.path.exists(path):
                    os.remove(path)
            except OSError:
                pass
        self._pending_temp_files.clear()

    def on_unmount(self) -> None:
        self._cleanup_temp_files()


def run_tui(
    manager: IRManager,
    history: HistoryManager,
    sandbox_globals: Dict[str, Any],
    opened_file: str,
) -> None:
    """Launch the Textual TUI for the given pre-loaded IR state."""
    app = DimetaApp(manager, history, sandbox_globals, opened_file)
    app.run()
