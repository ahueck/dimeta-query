"""Tests for the TUI click-to-jump functionality."""

from __future__ import annotations

import unittest.mock as mock

import pytest

pytest.importorskip("textual")
pytest.importorskip("textual_diff_view")

from dimeta_query.cli import setup_sandbox_globals
from dimeta_query.history import HistoryManager
from dimeta_query.ir import IRManager
from dimeta_query.tui import DimetaApp

SAMPLE_IR = (
    "%struct.type = type { i32 }\n"
    "@global_var = global i32 0\n"
    "declare void @external_func()\n"
    "\n"
    "define void @func(i32 %arg) {\n"
    "  %local = add i32 %arg, 1\n"
    "  call void @external_func()\n"
    "  %1 = getelementptr %struct.type, ptr null\n"
    '  call void @"quoted identifier"()\n'
    "  ret void\n"
    "}\n"
    "\n"
    "define void @other() {\n"
    "  call void @func(i32 0)\n"
    "  ret void\n"
    "}\n"
    "\n"
    'define void @"quoted identifier"() {\n'
    "  ret void\n"
    "}\n"
    "\n"
    "!0 = !{i32 1}\n"
)


def _build_app(tmp_path) -> DimetaApp:
    ll_file = tmp_path / "test.ll"
    ll_file.write_text(SAMPLE_IR)
    manager = IRManager()
    manager.parse_file(str(ll_file))
    history = HistoryManager()
    sandbox = setup_sandbox_globals()
    return DimetaApp(manager, history, sandbox, str(ll_file))


async def simulate_click(app, ta, row, col):
    from textual.events import Click

    with mock.patch.object(ta, "get_target_document_location", return_value=(row, col)):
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


@pytest.mark.asyncio
async def test_jump_local_variable(tmp_path):
    app = _build_app(tmp_path)
    async with app.run_test() as pilot:
        await pilot.pause()
        ta = app.query_one("#source-view")

        # Click %arg on line 5 (0-indexed)
        #   %local = add i32 %arg, 1
        line_5 = ta.document.get_line(5)
        col = line_5.find("%arg")
        await simulate_click(app, ta, 5, col)

        # Should jump to line 4 (definition in define line)
        # define void @func(i32 %arg) {
        assert ta.cursor_location[0] == 4
        assert ta.selected_text == "%arg"


@pytest.mark.asyncio
async def test_jump_local_assignment(tmp_path):
    # This test is a placeholder for future use or can be removed if not needed.
    pass


@pytest.mark.asyncio
async def test_jump_global_type(tmp_path):
    app = _build_app(tmp_path)
    async with app.run_test() as pilot:
        await pilot.pause()
        ta = app.query_one("#source-view")

        # Click %struct.type on line 7
        line_7 = ta.document.get_line(7)
        col = line_7.find("%struct.type")
        await simulate_click(app, ta, 7, col)

        # Should jump to line 0
        assert ta.cursor_location[0] == 0
        assert ta.selected_text == "%struct.type"


@pytest.mark.asyncio
async def test_jump_global_function(tmp_path):
    app = _build_app(tmp_path)
    async with app.run_test() as pilot:
        await pilot.pause()
        ta = app.query_one("#source-view")

        # Click @func on line 13
        line_13 = ta.document.get_line(13)
        col = line_13.find("@func")
        await simulate_click(app, ta, 13, col)

        # Should jump to line 4 (define)
        assert ta.cursor_location[0] == 4
        assert ta.selected_text == "@func"


@pytest.mark.asyncio
async def test_jump_global_declare(tmp_path):
    app = _build_app(tmp_path)
    async with app.run_test() as pilot:
        await pilot.pause()
        ta = app.query_one("#source-view")

        # Click @external_func on line 6
        line_6 = ta.document.get_line(6)
        col = line_6.find("@external_func")
        await simulate_click(app, ta, 6, col)

        # Should jump to line 2 (declare)
        assert ta.cursor_location[0] == 2
        assert ta.selected_text == "@external_func"


@pytest.mark.asyncio
async def test_jump_metadata(tmp_path):
    app = _build_app(tmp_path)
    async with app.run_test() as pilot:
        await pilot.pause()
        ta = app.query_one("#source-view")

        # Metadata unparsing adds blank lines usually.
        # Let's find !0
        text = ta.text
        m_idx = text.find("!0")
        doc_loc = ta.document.get_location_from_index(m_idx)

        # Click !0 (we'll just click it where it is defined since we have no uses)
        await simulate_click(app, ta, doc_loc[0], doc_loc[1])

        assert ta.selected_text == "!0"


@pytest.mark.asyncio
async def test_right_click_metadata_print(tmp_path):
    app = _build_app(tmp_path)
    async with app.run_test() as pilot:
        await pilot.pause()
        ta = app.query_one("#source-view")
        results = app.query_one("#results-view")

        # Find !0 in the text
        text = ta.text
        m_idx = text.find("!0")
        doc_loc = ta.document.get_location_from_index(m_idx)

        # Simulate Right Click (button 3)
        from textual.events import Click

        with mock.patch.object(
            ta, "get_target_document_location", return_value=doc_loc
        ):
            event = Click(
                widget=ta,
                x=0,
                y=0,
                delta_x=0,
                delta_y=0,
                button=3,
                shift=False,
                meta=False,
                ctrl=False,
            )
            await app.on_click(event)

        # Wait for worker to finish (it runs cli command in thread)
        await pilot.pause()

        # Check results view for "Node !0:" which is the output of 'p !0'
        assert "Node !0:" in results.text
        assert "MDGenericTuple" in results.text or "!" in results.text


@pytest.mark.asyncio
async def test_jump_from_results_to_source(tmp_path):
    app = _build_app(tmp_path)
    async with app.run_test() as pilot:
        await pilot.pause()
        source_ta = app.query_one("#source-view")
        results_ta = app.query_one("#results-view")

        # 1. Populate results view with a metadata print
        # !0 is at the end of SAMPLE_IR
        await app._run_captured("p", app._default_flags(), "!0")
        await pilot.pause()

        assert "Node !0:" in results_ta.text

        # 2. Find "!0" in results view and click it
        text = results_ta.text
        m_idx = text.find("!0")
        row, col = results_ta.document.get_location_from_index(m_idx)

        from textual.events import Click

        with mock.patch.object(
            results_ta, "get_target_document_location", return_value=(row, col)
        ):
            event = Click(
                widget=results_ta,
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

        # 3. Source view should have jumped to !0 definition
        # Find where !0 is in source text to know expected line
        src_text = source_ta.text
        src_m_idx = src_text.find("!0")
        src_row, _ = source_ta.document.get_location_from_index(src_m_idx)

        assert source_ta.cursor_location[0] == src_row
        assert source_ta.selected_text == "!0"


@pytest.mark.asyncio
async def test_jump_quoted_identifier(tmp_path):
    app = _build_app(tmp_path)
    async with app.run_test() as pilot:
        await pilot.pause()
        ta = app.query_one("#source-view")

        # Click @"quoted identifier" on line 8
        line_8 = ta.document.get_line(8)
        col = line_8.find('@"quoted identifier"')
        await simulate_click(app, ta, 8, col)

        # Should jump to line 17 (define)
        assert ta.cursor_location[0] == 17
        assert ta.selected_text == '@"quoted identifier"'
