"""Publish private JSON receipts without replacing previous evidence."""
import json
import os
from pathlib import Path
import tempfile
from typing import Any


def write_json_new(path: str | Path, value: Any) -> None:
    target = Path(path).expanduser()
    require_new_path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=f".{target.name}.", dir=str(target.parent), text=True)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(value, stream, ensure_ascii=False, sort_keys=True, indent=2)
            stream.write("\n")
        # A hard link is the no-clobber commit: unlike os.replace, it fails if
        # another writer created the target after the preflight check.
        os.link(temporary, target)
        os.unlink(temporary)
    except Exception:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass
        raise


def require_new_path(path: Path) -> None:
    if path.exists() or path.is_symlink():
        raise FileExistsError(f"refusing to overwrite existing file: {path}")
