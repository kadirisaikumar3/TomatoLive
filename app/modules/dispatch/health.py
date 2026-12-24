"""Process-local progress probe, independent of the ORM and API."""
import os
from pathlib import Path
from time import monotonic_ns

MAX_AGE_NS = 15_000_000_000


def heartbeat_path() -> Path | None:
    value = os.getenv("DISPATCH_HEARTBEAT_PATH")
    return Path(value) if value else None


def record_progress(path: Path):
    # One writer per container. Readers see either complete timestamp.
    temporary = path.with_suffix(".next")
    temporary.write_text(str(monotonic_ns()), encoding="ascii")
    temporary.replace(path)


def healthy(path: Path | None) -> bool:
    if path is None:
        return False
    try:
        stamp = int(path.read_text(encoding="ascii"))
    except (OSError, ValueError):
        return False
    return 0 <= monotonic_ns() - stamp < MAX_AGE_NS


if __name__ == "__main__":
    raise SystemExit(0 if healthy(heartbeat_path()) else 1)
