import json
import logging
from pathlib import Path

import pytest

from tests.banner_fake import TERMS, BannerServer
from tests.test_banner_source import build_client
from unf_scrapers import course_code, offering_history
from unf_scrapers.banner_source import Section
from unf_scrapers.offering_history import aggregate, fetch_offerings, fill_rate, main, season_of

SAMPLE = json.loads(
    (Path(__file__).parents[2] / "web" / "public" / "data" / "sample" / "offerings.json").read_text(encoding="utf-8")
)


def section(term: str, enrollment: int, capacity: int, code: str = "MAC 2311", instructors: tuple[str, ...] = ()) -> Section:
    return Section(term, "1", code, instructors, enrollment, capacity, "FTF")


@pytest.mark.parametrize(("term", "season"), [("202410", "spring"), ("202450", "summer"), ("202480", "fall")])
def test_season_of(term: str, season: str) -> None:
    assert season_of(term) == season


def test_season_of_unknown_suffix_raises() -> None:
    with pytest.raises(ValueError):
        season_of("201652")


def test_fill_rate_edge_cases() -> None:
    assert fill_rate([]) is None
    assert fill_rate([section("202480", 0, 0)]) is None
    assert fill_rate([section("202480", 5, 0), section("202480", 15, 30)]) == 0.5
    assert fill_rate([section("202480", 40, 30)]) == 1.0
    assert fill_rate([section("202480", 1, 3)]) == 0.33


def test_maa_4211_is_fall_only() -> None:
    sections = [s for t in TERMS for s in offering_history.fetch_term_sections(build_client(BannerServer()), t)]
    maa = aggregate(sections, set(TERMS))["MAA 4211"]
    assert maa.terms == ("202480", "202580")
    assert maa.seasons == {"fall": 2, "spring": 0, "summer": 0}
    assert maa.instructors_by_term == {"202480": ["Example, Ada L."], "202580": ["Example, Ada L."]}
    assert maa.avg_fill_rate == 0.63


def test_aggregate_details() -> None:
    sections = [
        section("202480", 20, 30, instructors=("B, Bo", "A, Al")),
        section("202480", 10, 30, instructors=("A, Al",)),
        section("202510", 30, 30),
        section("202610", 1, 30, code="CHM 2045L"),
    ]
    result = aggregate(sections, {"202480"})
    assert list(result) == ["CHM 2045L", "MAC 2311"]
    mac = result["MAC 2311"]
    assert mac.instructors_by_term == {"202480": ["A, Al", "B, Bo"], "202510": []}
    assert set(mac.instructors_by_term) == set(mac.terms)
    assert mac.avg_fill_rate == 0.5
    assert result["CHM 2045L"].avg_fill_rate is None


def test_fetch_offerings_uses_only_finished_terms_for_fill_rate() -> None:
    server = BannerServer()
    server.responses["202710"] = {
        "success": True,
        "totalCount": 1,
        "data": [{**server.responses["202610"]["data"][0], "term": "202710", "courseReferenceNumber": "50001", "subjectCourse": "MAA4211"}],
    }
    terms, offerings = fetch_offerings(build_client(server), term_count=2)
    assert [term.code for term in terms] == ["202680", "202710"]
    assert offerings["MAA 4211"].terms == ("202710",)
    assert offerings["MAA 4211"].avg_fill_rate is None


def test_output_is_sorted_and_matches_sample_shape() -> None:
    sections = [s for t in TERMS for s in offering_history.fetch_term_sections(build_client(BannerServer()), t)]
    result = {code: offering.to_json() for code, offering in aggregate(sections, set(TERMS)).items()}
    assert list(result) == sorted(result, key=course_code.parse)
    sample_entry = next(iter(SAMPLE.values()))
    for entry in result.values():
        assert set(entry) == set(sample_entry)
        assert set(entry["seasons"]) == set(sample_entry["seasons"])
        assert set(entry["instructorsByTerm"]) == set(entry["terms"])


def test_main_writes_keyed_json(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    server = BannerServer()
    monkeypatch.setattr(offering_history, "HttpClient", lambda: build_client(server))
    out = tmp_path / "out" / "offerings.json"
    assert main(["--out", str(out), "--terms", "13"]) == 0
    data = json.loads(out.read_text(encoding="utf-8"))
    assert data["MAA 4211"]["terms"] == ["202480", "202580"]
    assert data["MAA 4211"]["seasons"] == {"fall": 2, "spring": 0, "summer": 0}
    assert "terms into" in capsys.readouterr().out


def test_warns_when_no_term_is_finished(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING):
        fetch_offerings(build_client(BannerServer()), term_count=1)
    assert any("No finished" in record.getMessage() for record in caplog.records)
