import sys
from pathlib import Path

# The tests package is at the root of the zou repository, not in the zou
# package. Add the repository root to sys.path, so that Python can import
# "tests.base" from all working directories.
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from tests.base import ApiDBTestCase, ApiTestCase  # noqa: E402

__all__ = ["ApiTestCase", "ApiDBTestCase"]
