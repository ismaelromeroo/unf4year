"""Write the generated JSON dataset files."""

import json
import os
from pathlib import Path
from typing import Any

DATA_DIR = Path(__file__).resolve().parents[2] / "web" / "public" / "data"


def write_json(path: Path, data: Any) -> None:
    """Write ``data`` as pretty UTF-8 JSON, atomically, creating parent folders."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = path.with_name(path.name + ".tmp")
    text = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    temp_path.write_text(text, encoding="utf-8", newline="\n")
    os.replace(temp_path, path)
