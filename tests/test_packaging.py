import tomllib
import unittest

from tests.helpers import REPO


class TestPackageData(unittest.TestCase):
    def test_every_data_file_ships_with_the_package(self):
        """A file the code reads that is missing here works from the repository and crashes when installed."""
        patterns = tomllib.loads((REPO / "pyproject.toml").read_text())["tool"]["setuptools"]["package-data"]["irona"]
        root = REPO / "irona"
        shipped = {p for pattern in patterns for p in root.glob(pattern)}
        data = {p for p in root.rglob("*") if p.is_file() and p.suffix not in (".py", ".pyc")}
        self.assertEqual(sorted(str(p.relative_to(root)) for p in data - shipped), [])


if __name__ == "__main__":
    unittest.main()
