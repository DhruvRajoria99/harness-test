from overlap_detector.selectors import matches, select


def test_matches_name_id_and_workspace_qualified_name_case_insensitively():
    assert matches("revenue model", "Revenue Model")
    assert matches("GOLD/Revenue Model", "Revenue Model", "Gold")
    assert matches("3F2A-9C", "Revenue Model", "Gold", "3f2a-9c")
    assert not matches("Revenue", "Revenue Model")  # whole name must match unless a wildcard says otherwise
    assert not matches("Other/Revenue Model", "Revenue Model", "Gold")
    assert not matches("   ", "Revenue Model")


def test_star_and_question_mark_are_the_only_wildcards():
    assert matches("Revenue*", "Revenue Model") and matches("*Model", "Revenue Model") and matches("Rev?nue Model", "Revenue Model")
    assert not matches("Revenue?", "Revenue Model")
    assert matches("Gold/*", "Anything", "Gold")  # every model of a workspace


def test_brackets_and_parentheses_are_literal():
    name = "Sales [v2] (copy)"
    assert matches("Sales [v2] (copy)", name) and matches("Sales [v2]*", name)
    assert not matches("Sales v2 copy", name)
    assert not matches("Sales [v2", "Sales v2")  # a bracket is not a character class


def test_select_returns_chosen_items_and_the_selectors_that_matched_nothing():
    models = [("Revenue Model", "Gold", "id1"), ("Headcount", "Gold", "id2"), ("Margin", "Gold", "id3")]
    chosen, missing = select(models, ["Revenue*", "id3", "Nope", "gold/Missing"], lambda m: m)
    assert [m[0] for m in chosen] == ["Revenue Model", "Margin"]
    assert missing == ["Nope", "gold/Missing"]


def test_select_keeps_an_item_once_even_if_several_selectors_match():
    chosen, missing = select([("A", "W", "1")], ["A", "a*", "1"], lambda m: m)
    assert len(chosen) == 1 and missing == []
