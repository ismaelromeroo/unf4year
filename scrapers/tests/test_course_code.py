import pytest

from unf_scrapers import course_code


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("MAC2311", "MAC 2311"),
        ("MAC 1147", "MAC 1147"),
        ("mac 2311", "MAC 2311"),
        ("  MAC   2311 ", "MAC 2311"),
        ("MAC\t2311", "MAC 2311"),
        ("MAC\xa02311", "MAC 2311"),
        ("CHM 2045L", "CHM 2045L"),
        ("chm2045l", "CHM 2045L"),
        ("MAC 1105C", "MAC 1105C"),
        ("MAC-2311", "MAC 2311"),
        ("MAC - 2311", "MAC 2311"),
    ],
)
def test_normalize_valid(raw: str, expected: str) -> None:
    assert course_code.normalize(raw) == expected


@pytest.mark.parametrize("raw", ["", "MA 2311", "MAC 231", "MAC 23111", "NUR 49491", "MAC 2311LL", "2311", "MAC \u0662\u0663\u0661\u0661"])
def test_normalize_invalid(raw: str) -> None:
    with pytest.raises(ValueError):
        course_code.normalize(raw)


def test_parse_splits_subject_and_number() -> None:
    assert course_code.parse("chm2045l") == ("CHM", "2045L")


def test_parse_invalid_raises() -> None:
    with pytest.raises(ValueError):
        course_code.parse("nope")
