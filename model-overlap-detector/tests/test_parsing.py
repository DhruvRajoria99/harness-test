from overlap_detector.dax import extract, tokenize
from overlap_detector.tmdl import parse_model, parse_relationships, parse_table

from helpers import make_model


def test_comment_does_not_swallow_rest_of_measure():
    # the original joined lines with spaces first, so a mid-expression // comment hid everything after it
    toks = tokenize("VAR x = 1 // note\nRETURN x + [Total]")
    assert ("r", "[total]") in toks and ("k", "return") in toks


def test_var_rename_whitespace_and_case_insensitive():
    a = extract("VAR _a = SUM(Sales[Amt]) RETURN _a * 2")
    b = extract("var   Other =\n  sum( SALES[amt] )\nreturn Other*2")
    assert a.digest == b.digest


def test_qualified_refs_become_single_tokens():
    toks = tokenize("CALCULATE(SUM('Dim Date'[Year]), Sales[Flag] = \"Y\")")
    assert ("r", "dim date[year]") in toks and ("r", "sales[flag]") in toks


def test_renamed_table_keeps_shape_but_not_digest():
    a = extract("SUM(Sales[Amt]) / COUNTROWS(Sales)")
    b = extract("SUM(Revenue[Amt]) / COUNTROWS(Revenue)")
    assert a.digest != b.digest and a.shape_digest == b.shape_digest


def test_different_logic_differs():
    assert extract("SUM(T[x])").digest != extract("AVERAGE(T[x])").digest


def test_measure_forms_and_doc_comments():
    text = (
        "table T\n"
        "\t/// Sum of x\n"
        "\tmeasure A = SUM(T[x])\n"
        "\t\tformatString: 0\n"
        "\tmeasure B =\n\t\t\tVAR v = 1 // c\n\t\t\tRETURN v + 1\n"
        "\tmeasure 'C d' = ```\n\t\t\tSUM(T[y])\n\t\t\t```\n"
        "\t\tdisplayFolder: F\n"
        "\tcolumn x\n\t\tdataType: int64\n"
    )
    t = parse_table(text)
    assert [m.name for m in t.measures] == ["A", "B", "C d"]
    assert t.measures[0].description == "Sum of x"
    assert "// c" in t.measures[1].dax and "RETURN" in t.measures[1].dax
    assert t.measures[2].dax == "SUM(T[y])"
    assert t.columns[0].data_type == "int64"


def test_calculated_column_and_partition_modes():
    text = (
        "table T\n\tcolumn Net = [a] - [b]\n\t\tdataType: double\n"
        "\tpartition T = entity\n\t\tmode: directLake\n\t\tsource\n\t\t\tentityName: Orders\n\t\t\tschemaName: dbo\n"
    )
    t = parse_table(text)
    assert t.columns[0].expression == "[a] - [b]"
    assert (t.partitions[0].mode, t.partitions[0].entity, t.partitions[0].schema) == ("directlake", "orders", "dbo")


def test_entity_partition_defaults_to_direct_lake():
    t = parse_table("table T\n\tpartition T = entity\n\t\tsource\n\t\t\tentityName: x\n")
    assert t.partitions[0].mode == "directlake"


def test_relationships_normalised_and_direction_free():
    rels = parse_relationships(
        "relationship r1\n\tfromColumn: 'Fact Sales'.'Date Key'\n\ttoColumn: 'Dim Date'.'Date Key'\n\tisActive: false\n"
    )
    assert rels[0].active is False
    assert rels[0].key == parse_relationships(
        "relationship r\n\tfromColumn: 'Dim Date'.'DateKey'\n\ttoColumn: 'Fact Sales'.'Date_Key'\n"
    )[0].key


def test_physical_source_ignores_commented_out_m_and_urls():
    live = make_model("A", "W", {"T": ([("c", "int64")], [])}, source='Sql.Database("prod-srv", "sales")')
    assert live.source_physical == {("prod-srv", "sales")}
    commented = parse_model(
        "B", "W",
        {"definition/tables/T.tmdl": 'table T\n\tpartition T = m\n\t\tsource =\n\t\t\t// Sql.Database("old", "db")\n\t\t\tlet S = Web.Contents("https://x.y/z") in S\n'},
    )  # fmt: skip
    assert commented.source_physical == set()


def test_rls_calc_group_and_system_flags():
    m = parse_model(
        "Report Usage Metrics Model", "W",
        {"definition/tables/T.tmdl": "table T\n\tcalculationGroup\n", "definition/roles/R.tmdl": "role R\n\ttablePermission T = [x] > 1\n"},
    )  # fmt: skip
    assert m.has_rls and m.has_calc_groups and m.system_generated


def test_parameterised_connection_generic_names_not_evidence():
    card = make_model("A", "W", {"T": ([("c", "int64")], [])}, source="Sql.Database(Server, Database)")
    assert card.source_physical == set()
