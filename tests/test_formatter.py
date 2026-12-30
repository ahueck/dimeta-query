from dimeta_query.formatter import format_ascii_tree, format_flat_list
from dimeta_query.model import MDGenericTuple, MDNode, MDSpecializedNode
from dimeta_query.query import MatchResult


def test_formatter_formats_ascii_tree_with_cycles():
    n1 = MDNode("1")
    n2 = MDNode("2")
    n3 = MDNode("3")

    n1._target = MDSpecializedNode("DW_TAG_1", {"name": "n1", "child": n2})
    n1.raw_text = '!1 = !DW_TAG_1(name: "n1", child: !2)'

    n2._target = MDSpecializedNode("DW_TAG_2", {"name": "n2", "child": n3})
    n2.raw_text = '!2 = !DW_TAG_2(name: "n2", child: !3)'

    # n3 has a cycle back to n1
    n3._target = MDSpecializedNode("DW_TAG_3", {"parent": n1})
    n3.raw_text = "!3 = !DW_TAG_3(parent: !1)"

    match_result = MatchResult(n1)

    output = format_ascii_tree(match_result)

    expected = """!1 = !DW_TAG_1(name: "n1", child: !2)
 └─ !2 = !DW_TAG_2(name: "n2", child: !3)
     └─ !3 = !DW_TAG_3(parent: !1)
         └─ <cycle to !1 = DW_TAG_1>"""

    assert output == expected


def test_formatter_with_list_properties():
    n1 = MDNode("1")
    n2 = MDNode("2")

    n2._target = MDSpecializedNode("DW_TAG_2", {})
    n2.raw_text = "!2 = !DW_TAG_2()"

    n1._target = MDSpecializedNode("DW_TAG_1", {"elements": [n2]})
    n1.raw_text = "!1 = !DW_TAG_1(elements: !{ !2 })"

    match_result = MatchResult(n1)
    output = format_ascii_tree(match_result)

    expected = """!1 = !DW_TAG_1(elements: !{ !2 })
 └─ elements[0]: !2 = !DW_TAG_2()"""

    assert output == expected


def test_formatter_with_generic_tuple():
    n1 = MDNode("1")
    n2 = MDNode("2")

    n2._target = MDGenericTuple([MDNode("3")])  # node 3 is a proxy
    n2.raw_text = "!2 = !{ !3 }"

    n1._target = MDGenericTuple([n2])
    n1.raw_text = "!1 = !{ !2 }"

    match_result = MatchResult(n1)
    output = format_ascii_tree(match_result)

    expected = """!1 = !{ !2 }
 └─ [0]: !2 = !{ !3 }
     └─ [0]: !3 = <proxy>"""

    assert output == expected


def test_formatter_verbose_output():
    n1 = MDNode("1")
    n2 = MDNode("2")

    n1._target = MDSpecializedNode("DW_TAG_1", {"name": "n1", "child": n2})
    n1.raw_text = '!1 = !DW_TAG_1(name: "n1", child: !2)'

    n2._target = MDSpecializedNode("DW_TAG_2", {"name": "n2"})
    n2.raw_text = '!2 = !DW_TAG_2(name: "n2")'

    match_result = MatchResult(n1)

    # Test compact (default)
    output_compact = format_ascii_tree(match_result, verbose=False)
    expected_compact = """!1 = !DW_TAG_1(name: "n1", child: !2)
 └─ !2 = !DW_TAG_2(name: "n2")"""
    assert output_compact == expected_compact

    # Test verbose
    output_verbose = format_ascii_tree(match_result, verbose=True)
    expected_verbose = """!1 = !DW_TAG_1(name: "n1", child: !2)
 └─ child: !2 = !DW_TAG_2(name: "n2")"""
    assert output_verbose == expected_verbose


def test_formatter_shallow_output():
    n1 = MDNode("1")
    n2 = MDNode("2")

    n1._target = MDSpecializedNode("DW_TAG_1", {"name": "n1", "child": n2})
    n1.raw_text = '!1 = !DW_TAG_1(name: "n1", child: !2)'

    n2._target = MDSpecializedNode("DW_TAG_2", {"name": "n2"})
    n2.raw_text = '!2 = !DW_TAG_2(name: "n2")'

    match_result = MatchResult(n1)

    # Test shallow
    output_shallow = format_ascii_tree(match_result, depth=0)
    expected_shallow = '!1 = !DW_TAG_1(name: "n1", child: !2)'
    assert output_shallow == expected_shallow


def test_formatter_deduplicates_revisited_subtrees():
    n1 = MDNode("1")
    n2 = MDNode("2")
    n3 = MDNode("3")
    n4 = MDNode("4")

    n4._target = MDSpecializedNode("DW_TAG_4", {})
    n4.raw_text = "!4 = !DW_TAG_4()"

    n3._target = MDSpecializedNode("DW_TAG_3", {"leaf": n4})
    n3.raw_text = "!3 = !DW_TAG_3(leaf: !4)"

    n2._target = MDSpecializedNode("DW_TAG_2", {"left": n3, "right": n3})
    n2.raw_text = "!2 = !DW_TAG_2(left: !3, right: !3)"

    n1._target = MDSpecializedNode("DW_TAG_1", {"child": n2})
    n1.raw_text = "!1 = !DW_TAG_1(child: !2)"

    output = format_ascii_tree(MatchResult(n1), verbose=True)

    assert output.count("!3 = !DW_TAG_3(leaf: !4)") == 1
    assert "<ref to !3 = DW_TAG_3>" in output


def _build_type_filtering_graph():
    n_file = MDNode("1")
    n_file._target = MDSpecializedNode(
        "DIFile", {"filename": "test.c", "directory": "/tmp"}
    )
    n_file.raw_text = '!1 = !DIFile(filename: "test.c", directory: "/tmp")'

    n_cu = MDNode("3")
    n_cu._target = MDSpecializedNode("DICompileUnit", {"file": n_file})
    n_cu.raw_text = "!3 = distinct !DICompileUnit(file: !1)"

    n_sp = MDNode("2")
    n_sp._target = MDSpecializedNode(
        "DISubprogram", {"name": "foo", "scope": n_file, "file": n_file, "unit": n_cu}
    )
    n_sp.raw_text = (
        '!2 = distinct !DISubprogram(name: "foo", scope: !1, file: !1, unit: !3)'
    )

    n_int = MDNode("4")
    n_int._target = MDSpecializedNode("DIBasicType", {"name": "int", "size": 32})
    n_int.raw_text = '!4 = !DIBasicType(name: "int", size: 32)'

    n_struct = MDNode("6")
    n_member = MDNode("5")
    n_member._target = MDSpecializedNode(
        "DIDerivedType",
        {
            "tag": "DW_TAG_member",
            "name": "val",
            "scope": n_struct,
            "file": n_file,
            "baseType": n_int,
        },
    )
    n_member.raw_text = (
        '!5 = !DIDerivedType(tag: DW_TAG_member, name: "val", '
        "scope: !6, file: !1, baseType: !4)"
    )

    n_elems = MDNode("7")
    n_elems._target = MDGenericTuple([n_member])
    n_elems.raw_text = "!7 = !{!5}"

    n_struct._target = MDSpecializedNode(
        "DICompositeType",
        {
            "tag": "DW_TAG_structure_type",
            "name": "S",
            "file": n_file,
            "elements": n_elems,
        },
    )
    n_struct.raw_text = (
        '!6 = distinct !DICompositeType(tag: DW_TAG_structure_type, name: "S", '
        "file: !1, elements: !7)"
    )

    n_ptr = MDNode("8")
    n_ptr._target = MDSpecializedNode(
        "DIDerivedType", {"tag": "DW_TAG_pointer_type", "baseType": n_struct}
    )
    n_ptr.raw_text = "!8 = !DIDerivedType(tag: DW_TAG_pointer_type, baseType: !6)"

    n_var = MDNode("9")
    n_var._target = MDSpecializedNode(
        "DILocalVariable",
        {"name": "p", "scope": n_sp, "file": n_file, "type": n_ptr},
    )
    n_var.raw_text = '!9 = !DILocalVariable(name: "p", scope: !2, file: !1, type: !8)'

    return n_var


def test_formatter_type_only_prunes_scope_and_file():
    n_var = _build_type_filtering_graph()

    full_output = format_ascii_tree(MatchResult(n_var), type_only=False)
    assert "!2 = distinct !DISubprogram" in full_output
    assert "!1 = !DIFile" in full_output
    assert "!3 = distinct !DICompileUnit" in full_output

    filtered_output = format_ascii_tree(MatchResult(n_var), type_only=True)
    assert "!9 = !DILocalVariable" in filtered_output
    assert "!8 = !DIDerivedType" in filtered_output
    assert "!6 = distinct !DICompositeType" in filtered_output
    assert "!7 = !{!5}" in filtered_output
    assert "!5 = !DIDerivedType" in filtered_output
    assert "!4 = !DIBasicType" in filtered_output
    assert "!2 = distinct !DISubprogram" not in filtered_output
    assert "!1 = !DIFile" not in filtered_output
    assert "!3 = distinct !DICompileUnit" not in filtered_output
    assert "<cycle to !6" not in filtered_output


def test_formatter_type_only_follows_global_variable_expression():
    n_scope = MDNode("1")
    n_scope._target = MDSpecializedNode("DICompileUnit", {})
    n_scope.raw_text = "!1 = distinct !DICompileUnit()"

    n_expr = MDNode("2")
    n_expr._target = MDSpecializedNode("DIExpression", {})
    n_expr.raw_text = "!2 = !DIExpression()"

    n_type = MDNode("3")
    n_type._target = MDSpecializedNode("DIBasicType", {"name": "double"})
    n_type.raw_text = '!3 = !DIBasicType(name: "double")'

    n_gvar = MDNode("4")
    n_gvar._target = MDSpecializedNode(
        "DIGlobalVariable", {"name": "g", "scope": n_scope, "type": n_type}
    )
    n_gvar.raw_text = '!4 = !DIGlobalVariable(name: "g", scope: !1, type: !3)'

    n_gve = MDNode("5")
    n_gve._target = MDSpecializedNode(
        "DIGlobalVariableExpression", {"var": n_gvar, "expr": n_expr}
    )
    n_gve.raw_text = "!5 = !DIGlobalVariableExpression(var: !4, expr: !2)"

    filtered = format_ascii_tree(MatchResult(n_gve), type_only=True)
    assert "!5 = !DIGlobalVariableExpression" in filtered
    assert "!4 = !DIGlobalVariable" in filtered
    assert "!3 = !DIBasicType" in filtered
    assert "!2 = !DIExpression" not in filtered
    assert "!1 = distinct !DICompileUnit" not in filtered


def test_formatter_flat_list_type_only():
    n_var = _build_type_filtering_graph()

    flat_filtered = format_flat_list(MatchResult(n_var), type_only=True)
    lines = flat_filtered.splitlines()
    assert len(lines) == 6
    assert any(line.startswith("!9 = !DILocalVariable") for line in lines)
    assert any(line.startswith("!4 = !DIBasicType") for line in lines)
    assert not any(line.startswith("!1 = !DIFile") for line in lines)
    assert not any(line.startswith("!2 = distinct !DISubprogram") for line in lines)
    assert not any(line.startswith("!3 = distinct !DICompileUnit") for line in lines)
