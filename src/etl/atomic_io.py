import os
import tempfile
from pathlib import Path
from typing import Callable


def _atomic_write(target_path: Path | str, write_fn: Callable[[Path], None]) -> None:
    """Write via a hidden sibling temp file and atomically swap into place."""
    target = Path(target_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{target.name}.",
        suffix=".tmp",
        dir=target.parent,
    )
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        write_fn(tmp_path)
        os.replace(tmp_path, target)
    except BaseException:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def write_csv_atomic(df, target_path: Path | str, **kwargs) -> None:
    """Atomically write a DataFrame to CSV."""
    _atomic_write(target_path, lambda tmp: df.to_csv(tmp, **kwargs))


def write_parquet_atomic(df, target_path: Path | str, **kwargs) -> None:
    """Atomically write a DataFrame to Parquet."""
    _atomic_write(target_path, lambda tmp: df.to_parquet(tmp, **kwargs))


def write_text_atomic(
    target_path: Path | str, content: str, encoding: str = "utf-8"
) -> None:
    """Atomically write UTF-8 text to a file."""
    _atomic_write(
        target_path, lambda tmp: tmp.write_text(content, encoding=encoding)
    )
