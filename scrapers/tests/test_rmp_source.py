import json
from pathlib import Path

import pytest

from tests.rmp_fake import UNF_SCHOOL_ID, RmpFake, load_fixture
from unf_scrapers import rmp_source
from unf_scrapers.http_client import HttpClient
from unf_scrapers.rmp_source import (
    Ambiguous,
    BannerName,
    RmpTeacher,
    department_overlap,
    find_school_id,
    first_name_tier,
    main,
    match_name,
    match_professors,
    match_report,
    normalize_name,
    parse_banner_name,
    parse_teacher,
    resolve_conflicts,
    search_teachers,
)

SAMPLE_PROFESSORS = Path(__file__).parents[2] / "web" / "public" / "data" / "sample" / "professors.json"


def make_client(fake: RmpFake, cache_dir: Path | None = None) -> HttpClient:
    return HttpClient(cache_dir=cache_dir, min_interval=0, session_factory=lambda: fake)


def teacher(rmp_id: str = "x", legacy_id: int = 1, first: str = "Ada", last: str = "Example", department: str = "Mathematics") -> RmpTeacher:
    return RmpTeacher(rmp_id, legacy_id, first, last, department, 4.0, 3.0, 5, 80.0)


# --- names ---


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Example, Ada L.", BannerName("Example", "Ada")),
        ("Smith, Mary Ann B.", BannerName("Smith", "Mary")),
        ("Garcia-Lopez, Maria", BannerName("Garcia-Lopez", "Maria")),
        ("L., Ada", BannerName("L.", "Ada")),
        ("Example Ada", None),
        ("Example, A.", None),
        ("Example,", None),
        (", Ada", None),
    ],
)
def test_parse_banner_name(raw: str, expected: BannerName | None) -> None:
    assert parse_banner_name(raw) == expected


def test_normalize_name() -> None:
    assert normalize_name("  José O'Neil-Smith 3rd ") == "joseoneilsmith3rd"


# --- school and teacher fetching ---


def test_find_school_id_ignores_decoys() -> None:
    assert find_school_id(make_client(RmpFake())) == UNF_SCHOOL_ID


def test_find_school_id_raises_when_not_exactly_one() -> None:
    with pytest.raises(ValueError):
        find_school_id(make_client(RmpFake()), name="Nowhere University")
    with pytest.raises(ValueError):
        find_school_id(make_client(RmpFake()), name="University of North Florida", state="XX")


def test_search_teachers_follows_pages_and_filters_school() -> None:
    fake = RmpFake()
    found = search_teachers(make_client(fake), UNF_SCHOOL_ID, "Pages")
    assert [t.legacy_id for t in found] == [9200000, 9200001, 9200009]
    assert [call["variables"]["after"] for call in fake.calls] == [None, "page-1"]
    assert [t.legacy_id for t in search_teachers(make_client(fake), UNF_SCHOOL_ID, "Example")] == [9100001]


def test_search_teachers_stops_on_repeating_cursor() -> None:
    fake = RmpFake()
    found = search_teachers(make_client(fake), UNF_SCHOOL_ID, "Loop")
    assert len(found) == 1 and len(fake.calls) == 2


def test_search_teachers_caps_pages() -> None:
    fake = RmpFake()
    assert search_teachers(make_client(fake), UNF_SCHOOL_ID, "Endless") == []
    assert len(fake.calls) == rmp_source.MAX_PAGES


def test_search_teachers_skips_fallback_results() -> None:
    assert search_teachers(make_client(RmpFake()), UNF_SCHOOL_ID, "Fallback") == []


def test_graphql_errors_are_not_cached(tmp_path: Path) -> None:
    fake = RmpFake(failing_last_names=frozenset({"example"}))
    with pytest.raises(ValueError):
        search_teachers(make_client(fake, tmp_path), UNF_SCHOOL_ID, "Example")
    assert list(tmp_path.glob("*.json")) == []


def test_parse_teacher_cleans_values() -> None:
    node = load_fixture("teachers_example.json")[0]["data"]["newSearch"]["teachers"]["edges"][0]["node"]
    parsed = parse_teacher(node)
    assert (parsed.avg_rating, parsed.avg_difficulty) == (4.5, 3.2)
    assert parse_teacher({**node, "wouldTakeAgainPercent": -1}).would_take_again_percent is None
    unrated = parse_teacher({**node, "numRatings": 0, "avgRating": 0, "avgDifficulty": 0, "wouldTakeAgainPercent": 0})
    assert (unrated.avg_rating, unrated.avg_difficulty, unrated.would_take_again_percent) == (None, None, None)


def test_to_json_keys_match_sample_professors() -> None:
    sample = next(iter(json.loads(SAMPLE_PROFESSORS.read_text(encoding="utf-8")).values()))
    assert list(teacher().to_json()) == list(sample)


# --- matching ---


def test_first_name_tiers() -> None:
    assert first_name_tier("Ada", "ada") == 3
    assert first_name_tier("Gregory", "Greg") == 2
    assert first_name_tier("Al", "Alan") == 1
    assert first_name_tier("Alan", "Albert") == 1
    assert first_name_tier("Ada", "Ben") == 0


def test_department_overlap_ignores_stopwords() -> None:
    assert department_overlap("Mathematics & Statistics", "Mathematics")
    assert department_overlap("Education", "education")
    assert not department_overlap("College of Arts and Sciences", "School of Music")


def test_match_name_exact_and_prefix() -> None:
    assert match_name(BannerName("Example", "Ada"), [teacher()], []) == teacher()
    assert match_name(BannerName("Example", "Adalyn"), [teacher()], []) == teacher()


def test_match_name_initial_needs_department() -> None:
    albert = teacher(first="Albert", department="Computing")
    banner = BannerName("Example", "Alan")
    assert match_name(banner, [albert], []) == Ambiguous((albert,))
    assert match_name(banner, [albert], ["School of Computing"]) == albert


def test_match_name_different_first_name_or_no_results() -> None:
    assert match_name(BannerName("Example", "Ben"), [teacher()], []) is None
    assert match_name(BannerName("Example", "Ada"), [], []) is None


def test_match_name_duplicates_ambiguous_until_department_breaks_tie() -> None:
    bio, chem = teacher("a", 1, "Sam", "Dupe", "Biology"), teacher("b", 2, "Sam", "Dupe", "Chemistry")
    banner = BannerName("Dupe", "Sam")
    assert match_name(banner, [bio, chem], []) == Ambiguous((bio, chem))
    assert match_name(banner, [bio, chem], ["Biology"]) == bio
    assert match_name(banner, [bio, chem], ["Biology", "Chemistry"]) == Ambiguous((bio, chem))


def test_match_name_compound_last_name_ranks_below_exact() -> None:
    compound = teacher("c", 3, "Maria", "Garcia-Lopez", "Nursing")
    banner = BannerName("Garcia", "Maria")
    assert match_name(banner, [compound], ["Nursing"]) == compound
    exact = teacher("d", 4, "Maria", "Garcia", "Nursing")
    assert match_name(banner, [compound, exact], ["Nursing"]) == exact


def test_match_name_compound_last_name_needs_department_overlap() -> None:
    compound = teacher("c", 3, "Maria", "Garcia-Lopez", "Nursing")
    assert match_name(BannerName("Garcia", "Maria"), [compound], []) is None
    assert match_name(BannerName("Garcia", "Maria"), [compound], ["Music"]) is None


def test_generic_words_do_not_make_departments_overlap() -> None:
    assert not department_overlap("Computer Science", "Political Science")
    assert not department_overlap("Health Sciences", "Public Health Studies")
    assert department_overlap("Computer Science", "School of Computer Science and Engineering")
    assert department_overlap("Mathematics & Statistics", "Mathematics")


def test_wrong_department_cannot_promote_initial_only_match() -> None:
    politics = teacher(first="Albert", last="Placeholder", department="Political Science")
    banner = BannerName("Placeholder", "Alan")
    assert match_name(banner, [politics], ["Computer Science"]) == Ambiguous((politics,))


def test_same_name_profiles_stay_ambiguous_with_unrelated_department() -> None:
    politics = teacher("a", 1, "Sam", "Dupe", "Political Science")
    biology = teacher("b", 2, "Sam", "Dupe", "Biology")
    assert match_name(BannerName("Dupe", "Sam"), [politics, biology], ["Computer Science"]) == Ambiguous((politics, biology))


def test_resolve_conflicts_keeps_single_best_claim() -> None:
    shared = teacher(first="Ada")
    names = {"Example, Ada": BannerName("Example", "Ada"), "Example, Adam": BannerName("Example", "Adam")}
    kept, ambiguous = resolve_conflicts({"Example, Ada": shared, "Example, Adam": shared}, names)
    assert kept == {"Example, Ada": shared}
    assert ambiguous == {"Example, Adam": (1,)}


def test_resolve_conflicts_tie_makes_all_ambiguous() -> None:
    shared = teacher()
    names = {"Example, Ada": BannerName("Example", "Ada"), "Example, Ada L.": BannerName("Example", "Ada")}
    kept, ambiguous = resolve_conflicts({name: shared for name in names}, names)
    assert kept == {} and set(ambiguous) == set(names)


NAMES = [
    "Example, Ada L.",
    "Sample, Gregory P.",
    "Placeholder, Alan T.",
    "Stub, Ben",
    "Dupe, Sam",
    "Twin, Pat",
    "Garcia, Maria",
    "Nobody, Nemo",
    "Broken Name",
    "Another, Ada",
]


def test_every_name_lands_in_exactly_one_bucket() -> None:
    departments = {"Dupe, Sam": {"Biology"}, "Placeholder, Alan T.": {"Computing"}, "Garcia, Maria": {"Nursing"}}
    result = match_professors(make_client(RmpFake()), UNF_SCHOOL_ID, NAMES, departments)
    assert set(result.matched) == {"Example, Ada L.", "Sample, Gregory P.", "Placeholder, Alan T.", "Stub, Ben", "Dupe, Sam", "Garcia, Maria"}
    assert set(result.ambiguous) == {"Twin, Pat"}
    assert result.ambiguous["Twin, Pat"] == (9100008, 9100009)
    assert set(result.unmatched) == {"Nobody, Nemo", "Broken Name", "Another, Ada"}
    assert result.failed == ()
    buckets = [set(result.matched), set(result.ambiguous), set(result.unmatched)]
    assert sum(len(bucket) for bucket in buckets) == len(set().union(*buckets)) == len(NAMES)
    assert match_report(result) == {
        "unmatchedProfessors": ["Another, Ada", "Broken Name", "Nobody, Nemo"],
        "ambiguousProfessors": ["Twin, Pat"],
    }


def test_one_request_per_last_name_and_cache_serves_a_rerun(tmp_path: Path) -> None:
    fake = RmpFake()
    names = ["Example, Ada L.", "Example, Ben"]
    first = match_professors(make_client(fake, tmp_path), UNF_SCHOOL_ID, names, {})
    assert len(fake.calls) == 1
    again = match_professors(make_client(RmpFake(strict=True), tmp_path), UNF_SCHOOL_ID, names, {})
    assert again == first


@pytest.mark.parametrize("last_name", ["Nullschool", "Nonum"])
def test_malformed_response_counts_as_failed(last_name: str) -> None:
    result = match_professors(make_client(RmpFake()), UNF_SCHOOL_ID, [f"{last_name}, Ada", "Example, Ada"], {})
    assert result.failed == (f"{last_name}, Ada",)
    assert set(result.matched) == {"Example, Ada"}


def test_failed_lookup_goes_to_failed_and_unmatched(tmp_path: Path) -> None:
    fake = RmpFake(failing_last_names=frozenset({"sample"}))
    result = match_professors(make_client(fake, tmp_path), UNF_SCHOOL_ID, ["Sample, Greg", "Example, Ada"], {})
    assert result.failed == ("Sample, Greg",)
    assert result.unmatched == ("Sample, Greg",)
    assert set(result.matched) == {"Example, Ada"}
    assert list(tmp_path.glob("*.json")) != [] and len(fake.calls) == 2


# --- CLI ---


def write_inputs(tmp_path: Path, instructors: list[str]) -> list[str]:
    offerings = {"MAC 1147": {"instructorsByTerm": {"202480": instructors}}}
    (tmp_path / "offerings.json").write_text(json.dumps(offerings), encoding="utf-8")
    (tmp_path / "courses.json").write_text(json.dumps({"MAC 1147": {"department": "Mathematics & Statistics"}}), encoding="utf-8")
    return ["--offerings", str(tmp_path / "offerings.json"), "--courses", str(tmp_path / "courses.json"),
            "--out", str(tmp_path / "professors.json"), "--report", str(tmp_path / "report.json")]


def patch_client(monkeypatch: pytest.MonkeyPatch, fake: RmpFake) -> None:
    monkeypatch.setattr(rmp_source, "HttpClient", lambda **kwargs: HttpClient(cache_dir=None, min_interval=0, session_factory=lambda: fake))


def test_main_writes_professors_and_report(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    args = write_inputs(tmp_path, ["Example, Ada L.", "Twin, Pat", "Nobody, Nemo"])
    patch_client(monkeypatch, RmpFake())
    assert main(args) == 0
    professors = json.loads((tmp_path / "professors.json").read_text(encoding="utf-8"))
    assert list(professors) == ["Example, Ada L."] and professors["Example, Ada L."]["legacyId"] == 9100001
    assert json.loads((tmp_path / "report.json").read_text(encoding="utf-8")) == {
        "unmatchedProfessors": ["Nobody, Nemo"],
        "ambiguousProfessors": ["Twin, Pat"],
    }
    out = capsys.readouterr().out
    assert "1 matched" in out and "9100008, 9100009" in out


def test_main_exits_1_without_writing_when_school_missing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    args = write_inputs(tmp_path, ["Example, Ada L."])
    monkeypatch.setattr(rmp_source, "find_school_id", lambda client: find_school_id(client, "Nowhere University"))
    patch_client(monkeypatch, RmpFake())
    assert main(args) == 1
    assert not (tmp_path / "professors.json").exists()


def test_main_exits_3_on_failed_lookup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    args = write_inputs(tmp_path, ["Example, Ada L.", "Sample, Greg"])
    patch_client(monkeypatch, RmpFake(failing_last_names=frozenset({"sample"})))
    assert main(args) == 3
    assert list(json.loads((tmp_path / "professors.json").read_text(encoding="utf-8"))) == ["Example, Ada L."]


def test_main_keeps_existing_file_when_every_lookup_failed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    args = write_inputs(tmp_path, ["Sample, Greg"])
    (tmp_path / "professors.json").write_text('{"keep": true}', encoding="utf-8")
    patch_client(monkeypatch, RmpFake(failing_last_names=frozenset({"sample"})))
    assert main(args) == 3
    assert (tmp_path / "professors.json").read_text(encoding="utf-8") == '{"keep": true}'


def test_main_keeps_existing_file_when_nothing_matched(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    args = write_inputs(tmp_path, ["Nobody, Nemo"])
    (tmp_path / "professors.json").write_text('{"keep": true}', encoding="utf-8")
    patch_client(monkeypatch, RmpFake())
    assert main(args) == 1
    assert (tmp_path / "professors.json").read_text(encoding="utf-8") == '{"keep": true}'


def test_main_exits_1_on_empty_offerings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    args = write_inputs(tmp_path, [])
    patch_client(monkeypatch, RmpFake(strict=True))
    assert main(args) == 1
    assert not (tmp_path / "professors.json").exists()


def test_main_exits_2_when_explicit_courses_file_is_missing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    args = write_inputs(tmp_path, ["Example, Ada L."])
    (tmp_path / "courses.json").unlink()
    patch_client(monkeypatch, RmpFake(strict=True))
    assert main(args) == 2
    assert not (tmp_path / "professors.json").exists()


def test_main_picks_up_default_courses_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    args = write_inputs(tmp_path, ["Placeholder, Alan T."])
    args = args[:2] + args[4:]  # drop --courses
    monkeypatch.setattr(rmp_source, "DATA_DIR", tmp_path)
    patch_client(monkeypatch, RmpFake())
    (tmp_path / "courses.json").write_text(json.dumps({"MAC 1147": {"department": "Computing"}}), encoding="utf-8")
    assert main(args) == 0
    assert "Placeholder, Alan T." in json.loads((tmp_path / "professors.json").read_text(encoding="utf-8"))
