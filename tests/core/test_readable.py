"""Numbers as people read them: the same in the command line, the processing log and the app."""

from ffdrive.core.readable import clock, size


def test_sizes_are_in_powers_of_1000_with_one_decimal():
    assert size(1_044_000_000) == "1.0 GB" and size(999) == "999.0 B" and size(2_500_000_000_000) == "2.5 TB"


def test_times_are_mm_ss_or_h_mm_ss_from_one_hour():
    assert clock(2530) == "42:10" and clock(3725) == "1:02:05" and clock(65.9) == "01:05"
