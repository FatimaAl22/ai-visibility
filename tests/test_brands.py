"""2. Brand matching: whole words, joint mentions, position."""
from aivis.matching import find_brand, joint_partners, position_of


def test_whole_word_match_ignores_case():
    assert find_brand("zaka", ["ZAKA AI"]) == (1, "ZAKA AI")
    assert find_brand("zaka", ["Zaka Inc."]) == (1, "Zaka Inc.")


def test_no_match_inside_a_longer_word():
    assert find_brand("acme", ["Acmes", "Acmetech"]) == (None, None)


def test_spaces_in_the_name_match_any_spacing():
    assert find_brand("bright path", ["Bright   Path Academy"])[0] == 1


def test_position_is_the_first_listed_match():
    brands = ["CodeNest", "Data Forge", "BrightPath", "BrightPath Online"]
    assert position_of(["brightpath"], brands) == 3
    assert position_of(["nobody"], brands) is None


def test_any_of_several_names_matches():
    assert position_of(["brightpath", "bright path"], ["CodeNest", "Bright Path"]) == 2


def test_joint_mention_names_the_partner():
    assert joint_partners("zaka", "AUB + ZAKA") == ["AUB"]
    assert joint_partners("zaka", "ZAKA / AUB") == ["AUB"]
    assert joint_partners("zaka", "AUB (in partnership with ZAKA)") == ["AUB"]


def test_our_name_alone_is_not_a_joint_mention():
    assert joint_partners("zaka", "ZAKA AI") == []
    assert joint_partners("zaka", "ZAKA (Beirut)") == []


def test_joint_mention_of_someone_else_is_not_ours():
    assert joint_partners("zaka", "AUB + LAU") == []


def test_joint_mention_counts_as_our_position():
    # The joint string contains our name as a whole word, so it is our position.
    assert find_brand("zaka", ["CodeNest", "AUB + ZAKA"]) == (2, "AUB + ZAKA")
