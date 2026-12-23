from overlap_detector import sources
from overlap_detector.engine import BAND_EXACT, BAND_REVIEW, CLUSTER_BANDS, Engine
from overlap_detector.recommend import drift_dimensions
from overlap_detector.tmdl import _lake_key, _parameters, _source_objects, parse_model

from helpers import tmdl_table


def dl_table(name, entity, schema="dbo"):
    return (
        f"table {name}\n\tcolumn Id\n\t\tdataType: int64\n\tcolumn Amt\n\t\tdataType: double\n"
        f"\tmeasure Total = SUM({name}[Amt])\n\tmeasure Cnt = COUNTROWS({name})\n\tmeasure Mx = MAX({name}[Amt])\n"
        f"\tpartition {name} = entity\n\t\tmode: directLake\n\t\tsource\n\t\t\tentityName: {entity}\n"
        f"\t\t\tschemaName: {schema}\n\t\t\texpressionSource: DatabaseQuery\n"
    )


def dl_model(name, entities, expr):
    files = {f"definition/tables/T{i}.tmdl": dl_table(f"T{i}", e) for i, e in enumerate(entities)}
    files["definition/expressions.tmdl"] = expr
    return parse_model(name, "W", files)


def sql_expr(server, db):
    return f'expression DatabaseQuery =\n\t\tlet\n\t\t\tdatabase = Sql.Database("{server}", "{db}")\n\t\tin\n\t\t\tdatabase\n'


def onelake_expr(url):
    return f'expression DatabaseQuery =\n\t\tlet\n\t\t\tSource = AzureStorage.DataLake("{url}", [HierarchicalNavigation=true])\n\t\tin\n\t\t\tSource\n'


def import_model(name, items, db="db1", params=None):
    files = {}
    for i, item in enumerate(items):
        src = f'let S = Sql.Database("srv1", "{db}"), T = S{{[Schema="dbo", Item="{item}"]}}[Data] in T'
        t = tmdl_table(f"T{i}", [("Id", "int64"), ("Amt", "double")],
                       [(f"Total{i}", f"SUM(T{i}[Amt])"), (f"Cnt{i}", f"COUNTROWS(T{i})"), (f"Mx{i}", f"MAX(T{i}[Amt])")], source=src)
        files[f"definition/tables/T{i}.tmdl"] = t
    return parse_model(name, "W", files)


def pair(a, b):
    return Engine([a, b]).pair(0, 1)


# ---- parser pieces -------------------------------------------------------------------------------
def test_parameters_from_shared_expressions_and_let_bindings():
    text = 'expression varServer = "Srv.Fabric.Net" meta [IsParameterQuery = true]\nexpression \'my db\' =\n\t"DbName"\nlet\n\tSchemaName = "dbo",\n'
    p = _parameters(text)
    assert p["varserver"] == "Srv.Fabric.Net" and p["my db"] == "DbName" and p["schemaname"] == "dbo"


def test_navigation_objects_schema_item_and_name_kind_but_not_workspace_navigation():
    text = ('S{[Schema="dbo",Item="Sales_EU"]}[Data]  S{[Item="x"]}[Data]  S{[Name="orders",Kind="Table"]}[Data]  '
            'S{[Name="WS1"]}[Data]  {[Total Sales]}')
    assert _source_objects(text) == {("dbo", "sales_eu"), ("", "x"), ("", "orders")}


def test_onelake_urls_normalise_across_endpoint_variants():
    a = _lake_key("https://msit-onelake.dfs.fabric.microsoft.com/WS-1/LH-1")
    b = _lake_key("https://onelake.dfs.fabric.microsoft.com/ws-1/lh-1/")
    assert a == b == ("onelake", "ws-1/lh-1")


def test_onelake_source_is_captured_with_resolved_parameter():
    expr = 'expression lakeUrl = "https://onelake.dfs.fabric.microsoft.com/w1/l1"\n' + onelake_expr("x").replace('"x"', "lakeUrl")
    card = dl_model("A", ["sales"], expr)
    assert ("onelake", "w1/l1") in card.source_physical


# ---- the cases from the design discussion ---------------------------------------------------------
def test_direct_lake_different_lakehouse_via_sql_endpoint_is_blocked():
    a = dl_model("A", ["sales"], sql_expr("ep1", "lh-AAA"))
    b = dl_model("B", ["sales"], sql_expr("ep1", "lh-BBB"))
    p = pair(a, b)
    assert p.band not in CLUSTER_BANDS and any("physical" in s for s in p.source_conflicts)


def test_direct_lake_different_lakehouse_via_onelake_path_is_blocked():
    a = dl_model("A", ["sales"], onelake_expr("https://onelake.dfs.fabric.microsoft.com/ws1/lhAAA"))
    b = dl_model("B", ["sales"], onelake_expr("https://onelake.dfs.fabric.microsoft.com/ws1/lhBBB"))
    p = pair(a, b)
    assert p.band not in CLUSTER_BANDS and p.source_conflicts and p.band == BAND_REVIEW


def test_same_lakehouse_through_different_onelake_endpoint_spelling_is_not_a_conflict():
    a = dl_model("A", ["sales"], onelake_expr("https://msit-onelake.dfs.fabric.microsoft.com/ws1/lh1"))
    b = dl_model("B", ["sales"], onelake_expr("https://onelake.dfs.fabric.microsoft.com/ws1/lh1"))
    p = pair(a, b)
    assert p.source_conflicts == [] and p.band == BAND_EXACT


def test_same_lakehouse_different_entity_is_blocked():
    a = dl_model("A", ["sales_eu"], sql_expr("ep1", "lh-AAA"))
    b = dl_model("B", ["sales_us"], sql_expr("ep1", "lh-AAA"))
    p = pair(a, b)
    assert p.band not in CLUSTER_BANDS and any("Direct Lake table" in s for s in p.source_conflicts)


def test_trimmed_direct_lake_copy_reading_a_subset_of_entities_is_not_blocked():
    big = dl_model("Big", ["sales", "customers", "budget"], sql_expr("ep1", "lh-AAA"))
    small = dl_model("Small", ["sales", "customers"], sql_expr("ep1", "lh-AAA"))
    assert sources.conflicts(big, small) == []


def test_import_same_server_different_table_or_view_is_blocked():
    a, b = import_model("A", ["sales_eu"]), import_model("B", ["sales_us"])
    p = pair(a, b)
    assert p.band not in CLUSTER_BANDS and any("table/view" in s for s in p.source_conflicts)


def test_import_trimmed_copy_reading_a_subset_of_items_is_not_blocked():
    big, small = import_model("Big", ["sales", "customers", "budget"]), import_model("Small", ["sales", "customers"])
    assert sources.conflicts(big, small) == []


def test_import_different_database_is_blocked():
    assert pair(import_model("A", ["s"], db="dbEU"), import_model("B", ["s"], db="dbUS")).source_conflicts


def test_parameterised_connection_compares_values_not_parameter_names():
    def model(name, db):
        expr = f'expression varServer = "srv1.fabric.microsoft.com"\nexpression varDatabase = "{db}"\n'
        t = tmdl_table("Sales", [("Id", "int64"), ("Amt", "double")],
                       [("Total", "SUM(Sales[Amt])"), ("Cnt", "COUNTROWS(Sales)"), ("Mx", "MAX(Sales[Amt])")],
                       source="Sql.Database(varServer, varDatabase)")
        return parse_model(name, "W", {"definition/tables/Sales.tmdl": t, "definition/expressions.tmdl": expr})

    eu, us, eu2 = model("A", "LakehouseEU"), model("B", "LakehouseUS"), model("C", "LakehouseEU")
    assert eu.source_physical == {("srv1.fabric.microsoft.com", "lakehouseeu")}
    assert pair(eu, us).band not in CLUSTER_BANDS
    assert pair(eu, eu2).source_conflicts == [] and pair(eu, eu2).band == BAND_EXACT


def test_no_evidence_on_one_side_is_never_a_conflict():
    a = import_model("A", ["sales"])
    b = parse_model("B", "W", {"definition/tables/T0.tmdl": tmdl_table("T0", [("Id", "int64")], [("M", "SUM(T0[Id])")], source="Table.FromRows({})")})
    assert sources.conflicts(a, b) == []


def test_source_conflict_is_reported_as_drift_for_a_cluster_member():
    a, b = import_model("A", ["sales_eu"]), import_model("B", ["sales_us"])
    e = Engine([a, b])
    assert any("table/view" in d for d in drift_dimensions(e, 1, 0, e.pair(0, 1)))
