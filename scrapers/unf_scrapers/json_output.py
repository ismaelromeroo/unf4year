"""Write the generated JSON dataset files."""

import json
import os
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any

PARTIAL_FAILURE_EXIT_CODE = 3
DATA_DIR = Path(__file__).resolve().parents[2] / "web" / "public" / "data"


def _write_temp(path: Path, text: str) -> Path:
    """Write UTF-8 ``text`` to a unique temp file next to ``path`` and return its location."""
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temp_name = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
    except BaseException:
        Path(temp_name).unlink(missing_ok=True)
        raise
    return Path(temp_name)


def write_text_atomic(path: Path, text: str) -> None:
    """Write UTF-8 ``text`` to ``path`` via a unique temp file, creating parent folders."""
    temp = _write_temp(path, text)
    try:
        os.replace(temp, path)
    except BaseException:
        temp.unlink(missing_ok=True)
        raise


def _dump(data: Any) -> str:
    """Serialize ``data`` as pretty JSON with a trailing newline."""
    return json.dumps(data, ensure_ascii=False, indent=2) + "\n"


def write_json(path: Path, data: Any) -> None:
    """Write ``data`` as pretty UTF-8 JSON, atomically, creating parent folders."""
    write_text_atomic(path, _dump(data))


def write_json_files(directory: Path, files: Mapping[str, Any]) -> list[Path]:
    """Write ``{filename: data}`` into ``directory`` as JSON, replacing files in the given order.

    Everything is serialized and staged as temp files first, so a bad payload or write error
    touches no existing file. The final renames are one by one, not atomic as a group: a crash
    mid-way leaves a mix of new and old files, so put the file that signals completeness last.
    """
    texts = {name: _dump(data) for name, data in files.items()}
    targets = [directory / name for name in texts]
    pending: list[tuple[Path, Path]] = []
    try:
        for target, text in zip(targets, texts.values(), strict=True):
            pending.append((_write_temp(target, text), target))
        while pending:
            os.replace(*pending[0])
            pending.pop(0)
    except BaseException:
        for temp, _ in pending:
            temp.unlink(missing_ok=True)
        raise
    return targets
