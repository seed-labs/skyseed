"""The private execution process must import the runner's checkout."""
import pytest

from skyseed.runner.execution_process import assert_same_source


def test_same_source_is_accepted():
    path = "/home/u/skyseed-a/src/skyseed/__init__.py"
    assert_same_source(path, path)


def test_mismatched_source_is_rejected():
    with pytest.raises(RuntimeError, match="point PYTHONPATH"):
        assert_same_source("/home/u/other/src/skyseed/__init__.py",
                           "/home/u/skyseed-a/src/skyseed/__init__.py")


def test_missing_child_source_is_tolerated():
    # Older children do not report their source; absence is not a mismatch.
    assert_same_source(None, "/home/u/skyseed-a/src/skyseed/__init__.py")
