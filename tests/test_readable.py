"""How numbers read to a person (``makker.readable``)."""

from __future__ import annotations

import pytest

from makker.readable import MINUS, THIN_SPACE, column, powers


def test_a_power_of_ten_is_written_out_but_not_in_a_name() -> None:
    assert powers("from 5.6e-06 to 1.2E+3") == "from 5.6·10⁻⁶ to 1.2·10³"
    assert powers("an e2e test of case_1e5.csv and 1e5.csv") == (
        "an e2e test of case_1e5.csv and 1e5.csv"
    )


@pytest.mark.parametrize(
    ("values", "written"),
    [
        # The same decimals, enough of them to tell the numbers apart.
        ([2.991, 2.0028, 15.0557], ["2.99", "2.00", "15.06"]),
        ([18.5859, 18.5788, None, 18.1519], ["18.59", "18.58", "", "18.15"]),
        ([-1.5, 3, 0], ["-1.5", "3.0", "0.0"]),
        # The same to the last digit worth showing.
        ([2.132851, 2.132852], ["2.13", "2.13"]),
        # Years, large numbers, and small ones.
        ([2018, 2031], ["2018", "2031"]),
        ([1_100_000, 679_867.4, 0], ["1 100 000", "679 867", "0"]),
        ([0.00261, 0.0023, -4.7e-4], ["2.6·10⁻³", "2.3·10⁻³", "-4.7·10⁻⁴"]),
        ([9.71e-5, 9.74e-5], ["9.71·10⁻⁵", "9.74·10⁻⁵"]),
        ([1.21e9, 1.24e9], ["1.21·10⁹", "1.24·10⁹"]),
        # Of several sizes: each for itself.
        ([0.0012, 1.5, 120], ["0.0012", "1.5", "120"]),
        ([1.2, 1.4, 25_000], ["1.2", "1.4", "25 000"]),
        (
            [0, 185.14, 2018, 12_614.4, -19.1, 0.02249, 0.00001, 2_000_000, 0.9974],
            ["0", "185.1", "2018", "12 614", "-19.1", "0.0225", "1·10⁻⁵", "2·10⁶", "0.997"],
        ),
        ([None, None], ["", ""]),
    ],
)
def test_the_numbers_of_a_column_are_easy_to_compare(values, written) -> None:
    said = [text.replace(THIN_SPACE, " ").replace(MINUS, "-") for text in column(values)]
    assert said == written
