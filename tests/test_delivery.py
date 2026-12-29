import unittest

from workbench.delivery import lab


class Delivery(unittest.TestCase):
    def test_isolated_stages(self):
        result = lab()
        for scenario in ("T13", "T14", "T15"):
            self.assertEqual(result[scenario], "passed")
        self.assertEqual(result["service"], "simulated")
