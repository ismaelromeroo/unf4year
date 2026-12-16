import json
import os
from pathlib import Path

import pytest

from unf_scrapers import json_output
from unf_scrapers.json_output import write_json_files


def test_write_json_files_writes_in_order(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    renamed: list[str] = []
    real_replace = os.replace

    def spy(source: Path, target: Path) -> None:
        renamed.append(Path(target).name)
        real_replace(source, target)

    monkeypatch.setattr(json_output.os, "replace", spy)
    written = write_json_files(tmp_path / "data", {"a.json": {"x": 1}, "meta.json": [2]})
    assert [path.name for path in written] == ["a.json", "meta.json"]
    assert renamed == ["a.json", "meta.json"]
    assert json.loads((tmp_path / "data" / "meta.json").read_text(encoding="utf-8")) == [2]
    assert sorted(path.name for path in (tmp_path / "data").iterdir()) == ["a.json", "meta.json"]


def test_unserializable_payload_touches_no_file(tmp_path: Path) -> None:
    (tmp_path / "a.json").write_text("old", encoding="utf-8")
    with pytest.raises(TypeError):
        write_json_files(tmp_path, {"a.json": {}, "b.json": object()})
    assert [path.name for path in tmp_path.iterdir()] == ["a.json"]
    assert (tmp_path / "a.json").read_text(encoding="utf-8") == "old"


def test_failed_rename_cleans_temps_and_keeps_old_meta(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "meta.json").write_text("old", encoding="utf-8")
    real_replace = os.replace
    calls: list[int] = []

    def flaky_replace(source: Path, target: Path) -> None:
        calls.append(1)
        if len(calls) == 3:
            raise OSError("disk full")
        real_replace(source, target)

    monkeypatch.setattr(json_output.os, "replace", flaky_replace)
    with pytest.raises(OSError):
        write_json_files(tmp_path, {"a.json": 1, "b.json": 2, "meta.json": 3})
    assert sorted(path.name for path in tmp_path.iterdir()) == ["a.json", "b.json", "meta.json"]
    assert (tmp_path / "meta.json").read_text(encoding="utf-8") == "old"
