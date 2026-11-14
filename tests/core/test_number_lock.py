"""Unit tests for industrial entity normalization, number-skeleton locks, and boundary-safe matching."""

import pytest

from ffdrive.core.number_lock import (
    NumberLockConflictError,
    are_number_locks_compatible,
    assert_number_locks_compatible,
    contains_normalized_alias,
    extract_number_lock,
    find_alias_matches_in_text,
    infer_kind_for_exact_code,
    normalize_alias,
    normalize_text_for_matching,
)


def test_normalize_alias_collapses_letter_digit_gaps_while_preserving_digit_group_boundaries():
    assert normalize_alias("R-4490") == normalize_alias("R 4490") == normalize_alias("r4490") == "r4490"
    assert normalize_alias("  PA_20  ") == "pa20"
    assert normalize_alias("DOC-2024-01") == "doc2024-01"
    # Adjacent digit groups keep '-' so '12-34' and '123-4' never collide.
    assert normalize_alias("12-34") == "12-34"
    assert normalize_alias("123-4") == "123-4"
    assert normalize_alias("12-34") != normalize_alias("123-4")
    with pytest.raises(ValueError):
        normalize_alias("   ")


def test_extract_number_lock_and_compatibility_guard_sibling_models():
    assert extract_number_lock("Radio 4490") == "4490"
    assert extract_number_lock("Radio 4480") == "4480"
    assert extract_number_lock("Chip X-9") == "9"
    assert extract_number_lock("DOC-2024-01") == "2024-01"
    assert extract_number_lock("DOC-2024-1") == "2024-1"
    assert extract_number_lock("Radio 4490 v2.1") == "4490-2.1"
    assert extract_number_lock("Falcon Radio") is None

    # Sibling numeric models conflict.
    assert not are_number_locks_compatible("4490", "4480")
    assert not are_number_locks_compatible("2024-01", "2024-1")
    with pytest.raises(NumberLockConflictError):
        assert_number_locks_compatible("4490", "4480", label_a="Radio 4490", label_b="Radio 4480")

    # Pure-text codename is compatible with a numbered model.
    assert are_number_locks_compatible(None, "4490")
    assert are_number_locks_compatible("4490", None)
    assert are_number_locks_compatible("4490", "4490")


def test_boundary_safe_alias_matching_prevents_prefix_bleed_and_preserves_prose_spaces():
    chip_x9 = normalize_alias("Chip X9")
    assert contains_normalized_alias(normalize_text_for_matching("Baseband uses Chip X-9 at 120W."), chip_x9)
    assert not contains_normalized_alias(normalize_text_for_matching("Next generation uses Chip X90."), chip_x9)
    assert not contains_normalized_alias(normalize_text_for_matching("Sub-variant Chip X9-1 is deprecated."), chip_x9)

    radio_4490 = normalize_alias("Radio 4490")
    # Prose space before a quantity must NOT turn into a sub-variant hyphen that suppresses the match.
    assert contains_normalized_alias(normalize_text_for_matching("Ordered Radio 4490 2 units for lab."), radio_4490)
    # Explicit hyphenated sub-variant must still be rejected.
    assert not contains_normalized_alias(normalize_text_for_matching("Board Radio 4490-2 is a different rev."), radio_4490)

    # Unicode Latin letters with diacritics count as word characters; adjacent CJK ideographs do not block matching.
    pa20 = normalize_alias("PA-20")
    assert not contains_normalized_alias(normalize_text_for_matching("prépa20 test"), pa20)
    assert contains_normalized_alias(normalize_text_for_matching("射频模块PA-20过热告警"), pa20)

    alias_map = {
        normalize_alias("Chip X9"): 1,
        normalize_alias("Chip X90"): 2,
        normalize_alias("Radio 4490"): 3,
    }
    matched = find_alias_matches_in_text("Radio 4490 upgrades from Chip X9 to Chip X90.", alias_map)
    assert matched == {1, 2, 3}
    only_x90 = find_alias_matches_in_text("Only Chip X90 is installed on this board.", alias_map)
    assert only_x90 == {2}


def test_infer_kind_for_exact_code_recognizes_standard_and_ericsson_doc_numbers():
    assert infer_kind_for_exact_code("DOC-2024-01") == "doc_code"
    assert infer_kind_for_exact_code("SPEC_8812") == "doc_code"
    assert infer_kind_for_exact_code("1/155 19-FGC 101 0490") == "doc_code"
    assert infer_kind_for_exact_code("PA-20") == "part"
    assert infer_kind_for_exact_code("4490") == "part"
