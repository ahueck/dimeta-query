# dimeta-query

*dimeta-query* is a Python-based tool for parsing and querying LLVM metadata based on `*.ll` (text) files.
It provides a Textual-based TUI and a programmatic interface for exploring and manipulating the metadata graph.

*Disclaimer*: This tool has been created with support of an agentic AI tool.

## Usage

By default, running the tool opens the TUI.

```bash
$ dimeta-query <file.ll>
```

### Options

```bash
usage: dimeta-query [-h] [--no-tui] file

dimeta-query: LLVM Metadata Query Engine

positional arguments:
  file        Path to the .ll file to analyze

options:
  -h, --help  show this help message and exit
  --no-tui    Force a line-based REPL instead of the TUI.
```

## TUI Features

The TUI provides an enhanced experience for exploring and modifying metadata:

- **Split-pane Interface**: View source IR and query results simultaneously.
- **Jump-to-Definition**: Left-click any `!id`, `%var`, or `@global` in either pane to jump to its definition in the source view.
- **Quick Print**: Right-click any `!id` in the source view to immediately print its details in the results pane.
- **Types-Only Tree View**: Toggle `Ctrl+T` (or click `Types: OFF/ON` in the bottom shortcut bar) to filter metadata trees to type-related edges (`type`, `baseType`, `elements`, `types`, etc.) and immediately re-render the current view without `scope`/`file`/`unit` noise.
- **Integrated Search**: Search through the source IR with `/`.
- **Keyboard Shortcuts**: 
    - `Ctrl+Q`: Quit
    - `Ctrl+S`: Save in-place
    - `Ctrl+T`: Toggle Full / Types-only metadata tree view
    - `Alt+Z`: Toggle word wrap in the results pane (off by default; also available via `Ctrl+P` command palette)
    - `F1`: Help
    - `Ctrl+Z/Y`: Undo/Redo
- **Inline Diff**: Visualize changes directly in the TUI (`diff` command).

## Interactive Query Engine

Both the TUI and the classic REPL support the following commands:

| Command               | Description                                                                         |
|:----------------------|:------------------------------------------------------------------------------------|
| `m <flags> <query>`   | Evaluate a matcher query. Returns all nodes in the graph that match the criteria.   |
| `p <flags> <id>`      | Print a specific node by its metadata ID (e.g., `p !42` or `p 42`).                 |
| `drop <id or query>`  | Safely remove a node or nodes matching a query. Use `-f` to force.                  |
| `sweep [-a] [-r]`     | Remove unreferenced metadata. `-a`: discard named nodes. `-r`: reduce DIFile paths. |
| `unparse [-o] [file]` | Export the current graph to a `.ll` file, or use `-o` to overwrite the opened file. |
| `diff [viewer ...]`   | Open a diff between the opened file and current state (default viewer: `meld`).     |
| `undo`                | Revert the last mutating operation (`drop` or `sweep`).                             |
| `redo`                | Re-apply the most recently undone operation.                                        |
| `history`             | List the labels currently stored on the undo and redo stacks.                       |
| `tui`                 | Launch the interactive TUI from the CLI repl.                                       |
| `help`                | Show detailed command help.                                                         |
| `exit`                | Exit the session.                                                                   |

#### Example: Finding a specific type by name

```bash
dimeta> m composite_type(has_name("chunk_type"))

Match 1 at !18:
!18 = distinct !DICompositeType(tag: DW_TAG_structure_type, name: "chunk_type", ...)
└─ elements: !19 = !{!20, ...}
```

### Query Matchers and Modifiers

*   **Node Types**: `node()`, `local_variable()`, `composite_type()`, `derived_type()`, `basic_type()`, `subprogram()`, `file_node()`, etc.
*   **Property Matchers**: `has_name("foo")`, `has_tag("DW_TAG_...")`, `has_flag("DIFlagArtificial")`, `has_attr("name", "value")`.
*   **Traversal Matchers**: `has_type()`, `has_scope()`, `has_element()`, `has_base_type()`, `has_child()`.
*   **String Modifiers**: `fuzzy("regex")`, `demangle("expected_name")`.

## Installation

### Via pip

Install directly from the source:

```bash
pip install .
```

To include TUI support, install with the `tui` extra:

```bash
pip install "dimeta-query[tui]"
```

For development, install with the `dev`, `test` and `tui` extras:

```bash
pip install -e ".[dev,test,tui]"
```

### Standalone Executable

Build a self-contained `.pyz` executable using `shiv` in folder `dist/`.

```bash
$ make build
 > rm -rf build dist
 > mkdir -p dist
 > shiv --compressed -o dist/dimeta-query.pyz -e dimeta_query.cli:main .
```

## Development

The project tools are governed by the `Makefile` and `pyproject.toml`.

### Running Tests

We use `pytest` for testing.

```bash
$ pytest --tb=short
```

### Linting and Type Checking 

Code style and linting are enforced by `ruff`.
Static type checking is provided by `mypy`.

```bash
$ ruff check .
$ mypy src
```

## Project Structure

```text
src/dimeta_query/
├── __init__.py
├── __main__.py
├── cli.py            # CLI entry point and argument parsing
├── formatter.py      # Output formatting and tree visualization
├── grammar.lark      # Lark grammar rules for LLVM metadata syntax
├── graph_manager.py  # Graph mutation, reference tracking, and garbage collection
├── history.py        # Undo/redo snapshot and stack management
├── ir.py             # Raw LLVM IR text processing and reference extraction
├── matchers.py       # Specific query matchers for node types and properties
├── model.py          # Core data models (MDNode, MDSpecializedNode, etc.)
├── modifiers.py      # String modifiers for queries (e.g., fuzzy, demangle)
├── parser.py         # Lark-based parser for building the metadata graph
├── query.py          # Query execution engine and base matching logic
├── reducers.py       # DIFile path/checksum reduction utilities
├── repl.py           # Interactive query and manipulation shell
├── tui.py            # Textual-based TUI
└── unparser.py       # Graph state validation and structural checks
tests/                # Test suite
```
