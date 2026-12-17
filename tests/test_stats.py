import unittest

from ternguard._stats import percentile


class PercentileTests(unittest.TestCase):
    def test_empty_returns_zero(self) -> None:
        self.assertEqual(percentile([], 50), 0.0)


if __name__ == "__main__":
    unittest.main()
