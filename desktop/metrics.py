"""Acceptance metrics for the native and browser experiments. No profile contents."""

from __future__ import annotations

import math
import statistics
from collections.abc import Iterable
from dataclasses import dataclass

LIMITS_MS = {"cold": 3000, "warm": 1500, "activate": 500, "input": 100}
TIMEOUT_MS = 15_000
GROUPS = ("client", "service", "agent")
MIB = 1024 * 1024


def finite(value):
    return type(value) in (float, int) and math.isfinite(value) and value >= 0


def distribution(values):
    rows = sorted(values)
    if not rows:
        return None
    if not all(map(finite, rows)):
        raise ValueError("Non-finite or negative observation")
    return {
        "n": len(rows),
        "median": statistics.median(rows),
        "p95": rows[math.ceil(0.95 * len(rows)) - 1],
        "maximum": rows[-1],
    }


def readiness(scenario: str, attempts: Iterable[float | None], *, lost_input=False):
    """Include every start, even if it crashed, timed out or restored the wrong draft."""
    timings = list(attempts)
    samples = [v for v in timings if finite(v) and v <= TIMEOUT_MS]
    failures = len(timings) - len(samples)
    data = distribution(samples)
    minimum = 200 if scenario == "input" else 20
    if failures or lost_input or data and data["p95"] > LIMITS_MS[scenario]:
        state = "failed"
    elif len(samples) < minimum:
        state = "unmeasured"
    else:
        state = "passed"
    return {
        "state": state,
        "attempts": len(timings),
        "failures": failures,
        "lost_input": lost_input,
        "milliseconds": data,
        "limit": LIMITS_MS[scenario],
        "minimum": minimum,
    }


@dataclass(frozen=True)
class Measurement:
    group: str
    resident: int  # Windows: resident private bytes (USS).
    private: int  # Private commit, not part of resident.
    cpu: float  # Cumulative process CPU seconds.
    born: bool = False  # Started within this sample interval.


@dataclass(frozen=True)
class Cut:
    seconds: float
    processes: dict[tuple[int, float], Measurement]
    complete: bool = True


def resources(series: Iterable[Cut], *, minimum_seconds=0, exclusive=False):
    """Aggregate simultaneous samples before percentiles. Track PID reuse and gaps.

    exclusive is only true when the collector can account for short-lived children.
    Without that evidence even apparently good numbers are lower bounds.
    """
    cuts = list(series)
    if not cuts:
        return {"state": "unmeasured", "cuts": 0}
    groups = (*GROUPS, "all")
    resident = {g: [] for g in groups}
    private = {g: [] for g in groups}
    cpu = {g: 0.0 for g in groups}
    missing = 0
    previous = None
    for cut in cuts:
        if not finite(cut.seconds):
            raise ValueError("Invalid clock")
        if not cut.complete or not cut.processes:
            missing += 1
        if previous is not None:
            elapsed = cut.seconds - previous.seconds
            if elapsed <= 0:
                raise ValueError("Sample clock reversed")
            if not 0.65 <= elapsed <= 1.35:
                missing += 1
            # A vanished process has no final reading.
            missing += len(previous.processes.keys() - cut.processes.keys())
        mem = {g: [0, 0] for g in groups}
        for key, proc in cut.processes.items():
            if proc.group not in GROUPS or not all(
                map(finite, (proc.resident, proc.private, proc.cpu))
            ):
                raise ValueError("Invalid process observation")
            delta = 0.0
            if previous is not None:
                old = previous.processes.get(key)
                if old and old.group == proc.group and old.cpu <= proc.cpu:
                    delta = proc.cpu - old.cpu
                elif old is None and proc.born:
                    delta = proc.cpu
                else:
                    missing += 1
            for group in (proc.group, "all"):
                mem[group][0] += proc.resident
                mem[group][1] += proc.private
                cpu[group] += delta
        for g in groups:
            resident[g].append(mem[g][0] / MIB)
            private[g].append(mem[g][1] / MIB)
        previous = cut
    duration = cuts[-1].seconds - cuts[0].seconds
    complete = (
        exclusive and not missing and duration > 0 and duration >= minimum_seconds
    )
    return {
        "state": "measured" if complete else "unmeasured",
        "lowerBound": not complete,
        "gaps": missing,
        "cuts": len(cuts),
        "seconds": duration,
        "groups": {
            g: {
                "residentMiB": distribution(resident[g]),
                "privateMiB": distribution(private[g]),
                "cpuOneCorePercent": cpu[g] * 100 / duration if duration else None,
                "growthMiB": statistics.median(resident[g][-300:])
                - statistics.median(resident[g][:300])
                if duration >= 1800 and len(cuts) >= 1800
                else None,
            }
            for g in groups
        },
    }


def limits(report, case, *, repeated_full_reads=None):
    """Diagnose actual breaches and missing attribution separately."""
    if not report.get("groups"):
        return "unmeasured"
    values = report["groups"]["client"]
    cpu = values["cpuOneCorePercent"]
    cap, budget, seconds = {
        "visible": (256, None, 60),
        "idle": (256, 1, 600),
        "closed": (64, 0.5, 600),
        "background": (64, 1, 1800),
    }[case]
    if (
        values["residentMiB"]["p95"] > cap
        or (budget is not None and cpu is not None and cpu > budget)
        or (case == "background" and (values["growthMiB"] or 0) > 10)
    ):
        return "failed"
    if case in ("idle", "closed") and repeated_full_reads:
        return "failed"
    if (
        report["lowerBound"]
        or report["seconds"] < seconds
        or (case in ("idle", "closed") and repeated_full_reads is None)
        or (case == "background" and values["growthMiB"] is None)
    ):
        return "unmeasured"
    return "passed"


def graphics(native, browser, *, comparable):
    """Compare equally attributed 1 Hz intervals. Shared memory stays separate.

    Each sample is (per-engine utilization percentages, attributable GPU MiB).
    None or unowned data prevents a positive conclusion.
    """
    if not comparable or len(native) != len(browser) or len(native) < 600:
        return {"state": "unmeasured"}

    def interval(samples):
        busy, memory = [], []
        for engines, mib in samples:
            if (
                not engines
                or not finite(mib)
                or any(not finite(value) or value > 100 for value in engines)
            ):
                return None
            busy.append(max(engines))
            memory.append(mib)
        return statistics.fmean(busy), distribution(memory)["p95"]

    client, reference = interval(native), interval(browser)
    if not client or not reference:
        return {"state": "unmeasured"}
    load = client[0] - reference[0]
    memory = client[1] - reference[1]
    return {
        "state": "failed" if load > 5 or memory > 64 else "passed",
        "busyPoints": load,
        "gpuMiB": memory,
        "samples": len(native),
    }
