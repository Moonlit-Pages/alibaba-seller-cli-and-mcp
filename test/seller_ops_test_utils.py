"""Test helpers for seller-ops resources."""

from contextlib import contextmanager
import tempfile
from pathlib import Path

from seller_ops.store import Store


def symlinks_supported():
    """Return whether this OS user may create a symbolic link in a temp dir."""
    try:
        with tempfile.TemporaryDirectory() as home:
            target = Path(home) / "target"
            link = Path(home) / "link"
            target.write_text("x", encoding="utf-8")
            try:
                link.symlink_to(target)
            except (OSError, NotImplementedError):
                return False
            return link.is_symlink()
    except OSError:
        return False


@contextmanager
def temporary_seller_ops_home(test_case):
    """Assert every Store is closed before TemporaryDirectory removes its DB."""
    with tempfile.TemporaryDirectory() as home:
        yield home
        test_case.assertEqual(Store.open_database_paths(home), [])
