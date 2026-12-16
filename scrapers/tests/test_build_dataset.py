import json
from pathlib import Path
from typing import Any

import pytest

from tests.banner_fake import BannerServer
from tests.conftest import FakeSession, make_response
from tests.dataset_fake import ASTATS_URL, MINOR_URL, DatasetFake, happy_script, read_fixture
from tests.rmp_fake import RmpFake
from unf_scrapers import build_dataset, degree_requirements
from unf_scrapers.build_dataset import main, shrink_errors
from unf_scrapers.catalog_source import CATALOG_COURSES_URL, map_courses
from unf_scrapers.dataset_contract import DATASET_FILES, load_dataset_dir, validate_dataset
from unf_scrapers.http_client import HttpClient
from unf_scrapers.json_output import DATA_DIR
from unf_scrapers.offering_history import fetch_offerings
from unf_scrapers.prereq_parser import build_prereqs
from unf_scrapers.rmp_source import departments_by_instructor, find_school_id, instructor_names, match_professors

BUILT_AT = "2026-12-16T12:00:00Z"


class World:
    """The fake servers behind one build, with their request logs."""

    def __init__(self, script: dict | None = None, rmp: RmpFake | None = None) -> None:
        self.banner = BannerServer()
        self.rmp = rmp or RmpFake()
        self.scripted = FakeSession(script if script is not None else happy_script())

    def requests_made(self) -> int:
        """Total requests that reached any fake."""
        return len(self.banner.log) + len(self.rmp.calls) + len(self.scripted.calls)


@pytest.fixture(autouse=True)
def fast_build(monkeypatch: pytest.MonkeyPatch) -> None:
    """Skip the program-index size check and pin the build time."""
    monkeypatch.setattr(degree_requirements, "MIN_INDEX_LINKS", 1)
    monkeypatch.setattr(build_dataset, "utc_now", lambda: BUILT_AT)


def use_world(monkeypatch: pytest.MonkeyPatch, world: World) -> None:
    """Make every HttpClient the build creates talk to ``world`` without pacing or backoff."""
    monkeypatch.setattr(
        build_dataset,
        "HttpClient",
        lambda **kwargs: HttpClient(
            **{**kwargs, "min_interval": 0, "backoff_base": 0},
            session_factory=lambda: DatasetFake(world.banner, world.rmp, world.scripted),
        ),
    )


def run(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, world: World | None = None, *args: str) -> int:
    """Run the CLI into ``tmp_path/out`` with a private cache; returns the exit code."""
    use_world(monkeypatch, world or World())
    return main(["--out", str(tmp_path / "out"), "--cache-dir", str(tmp_path / "cache"), *args])


def read_out(tmp_path: Path, name: str) -> Any:
    """Parse one written file."""
    return json.loads((tmp_path / "out" / f"{name}.json").read_text(encoding="utf-8"))


def snapshot(directory: Path) -> dict[str, bytes]:
    """Every file in ``directory`` with its bytes."""
    return {path.name: path.read_bytes() for path in sorted(directory.glob("*"))} if directory.exists() else {}


def test_happy_path_writes_valid_files_equal_to_module_outputs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    assert run(monkeypatch, tmp_path) == 0
    out = tmp_path / "out"
    assert sorted(path.name for path in out.iterdir()) == sorted(f"{name}.json" for name in DATASET_FILES)
    files = load_dataset_dir(out)
    assert validate_dataset(files) == []

    raw = json.loads(read_fixture("catalog", "courses_slice.json"))
    courses = {course.code: course.to_json() for course in map_courses(raw)}
    assert files["courses"] == courses
    reference = HttpClient(cache_dir=None, min_interval=0, session_factory=BannerServer())
    offerings = {code: offering.to_json() for code, offering in fetch_offerings(reference)[1].items()}
    assert files["offerings"] == offerings
    assert files["prereqs"] == build_prereqs({code: course["description"] for code, course in courses.items()}, None)
    assert [program["id"] for program in files["programs"]] == ["COAS-BSASTA", "MINORAMAT3"]
    assert files["programs"][0] == json.loads(read_fixture("programs", "expected", "COAS-BSASTA.json"))
    rmp_client = HttpClient(cache_dir=None, min_interval=0, session_factory=RmpFake)
    matched = match_professors(rmp_client, find_school_id(rmp_client), instructor_names(offerings), departments_by_instructor(offerings, courses)).matched
    assert files["professors"] == {name: matched[name].to_json() for name in sorted(matched)}

    assert list(files["meta"]) == ["schemaVersion", "sample", "builtAt", "catalogYear", "termsCovered", "counts", "parseReport"]
    assert files["meta"] == {
        "schemaVersion": 1,
        "sample": False,
        "builtAt": BUILT_AT,
        "catalogYear": "2026-2027",
        "termsCovered": ["202350", "202380", "202410", "202450", "202480", "202510", "202550", "202580", "202610", "202650", "202680", "202710"],
        "counts": {"courses": 17, "offerings": 3, "prereqs": 9, "programs": 2, "professors": 2},
        "parseReport": {
            "prereqsParsed": 4,
            "prereqsRaw": 5,
            "prereqParseRate": 4 / 9,
            "unmatchedProfessors": ["Roe, Richard", "Unlisted, Ned Q."],
            "ambiguousProfessors": ["Placeholder, Alan T."],
            "failedPrograms": [],
        },
    }
    summary = capsys.readouterr().out
    assert "17 courses (1 skipped)" in summary and "44.4%" in summary and "Wrote 6 files" in summary


def test_failed_program_page_exits_3_and_is_reported(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    script = {**happy_script(), ("GET", MINOR_URL): [make_response(404)]}
    assert run(monkeypatch, tmp_path, World(script)) == 3
    meta = read_out(tmp_path, "meta")
    assert meta["parseReport"]["failedPrograms"] == [{"url": MINOR_URL, "reason": "HTTP 404"}]
    assert meta["counts"]["programs"] == 1
    assert f"FAILED {MINOR_URL}: HTTP 404" in capsys.readouterr().out


@pytest.mark.parametrize("response", [make_response(500), make_response(200, "[]")], ids=["http-500", "empty-list"])
def test_catalog_failure_keeps_existing_files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, response: Any) -> None:
    assert run(monkeypatch, tmp_path) == 0
    before = snapshot(tmp_path / "out")
    broken = World({**happy_script(), ("GET", CATALOG_COURSES_URL): [response]})
    use_world(monkeypatch, broken)
    assert main(["--out", str(tmp_path / "out"), "--cache-dir", str(tmp_path / "cache2")]) == 1
    assert snapshot(tmp_path / "out") == before
    assert not list((tmp_path / "out").glob("*.tmp"))


def test_banner_failure_writes_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    def invalid_terms(*args: object) -> None:
        raise ValueError("Terms response is not a non-empty list")

    monkeypatch.setattr(build_dataset, "fetch_offerings", invalid_terms)
    assert run(monkeypatch, tmp_path) == 1
    assert not (tmp_path / "out").exists()
    assert "Build failed at offerings" in capsys.readouterr().out


def test_all_programs_failing_writes_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    script = {**happy_script(), ("GET", ASTATS_URL): [make_response(404)], ("GET", MINOR_URL): [make_response(404)]}
    assert run(monkeypatch, tmp_path, World(script)) == 1
    assert not (tmp_path / "out").exists()


def test_missing_rmp_school_suggests_skip_rmp(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr(build_dataset, "find_school_id", lambda client: find_school_id(client, "Nowhere University"))
    assert run(monkeypatch, tmp_path) == 1
    assert not (tmp_path / "out").exists()
    assert "--skip-rmp" in capsys.readouterr().out


def test_failed_rmp_lookups_exit_3_and_are_unmatched(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert run(monkeypatch, tmp_path, World(rmp=RmpFake(failing_last_names=frozenset({"sample"})))) == 3
    report = read_out(tmp_path, "meta")["parseReport"]
    assert "Sample, Grace B." in report["unmatchedProfessors"]
    assert "Sample, Grace B." not in read_out(tmp_path, "professors")


def test_skip_rmp_keeps_existing_professors_without_calls(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert run(monkeypatch, tmp_path) == 0
    first = snapshot(tmp_path / "out")
    strict = World(rmp=RmpFake(strict=True))
    use_world(monkeypatch, strict)
    assert main(["--out", str(tmp_path / "out"), "--cache-dir", str(tmp_path / "cache"), "--skip-rmp"]) == 0
    assert snapshot(tmp_path / "out") == first
    assert strict.rmp.calls == []


def test_skip_rmp_without_existing_file_reports_everyone_unmatched(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    strict = World(rmp=RmpFake(strict=True))
    assert run(monkeypatch, tmp_path, strict, "--skip-rmp") == 0
    assert read_out(tmp_path, "professors") == {}
    report = read_out(tmp_path, "meta")["parseReport"]
    assert len(report["unmatchedProfessors"]) == 5 and report["ambiguousProfessors"] == []


def test_contract_violation_writes_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr(build_dataset, "build_prereqs", lambda descriptions, banner: {"MAC 2311": {"and": []}})
    assert run(monkeypatch, tmp_path) == 1
    assert not (tmp_path / "out").exists()
    assert "prereqs[MAC 2311]" in capsys.readouterr().out


def test_shrink_guard_blocks_unless_forced(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    out = tmp_path / "out"
    out.mkdir()
    previous = json.dumps({"counts": {"courses": 100}})
    (out / "meta.json").write_text(previous, encoding="utf-8")
    assert run(monkeypatch, tmp_path) == 1
    assert snapshot(out) == {"meta.json": previous.encode()}
    assert run(monkeypatch, tmp_path, None, "--force") == 0
    assert read_out(tmp_path, "meta")["counts"]["courses"] == 17


def test_shrink_errors_tolerates_odd_previous_meta() -> None:
    meta = {"counts": {"courses": 8}}
    assert shrink_errors(None, meta) == [] and shrink_errors({"counts": 5}, meta) == []
    assert shrink_errors({"counts": {"courses": 10}}, meta) == []
    assert len(shrink_errors({"counts": {"courses": 11}}, meta)) == 1


def test_offline_rebuild_matches_online_build_without_requests(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert run(monkeypatch, tmp_path) == 0
    online = load_dataset_dir(tmp_path / "out")
    monkeypatch.setattr(build_dataset, "utc_now", lambda: "2027-01-01T00:00:00Z")
    silent = World(rmp=RmpFake(strict=True))
    silent.scripted = FakeSession(strict=True)
    use_world(monkeypatch, silent)
    assert main(["--out", str(tmp_path / "out2"), "--cache-dir", str(tmp_path / "cache"), "--offline"]) == 0
    offline = load_dataset_dir(tmp_path / "out2")
    assert offline["meta"].pop("builtAt") == "2027-01-01T00:00:00Z"
    online["meta"].pop("builtAt")
    assert offline == online
    assert silent.requests_made() == 0


def test_offline_with_empty_cache_fails_without_requests(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    world = World()
    assert run(monkeypatch, tmp_path, world, "--offline") == 1
    assert world.requests_made() == 0
    assert "Build failed at catalog" in capsys.readouterr().out


@pytest.mark.parametrize(
    "args",
    [["--terms", "0"], ["--terms", "x"], ["--catalog-year", "2026-2028"], ["--catalog-year", "abc"], ["--out", str(DATA_DIR / "sample")], ["--bogus"]],
)
def test_bad_arguments_exit_2(args: list[str]) -> None:
    with pytest.raises(SystemExit) as stop:
        main(args)
    assert stop.value.code == 2
