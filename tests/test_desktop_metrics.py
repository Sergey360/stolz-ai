import unittest

from desktop.metrics import (
    MIB,
    Cut,
    Measurement,
    distribution,
    graphics,
    limits,
    readiness,
    resources,
)


class Measurements(unittest.TestCase):
    def test_deadlines_and_failures_survive_the_percentile(self):
        for result in (None, float("nan"), -1, 15_001):
            answer = readiness("warm", [101] * 19 + [result])
            self.assertEqual((answer["state"], answer["failures"]), ("failed", 1))
            self.assertEqual(answer["milliseconds"]["p95"], 101)
        self.assertEqual(readiness("cold", [30] * 19)["state"], "unmeasured")
        self.assertEqual(readiness("cold", [30] * 20)["state"], "passed")
        self.assertEqual(readiness("warm", [1501] * 20)["state"], "failed")
        self.assertEqual(distribution(range(1, 42))["p95"], 39)
        self.assertEqual(
            readiness("input", [1] * 200, lost_input=True)["state"], "failed"
        )

    def test_missing_gpu_counter_is_not_a_pass(self):
        def check(sample, comparable=True):
            return graphics(
                [sample] * 600, [([5, 12], 128)] * 600, comparable=comparable
            )

        exact = check(([17, 11], 192))
        self.assertEqual(
            (exact["state"], exact["busyPoints"], exact["gpuMiB"]), ("passed", 5, 64)
        )
        self.assertEqual(check(([17.01], 129))["state"], "failed")
        self.assertEqual(check(([13], 192.1))["state"], "failed")
        self.assertEqual(check(([12], None))["state"], "unmeasured")
        self.assertEqual(check(([], 130))["state"], "unmeasured")
        self.assertEqual(check(([1], 22), False)["state"], "unmeasured")

    def test_aggregate_at_the_same_instant(self):
        def sample(t):
            return Cut(
                t,
                {
                    (1, 0): Measurement(
                        "client", (4 if t else 1) * MIB, 9 * MIB, t * 0.5
                    ),
                    (2, 0): Measurement(
                        "client", (1 if t else 4) * MIB, 5 * MIB, t * 0.25
                    ),
                    (3, 0): Measurement("service", 2 * MIB, 8 * MIB, t * 0.25),
                },
            )

        r = resources(map(sample, range(61)), exclusive=True)
        self.assertEqual(r["groups"]["client"]["residentMiB"]["maximum"], 5)
        self.assertEqual(r["groups"]["all"]["residentMiB"]["p95"], 7)
        self.assertEqual(r["groups"]["all"]["cpuOneCorePercent"], 100)
        self.assertEqual(limits(r, "visible"), "passed")
        self.assertEqual(limits(r, "idle"), "failed")
        self.assertTrue(resources([sample(0), sample(2)], exclusive=True)["lowerBound"])

    def test_lost_process_and_short_run_are_incomplete(self):
        rows = [Cut(t, {(1, 0): Measurement("client", MIB, MIB, 1)}) for t in range(61)]
        self.assertEqual(
            limits(resources(rows, exclusive=True), "closed", repeated_full_reads=0),
            "unmeasured",
        )
        self.assertEqual(limits(resources(rows), "visible"), "unmeasured")
        rows[-1] = Cut(60, {(1, 1): Measurement("client", MIB, MIB, 0.1, True)})
        report = resources(rows, exclusive=True)
        self.assertTrue(report["lowerBound"])
        self.assertAlmostEqual(report["groups"]["all"]["cpuOneCorePercent"], 10 / 60)
        with self.assertRaises(ValueError):
            resources(rows[::-1])
