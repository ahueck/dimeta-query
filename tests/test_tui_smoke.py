"""Smoke tests for the Textual TUI front-end.

These tests are skipped automatically if the optional ``[tui]`` extra is
not installed (e.g. CI runs without it). They use Textual's ``Pilot``
harness via ``App.run_test()`` to drive the app without a real terminal.
"""

from __future__ import annotations

import pytest

pytest.importorskip("textual")
pytest.importorskip("textual_diff_view")

import dimeta_query.tui as tui_module  # noqa: E402
from dimeta_query.cli import setup_sandbox_globals  # noqa: E402
from dimeta_query.history import HistoryManager  # noqa: E402
from dimeta_query.ir import IRManager  # noqa: E402
from dimeta_query.tui import DimetaApp  # noqa: E402

SAMPLE_IR = (
    "define i32 @main() {\n"
    "entry:\n"
    "  ret i32 0\n"
    "}\n"
    '!1 = !DIBasicType(name: "int", size: 32, encoding: DW_ATE_signed)\n'
    '!2 = !DIFile(filename: "test.c", directory: "/tmp")\n'
)


def _build_app(tmp_path) -> tuple[DimetaApp, str]:
    ll_file = tmp_path / "smoke.ll"
    ll_file.write_text(SAMPLE_IR)
    manager = IRManager()
    manager.parse_file(str(ll_file))
    history = HistoryManager()
    sandbox = setup_sandbox_globals()
    app = DimetaApp(manager, history, sandbox, str(ll_file))
    return app, str(ll_file)


async def _submit(pilot, text: str) -> None:
    """Type a command into the input field and press Enter."""
    from textual.widgets import Input

    input_widget = pilot.app.query_one("#command-input", Input)
    input_widget.value = text
    input_widget.focus()
    await pilot.press("enter")
    await pilot.pause()


def _results_text(app: DimetaApp) -> str:
    """Return the text currently displayed in the results TextArea."""
    from textual.widgets import TextArea

    ta = app.query_one("#results-view", TextArea)
    return ta.text


@pytest.mark.asyncio
async def test_tui_mounts(tmp_path):
    app, _ = _build_app(tmp_path)
    async with app.run_test() as pilot:
        await pilot.pause()
        # Source pane mounted with the (non-metadata) IR lines.
        from textual.widgets import TextArea

        ta = app.query_one("#source-view", TextArea)
        assert "define i32 @main" in ta.text
        # Subtitle reflects node count.
        assert "2 nodes" in app.sub_title


@pytest.mark.asyncio
async def test_tui_match_command(tmp_path):
    app, _ = _build_app(tmp_path)
    async with app.run_test() as pilot:
        await pilot.pause()
        await _submit(pilot, 'm basic_type(has_name("int"))')
        text = _results_text(app)
        assert "Total matches: 1" in text


@pytest.mark.asyncio
async def test_tui_help_command(tmp_path):
    app, _ = _build_app(tmp_path)
    async with app.run_test() as pilot:
        await pilot.pause()
        await _submit(pilot, "help")
        text = _results_text(app)
        assert "Available Commands" in text


@pytest.mark.asyncio
async def test_tui_drop_then_undo(tmp_path):
    app, _ = _build_app(tmp_path)
    async with app.run_test() as pilot:
        await pilot.pause()
        assert len(app.manager.node_map) == 2

        await _submit(pilot, "drop !1")
        assert "1" not in app.manager.node_map
        assert len(app.manager.node_map) == 1

        await _submit(pilot, "undo")
        assert "1" in app.manager.node_map
        assert len(app.manager.node_map) == 2


@pytest.mark.asyncio
async def test_tui_inline_diff_mounts_widget(tmp_path):
    from textual_diff_view import DiffView

    app, _ = _build_app(tmp_path)
    async with app.run_test() as pilot:
        await pilot.pause()
        # Mutate so the diff is non-trivial.
        await _submit(pilot, "drop !2")
        await _submit(pilot, "diff")
        from textual.containers import VerticalScroll

        container = app.query_one("#results-container", VerticalScroll)
        assert len(container.query(DiffView)) == 1


@pytest.mark.asyncio
async def test_tui_source_view_shows_and_refreshes_metadata(tmp_path):
    from textual.widgets import TextArea

    app, _ = _build_app(tmp_path)
    async with app.run_test() as pilot:
        await pilot.pause()
        ta = app.query_one("#source-view", TextArea)

        # Startup: both IR body and metadata definitions visible.
        assert "define i32 @main" in ta.text
        assert "!DIBasicType" in ta.text
        assert "!DIFile" in ta.text

        # Drop the DIBasicType node; it should disappear from the source view.
        await _submit(pilot, "drop !1")
        assert "!DIBasicType" not in ta.text
        assert "!DIFile" in ta.text
        assert "define i32 @main" in ta.text

        # Undo restores it.
        await _submit(pilot, "undo")
        assert "!DIBasicType" in ta.text


@pytest.mark.asyncio
async def test_tui_unknown_command(tmp_path):
    app, _ = _build_app(tmp_path)
    async with app.run_test() as pilot:
        await pilot.pause()
        await _submit(pilot, "bogus-command")
        text = _results_text(app)
        assert "Unknown command" in text


@pytest.mark.asyncio
async def test_tui_source_view_enables_llvm_highlighting(tmp_path):
    pytest.importorskip("tree_sitter_llvm")
    from textual.widgets import TextArea

    app, _ = _build_app(tmp_path)
    async with app.run_test() as pilot:
        await pilot.pause()
        ta = app.query_one("#source-view", TextArea)
        assert "llvm" in ta._languages
        assert ta.language == "llvm"


def test_llvm_highlight_query_compiles_and_includes_metadata_captures():
    """The shipped llvm-highlights.scm must compile under tree-sitter and
    include the dimeta-query metadata extensions."""
    pytest.importorskip("tree_sitter_llvm")
    import warnings

    import tree_sitter_llvm
    from tree_sitter import Language, Parser, Query, QueryCursor

    from dimeta_query._highlight import load_llvm_language_and_query

    result = load_llvm_language_and_query()
    assert result is not None
    lang, query_src = result
    # If the .scm has syntax errors or unknown patterns, this raises.
    query = Query(lang, query_src)
    assert query.pattern_count > 30  # upstream has 37; we add ~9

    # Sanity-check that key extension scopes appear in the file.
    assert "@type.builtin" in query_src
    assert "@yaml.field" in query_src
    assert "@constant.builtin" in query_src
    assert "DW_" in query_src
    assert "DIFlag" in query_src

    # Functional check: parse a small snippet and confirm the metadata
    # captures actually fire on the right tokens.
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        parser = Parser(Language(tree_sitter_llvm.language()))
    snippet = (
        b"!0 = !DICompileUnit(language: DW_LANG_C99, "
        b"emissionKind: FullDebug, flags: DIFlagPrototyped)\n"
        b"!1 = !{!0}\n"
        b"define void @f() !dbg !0 { ret void }\n"
    )
    tree = parser.parse(snippet)
    cur = QueryCursor(query)
    captures: dict[str, set[str]] = {}
    for name, nodes in cur.captures(tree.root_node).items():
        captures.setdefault(name, set()).update(n.text.decode() for n in nodes)

    assert "!DICompileUnit" in captures.get("type.builtin", set())
    assert "DW_LANG_C99" in captures.get("constant.builtin", set())
    assert "FullDebug" in captures.get("constant.builtin", set())
    assert "DIFlagPrototyped" in captures.get("constant.builtin", set())
    assert "language" in captures.get("yaml.field", set())
    assert "emissionKind" in captures.get("yaml.field", set())
    assert "!dbg" in captures.get("tag", set())
    # `!0` appears both as global_metadata LHS (=> @tag) and as inner ref
    # (=> @number). Both captures fire; Textual's renderer picks one.
    assert "!0" in captures.get("tag", set())
    assert "!0" in captures.get("number", set())

    # Functional check: #dbg_declare should not split 'declare' out as a keyword.
    snippet_dbg = b"#dbg_declare(!1, !2, !3, !4)\n"
    tree_dbg = parser.parse(snippet_dbg)
    caps_dbg = cur.captures(tree_dbg.root_node)

    # The whole record (or at least the prefix) should be @keyword.
    # But 'declare' should NOT be @keyword.function.
    all_capture_names = set(caps_dbg.keys())
    assert "keyword" in all_capture_names
    assert "keyword.function" not in all_capture_names

    # Normal declare SHOULD still be caught.
    snippet_normal = b"declare void @foo()\n"
    tree_normal = parser.parse(snippet_normal)
    caps_normal = cur.captures(tree_normal.root_node)
    assert "keyword.function" in caps_normal
    assert any(n.text == b"declare" for n in caps_normal["keyword.function"])


@pytest.mark.asyncio
async def test_tui_works_without_llvm_highlighting(tmp_path, monkeypatch):
    from textual.widgets import TextArea

    monkeypatch.setattr(
        "dimeta_query.tui.load_llvm_language_and_query",
        lambda: None,
    )

    app, _ = _build_app(tmp_path)
    async with app.run_test() as pilot:
        await pilot.pause()
        ta = app.query_one("#source-view", TextArea)
        assert ta.language is None
        assert "!DIBasicType" in ta.text


def test_highlight_llvm_to_content_returns_spans():
    """Content has tree-sitter-derived spans for metadata tokens."""
    pytest.importorskip("tree_sitter_llvm")
    from dimeta_query._highlight import highlight_llvm_to_content

    text = (
        "!0 = !DICompileUnit(language: DW_LANG_C99, file: !1, "
        "emissionKind: FullDebug)\n"
        '!1 = !DIFile(filename: "test.c")\n'
    )
    content = highlight_llvm_to_content(text)
    assert content.plain == text
    assert len(content.spans) > 0

    # Build a lookup from (start,end) -> style for assertions.
    by_range = {(s.start, s.end): s.style for s in content.spans}

    # `!DICompileUnit` runs from byte 5 to 19.
    di_start = text.index("!DICompileUnit")
    di_end = di_start + len("!DICompileUnit")
    assert by_range.get((di_start, di_end)) == "$text-primary bold"

    # DWARF constant.
    dw_start = text.index("DW_LANG_C99")
    dw_end = dw_start + len("DW_LANG_C99")
    assert by_range.get((dw_start, dw_end)) == "bold $text-success 80%"

    # YAML field (key) `emissionKind`.
    key_start = text.index("emissionKind")
    key_end = key_start + len("emissionKind")
    assert by_range.get((key_start, key_end)) == "$text-accent bold"

    # String literal.
    str_start = text.index('"test.c"')
    str_end = str_start + len('"test.c"')
    assert by_range.get((str_start, str_end)) == "$text-success"


def test_highlight_llvm_to_content_ascii_tree_prefix():
    """Tree-sitter is error-tolerant: prefixed lines still highlight."""
    pytest.importorskip("tree_sitter_llvm")
    from dimeta_query._highlight import highlight_llvm_to_content

    text = (
        "!2 = !DICompileUnit(language: DW_LANG_C99)\n"
        ' \u2514\u2500 !0 = !DIFile(filename: "test.c")\n'
    )
    content = highlight_llvm_to_content(text)
    # Despite the box-drawing prefix, the kind name on line 2 must still
    # be captured. Textual Spans are character-indexed; if the highlighter
    # mistakenly used tree-sitter's byte offsets, the span here would be
    # shifted right by 4 (two 3-byte chars contributing +2 bytes each).
    di_start = text.index("!DIFile")
    di_end = di_start + len("!DIFile")
    matched = any(
        s.start == di_start and s.end == di_end and s.style == "$text-primary bold"
        for s in content.spans
    )
    assert matched, f"!DIFile not highlighted; spans={content.spans!r}"

    # Contract check: for every span, slicing the original text by
    # (span.start, span.end) yields the expected token text.
    for s in content.spans:
        sliced = text[s.start : s.end]
        assert sliced.strip(), (
            f"span {s} slices empty/whitespace from text; off-by-bytes regression?"
        )


def test_highlight_llvm_to_content_no_dep_returns_plain(monkeypatch):
    """Without tree-sitter the helper returns plain Content."""
    from dimeta_query._highlight import (
        _get_cached_language_and_query,
        highlight_llvm_to_content,
        load_llvm_language_and_query,
    )

    monkeypatch.setattr(
        "dimeta_query._highlight.load_llvm_language_and_query",
        lambda: None,
    )
    # Reset the module cache so the patched loader is consulted.
    load_llvm_language_and_query.cache_clear()
    _get_cached_language_and_query.cache_clear()

    text = '!0 = !DIFile(filename: "x.c")\n'
    content = highlight_llvm_to_content(text)
    assert content.plain == text
    assert content.spans == []

    # Clean up cache so subsequent tests can use real tree-sitter if available
    load_llvm_language_and_query.cache_clear()
    _get_cached_language_and_query.cache_clear()


@pytest.mark.asyncio
async def test_tui_show_text_uses_highlighter(tmp_path):
    """The `p` command loads its output into the results TextArea, which is
    configured with the LLVM tree-sitter language."""
    pytest.importorskip("tree_sitter_llvm")
    from textual.widgets import TextArea

    app, _ = _build_app(tmp_path)
    async with app.run_test() as pilot:
        await pilot.pause()
        await _submit(pilot, "p !1")
        ta = app.query_one("#results-view", TextArea)
        assert ta.language == "llvm"
        assert "!DIBasicType" in ta.text
        # TextArea is visible (not hidden by a diff view) and read-only.
        assert ta.display is True
        assert ta.read_only is True


@pytest.mark.asyncio
async def test_tui_diff_uses_llvm_highlight(tmp_path):
    """LlvmDiffView produces content lines with our tree-sitter palette."""
    pytest.importorskip("tree_sitter_llvm")
    from dimeta_query.tui import LlvmDiffView

    app, _ = _build_app(tmp_path)
    async with app.run_test() as pilot:
        await pilot.pause()
        await _submit(pilot, "drop !2")
        await _submit(pilot, "diff")
        widgets = list(app.query(LlvmDiffView))
        assert len(widgets) == 1
        dv = widgets[0]
        lines_a, lines_b = dv.highlighted_code_lines
        # At least one rendered line on either side must carry our
        # signature LLVM palette style.
        all_styles = {s.style for line in lines_a + lines_b for s in line.spans}
        assert "$text-primary bold" in all_styles, (
            f"LLVM palette not present in diff content; got styles={all_styles!r}"
        )


@pytest.mark.asyncio
async def test_tui_selective_highlighting(tmp_path):
    """Verify that 'p' is highlighted but 'help' and errors are not."""
    pytest.importorskip("tree_sitter_llvm")
    from textual.widgets import TextArea

    app, _ = _build_app(tmp_path)
    async with app.run_test() as pilot:
        await pilot.pause()
        ta = app.query_one("#results-view", TextArea)

        # 1. Print command -> should be highlighted
        await _submit(pilot, "p !1")
        assert ta.language == "llvm"

        # 2. Help command -> should NOT be highlighted
        await _submit(pilot, "help")
        assert ta.language is None

        # 3. Unknown command -> should NOT be highlighted
        await _submit(pilot, "bogus")
        assert ta.language is None

        # 4. Error message (e.g. invalid query) -> should NOT be highlighted
        await _submit(pilot, "m invalid(")
        assert "Query Error" in ta.text
        assert ta.language is None


@pytest.mark.asyncio
async def test_tui_source_search(tmp_path):
    """Test the TUI-only /search command."""
    from textual.widgets import TextArea

    app, _ = _build_app(tmp_path)
    async with app.run_test() as pilot:
        await pilot.pause()
        ta = app.query_one("#source-view", TextArea)

        # 1. Search for 'int' - should find !1 = !DIBasicType(name: "int", ...)
        await _submit(pilot, "/int")
        assert app._source_search_query == "int"
        # The first 'int' in SAMPLE_IR is at !1's name attribute.
        # SAMPLE_IR starts with "define i32 @main() {\nentry:\n  ret i32 0\n}\n"
        # then "!1 = !DIBasicType(name: \"int\"..."
        assert "int" in ta.selected_text
        assert ta.selection.start[0] > 0  # It's in the metadata section

        # 2. Search for 'i32' - finds the one in 'define i32 @main'
        await _submit(pilot, "/i32")
        assert ta.selected_text == "i32"
        assert ta.selection.start == (0, 7)
        # Focus should have shifted to source.
        assert ta.has_focus

        # 3. Repeat search for 'i32' via 'n' key
        await pilot.press("n")
        assert ta.selected_text == "i32"
        # '  ret i32 0' is on line 2.
        assert ta.selection.start == (2, 6)

        # 4. Reverse search for 'i32' via 'N' key
        await pilot.press("N")
        assert ta.selection.start == (0, 7)

        # 5. Press ':' to go back to command input
        await pilot.press(":")
        assert pilot.app.query_one("#command-input").has_focus

        # 6. Press '/' from source to search again
        ta.focus()
        await pilot.press("/")
        assert pilot.app.query_one("#command-input").has_focus
        assert pilot.app.query_one("#command-input").value == "/"

        # 7. Missing match
        await _submit(pilot, "/notfound")
        res = _results_text(app)
        assert 'No match for "notfound"' in res

        # 6. Help should include TUI-only command
        await _submit(pilot, "help")
        res = _results_text(app)
        assert "TUI-only Commands" in res
        assert "/<text>" in res


@pytest.mark.asyncio
async def test_tui_metadata_click_jump(tmp_path):
    """Test clicking on !N jumps to its definition in the source view."""
    from textual.events import Click
    from textual.widgets import TextArea

    app, _ = _build_app(tmp_path)
    async with app.run_test() as pilot:
        await pilot.pause()
        ta = app.query_one("#source-view", TextArea)

        # SAMPLE_IR has !1 and !2 definitions at the end.
        # We find where !1 is referenced (or just where it exists).
        # In SAMPLE_IR, !1 is at the start of its definition line.
        # Let's find a line that *uses* !1.
        # Since SAMPLE_IR doesn't have a use, let's update it or just click
        # the definition itself to see if it "jumps" to itself.
        # (valid test of the regex/matching logic).
        # Actually, let's use a more realistic IR with a use.
        test_ir = 'define void @f() !dbg !1\n!1 = !DIBasicType(name: "int")\n'
        ir_file = tmp_path / "jump_test.ll"
        ir_file.write_text(test_ir)
        manager = IRManager()
        manager.parse_file(str(ir_file))
        app.manager = manager
        await app._refresh_source_view()
        await pilot.pause()

        # The source view now contains:
        # define void @f() !dbg !1
        # !1 = !DIBasicType(name: "int")

        # Click on '!1' at the end of line 0.
        # 'define void @f() !dbg !1'
        #                        ^ index 22-24
        line_0 = ta.document.get_line(0)
        col = line_0.find("!1")
        assert col != -1

        # Simulate MouseDown. TextArea.get_target_document_location usually handles
        # the mapping, but since we are in a test and don't have real screen coordinates
        # for get_target_document_location to work reliably without a lot of mocking,
        # we can verify that on_mouse_down handles it if we mock the location.

        # However, Textual's Pilot can click at offsets.
        # But get_target_document_location uses screen offsets.
        # Let's just call the handler directly with a mocked event or
        # use pilot.click with an offset if we can find it.

        # Easier: verify the logic by calling the handler with a fake event that
        # our mocked get_target_document_location will recognize.
        import unittest.mock as mock

        patch_path = "get_target_document_location"
        patch_path = "get_target_document_location"
        with mock.patch.object(ta, patch_path, return_value=(0, col)):
            event = Click(
                widget=ta,
                x=0,
                y=0,
                delta_x=0,
                delta_y=0,
                button=1,
                shift=False,
                meta=False,
                ctrl=False,
            )
            await app.on_click(event)
            await pilot.pause()

            # Should have jumped to line 2.
            # In our test IR, unparse adds a blank line between IR and metadata.
            assert ta.cursor_location == (2, 2)  # moved to end of !1
            assert ta.selected_text == "!1"


@pytest.mark.asyncio
async def test_tui_windowed_backend_source_search(tmp_path, monkeypatch):
    from textual.widgets import TextArea

    monkeypatch.setattr(tui_module, "SOURCE_VIEW_BACKEND", "windowed-textarea")
    monkeypatch.setattr(tui_module, "WINDOWED_SOURCE_VIEW_LINES", 8)

    app, _ = _build_app(tmp_path)
    async with app.run_test() as pilot:
        await pilot.pause()
        ta = app.query_one("#source-view", TextArea)
        assert "define i32 @main" in ta.text

        await _submit(pilot, "/DIBasicType")
        assert ta.selected_text == "DIBasicType"


@pytest.mark.asyncio
async def test_tui_windowed_backend_metadata_click_jump(tmp_path, monkeypatch):
    from textual.events import Click
    from textual.widgets import TextArea

    monkeypatch.setattr(tui_module, "SOURCE_VIEW_BACKEND", "windowed-textarea")
    monkeypatch.setattr(tui_module, "WINDOWED_SOURCE_VIEW_LINES", 8)

    test_ir = 'define void @f() !dbg !1\n!1 = !DIBasicType(name: "int")\n'
    ir_file = tmp_path / "jump_windowed.ll"
    ir_file.write_text(test_ir)
    manager = IRManager()
    manager.parse_file(str(ir_file))
    history = HistoryManager()
    sandbox = setup_sandbox_globals()
    app = DimetaApp(manager, history, sandbox, str(ir_file))

    async with app.run_test() as pilot:
        await pilot.pause()
        ta = app.query_one("#source-view", TextArea)
        line_0 = ta.document.get_line(0)
        col = line_0.find("!1")
        assert col != -1

        import unittest.mock as mock

        patch_path = "get_target_document_location"

        with mock.patch.object(ta, patch_path, return_value=(0, col)):
            event = Click(
                widget=ta,
                x=0,
                y=0,
                delta_x=0,
                delta_y=0,
                button=1,
                shift=False,
                meta=False,
                ctrl=False,
            )
            await app.on_click(event)
            await pilot.pause()

            assert ta.selected_text == "!1"
            assert ta.selection.start == (2, 0)
            assert ta.has_focus

        # Test clicking a missing ref
        with mock.patch.object(ta, patch_path, return_value=(1, 10)):
            # clicked 'DIBasicType' (No !N there)
            event = Click(
                widget=ta,
                x=0,
                y=0,
                delta_x=0,
                delta_y=0,
                button=1,
                shift=False,
                meta=False,
                ctrl=False,
            )
            await app.on_click(event)
            # Selection should NOT change from the previous jump
            assert ta.selected_text == "!1"

        # Click on a non-existent ref (if we had one)
        test_ir_2 = 'call void @f(), !dbg !99\n!1 = !DIBasicType(name: "int")\n'
        ir_file_2 = tmp_path / "jump_test_2.ll"
        ir_file_2.write_text(test_ir_2)
        manager.parse_file(str(ir_file_2))
        await app._refresh_source_view()
        await pilot.pause()
        line_0 = ta.document.get_line(0)
        col = line_0.find("!99")
        with mock.patch.object(ta, patch_path, return_value=(0, col)):
            event = Click(
                widget=ta,
                x=0,
                y=0,
                delta_x=0,
                delta_y=0,
                button=1,
                shift=False,
                meta=False,
                ctrl=False,
            )
            await app.on_click(event)
            assert "No definition found for !99" in _results_text(app)


@pytest.mark.asyncio
async def test_tui_windowed_backend_scrolls_past_first_window(tmp_path, monkeypatch):
    from textual.widgets import TextArea

    monkeypatch.setattr(tui_module, "SOURCE_VIEW_BACKEND", "windowed-textarea")
    monkeypatch.setattr(tui_module, "WINDOWED_SOURCE_VIEW_LINES", 100)
    monkeypatch.setattr(tui_module, "WINDOWED_SOURCE_VIEW_MARGIN", 10)

    many_lines_ir = "\n".join([f"%{i} = add i32 1, 2" for i in range(240)]) + "\n"
    many_lines_ir += '!1 = !DIBasicType(name: "int")\n'

    ll_file = tmp_path / "many_lines.ll"
    ll_file.write_text(many_lines_ir)

    manager = IRManager()
    manager.parse_file(str(ll_file))
    history = HistoryManager()
    sandbox = setup_sandbox_globals()
    app = DimetaApp(manager, history, sandbox, str(ll_file))

    async with app.run_test() as pilot:
        await pilot.pause()
        ta = app.query_one("#source-view", TextArea)

        source_view = app._source_view
        assert hasattr(source_view, "_window_start")
        assert source_view._window_start == 0
        assert ta.line_number_start == 1

        ta.scroll_end(animate=False)
        await pilot.pause()

        # Should load a later window instead of stopping at the first chunk.
        assert source_view._window_start > 0
        assert ta.line_number_start == source_view._window_start + 1


def test_highlight_loader_records_import_diagnostic(monkeypatch):
    """Import failures record a diagnostic mentioning the error and Python version."""
    import builtins
    import sys

    from dimeta_query._highlight import (
        _get_cached_language_and_query,
        get_llvm_highlight_error,
        load_llvm_language_and_query,
    )

    real_import = builtins.__import__

    def fake_import(name, *args, **kwargs):
        if name == "tree_sitter":
            raise ImportError("simulated ABI mismatch")
        return real_import(name, *args, **kwargs)

    load_llvm_language_and_query.cache_clear()
    _get_cached_language_and_query.cache_clear()
    try:
        monkeypatch.setattr(builtins, "__import__", fake_import)
        assert load_llvm_language_and_query() is None
        err = get_llvm_highlight_error()
        assert err is not None
        assert "simulated ABI mismatch" in err
        assert f"{sys.version_info.major}.{sys.version_info.minor}" in err
    finally:
        monkeypatch.undo()
        load_llvm_language_and_query.cache_clear()
        _get_cached_language_and_query.cache_clear()
        # Reset diagnostic state if tree_sitter is installed in this environment.
        load_llvm_language_and_query()


@pytest.mark.asyncio
async def test_tui_results_word_wrap_toggle(tmp_path):
    """Alt+Z and the Ctrl+P command palette toggle soft_wrap on #results-view only."""
    from textual.widgets import TextArea
    from textual.widgets._footer import FooterKey

    app, _ = _build_app(tmp_path)
    async with app.run_test(size=(80, 24)) as pilot:
        await pilot.pause()
        source_ta = app.query_one("#source-view", TextArea)
        results_ta = app.query_one("#results-view", TextArea)

        # Default: wrapping OFF on results pane, ON on source pane, hidden from Footer.
        assert results_ta.soft_wrap is False
        assert source_ta.soft_wrap is True
        assert all(k.key != "alt+z" for k in app.query(FooterKey))

        # Populate results with a long line exceeding 80 columns.
        await app._show_text("x" * 200, language=None)
        await pilot.pause()
        assert results_ta.max_scroll_x > 0

        # Command palette exposes the toggle with current (OFF) state.
        wrap_cmds = [
            c
            for c in app.get_system_commands(app.screen)
            if c.title.startswith("Toggle results word wrap")
        ]
        assert len(wrap_cmds) == 1
        assert wrap_cmds[0].title == "Toggle results word wrap (OFF)"

        # Press Alt+Z -> enables wrapping on results pane only.
        await pilot.press("alt+z")
        await pilot.pause()
        assert results_ta.soft_wrap is True
        assert source_ta.soft_wrap is True
        assert results_ta.max_scroll_x == 0

        # Palette title reflects updated (ON) state; invoking callback disables wrap.
        wrap_cmds_on = [
            c
            for c in app.get_system_commands(app.screen)
            if c.title.startswith("Toggle results word wrap")
        ]
        assert len(wrap_cmds_on) == 1
        assert wrap_cmds_on[0].title == "Toggle results word wrap (ON)"

        wrap_cmds_on[0].callback()
        await pilot.pause()
        assert results_ta.soft_wrap is False
        assert results_ta.max_scroll_x > 0

        # Help output mentions Alt+Z.
        await pilot.press("f1")
        await pilot.pause()
        assert "Alt+Z" in results_ta.text
