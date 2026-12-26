"""Remember which packages the user has agreed to run; a package runs commands."""

import json
import os
import tempfile
from pathlib import Path


def _trust_file() -> Path:
    home = os.environ.get("REPROBOX_HOME")
    return (Path(home) if home else Path.home() / ".reprobox") / "trusted.json"


def _read() -> set[str]:
    # Whatever is wrong with the file, asking again is safe.
    try:
        content = json.loads(_trust_file().read_text("utf-8"))
    except (OSError, ValueError, RecursionError):
        return set()
    if not isinstance(content, list) or not all(isinstance(item, str) for item in content):
        return set()
    return set(content)


def is_trusted(digest: str) -> bool:
    return digest in _read()


def add_trust(digest: str) -> None:
    """Trust a package with exactly this content; OSError if that cannot be stored."""
    path = _trust_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(sorted(_read() | {digest}), indent=2)
    # Replaced as a whole, so that an interruption cannot leave half a file.
    handle, name = tempfile.mkstemp(dir=path.parent, prefix="trusted-")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as file:
            file.write(text)
        Path(name).replace(path)
    except BaseException:
        Path(name).unlink(missing_ok=True)
        raise
