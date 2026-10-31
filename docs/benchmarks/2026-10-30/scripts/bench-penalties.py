"""Paired DLL benchmark. Run only while no build or inference benchmark is active."""

import argparse
import datetime as dt
import hashlib
import json
import math
import os
from pathlib import Path
import platform
import random
import re
import shutil
import statistics
import subprocess
import sys
import time


ROOT = Path(__file__).resolve().parent.parent
WORK = ROOT / "build-speed-oct29"
ORDERS = ["AB", "BA"] * 6
CASES = [(v, c, h) for v in (32768, 131072, 151936) for c in (40, v) for h in (64, 512)]
ROW = re.compile(r"^penalties: n_vocab=(\d+) candidates=(\d+) history=(\d+): ([0-9.]+) us/iter checksum=([-+0-9.]+)$")


def now():
    return dt.datetime.now(dt.timezone.utc).isoformat()


def sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def describe(path):
    return {"path": str(path), "bytes": path.stat().st_size, "sha256": sha256(path)}


def save(path, record):
    path.write_text(json.dumps(record, indent=2, allow_nan=False) + "\n", encoding="utf-8")


def harness_source():
    source = (ROOT / "tests/test-sampling.cpp").read_text(encoding="utf-8")
    start = source.index("static void bench_penalties() {")
    end = source.index("\nint main(", start)
    function = source[start:end].rstrip() + "\n"
    prefix = '#include "ggml.h"\n#include "llama.h"\n\n#include <algorithm>\n#include <cstdio>\n#include <vector>\n\n'
    suffix = "\nint main() {\n    ggml_time_init();\n    bench_penalties();\n    return 0;\n}\n"
    return prefix + function + suffix, hashlib.sha256(function.encode()).hexdigest()


def validate_baseline(directory, manifest_path):
    manifest = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
    files = []
    for entry in manifest["Files"]:
        name = entry["Name"]
        if Path(name).name != name:
            raise RuntimeError("Invalid baseline manifest filename")
        actual = describe(directory / name)
        if actual["sha256"].lower() != entry["SHA256"].lower() or actual["bytes"] != entry["Bytes"]:
            raise RuntimeError("Baseline changed: " + name)
        files.append(actual)
    return {"manifest": describe(manifest_path), "metadata": manifest, "files": files}


def candidate_snapshot(exe):
    return [describe(path) for path in [exe] + sorted(exe.parent.glob("*.dll"))]


def parse_output(output):
    rows = {}
    for line in output.splitlines():
        match = ROW.fullmatch(line.strip())
        if match is None:
            continue
        v, c, h, timing, checksum = match.groups()
        key = (int(v), int(c), int(h))
        if key in rows:
            raise RuntimeError("Duplicate benchmark case: " + str(key))
        value = float(timing)
        if not math.isfinite(value) or value <= 0:
            raise RuntimeError("Invalid timing: " + timing)
        rows[key] = {"n_vocab": key[0], "candidates": key[1], "history": key[2],
                     "us_per_iter": value, "checksum": checksum}
    if set(rows) != set(CASES):
        raise RuntimeError("Expected exactly 12 benchmark cases; got " + str(sorted(rows)))
    return [rows[key] for key in CASES]


def run_one(side, exe, prefix, output_dir, timeout):
    stdout_path = output_dir / (prefix + ".stdout.log")
    stderr_path = output_dir / (prefix + ".stderr.log")
    env = os.environ.copy()
    env["PATH"] = str(exe.parent) + os.pathsep + env.get("PATH", "")
    entry = {"side": side, "command": [str(exe), "--bench-penalties"], "cwd": str(exe.parent),
             "started_utc": now(), "stdout": str(stdout_path), "stderr": str(stderr_path)}
    started = time.perf_counter()
    try:
        result = subprocess.run(entry["command"], cwd=exe.parent, env=env, capture_output=True,
                                text=True, encoding="utf-8", errors="replace", timeout=timeout)
        stdout_path.write_text(result.stdout, encoding="utf-8")
        stderr_path.write_text(result.stderr, encoding="utf-8")
        entry["returncode"] = result.returncode
        if result.returncode != 0:
            raise RuntimeError("Benchmark exit code " + str(result.returncode))
        entry["cases"] = parse_output(result.stdout)
    except subprocess.TimeoutExpired as error:
        for path, value in ((stdout_path, error.stdout), (stderr_path, error.stderr)):
            if isinstance(value, bytes):
                value = value.decode("utf-8", errors="replace")
            path.write_text(value or "", encoding="utf-8")
        entry["error"] = "timeout"
    except Exception as error:
        entry["error"] = str(error)
    entry["wall_seconds"] = time.perf_counter() - started
    entry["finished_utc"] = now()
    return entry


def quantile(values, probability):
    index = (len(values) - 1) * probability
    low = int(index)
    high = min(low + 1, len(values) - 1)
    return values[low] + (values[high] - values[low]) * (index - low)


def summarize(pairs):
    summaries = []
    rng = random.Random(20261030)
    for case_index, case in enumerate(CASES):
        a = [pair["runs"]["A"]["cases"][case_index] for pair in pairs]
        b = [pair["runs"]["B"]["cases"][case_index] for pair in pairs]
        checksums = {row["checksum"] for row in a + b}
        if len(checksums) != 1:
            raise RuntimeError("Checksum differs between runs for " + str(case))
        logs = [math.log(x["us_per_iter"] / y["us_per_iter"]) for x, y in zip(a, b)]
        ratios = [math.exp(value) for value in logs]
        samples = sorted(math.exp(statistics.fmean(rng.choices(logs, k=len(logs)))) for _ in range(50000))
        wins = sum(value > 0 for value in logs)
        losses = sum(value < 0 for value in logs)
        n = wins + losses
        p_value = sum(math.comb(n, k) for k in range(wins, n + 1)) / (2 ** n) if n else 1.0
        order_ratios = {order: math.exp(statistics.fmean(logs[i] for i, pair in enumerate(pairs)
                                                       if pair["order"] == order)) for order in ("AB", "BA")}
        alpha_family = 0.05 / len(CASES)
        family_ci = [quantile(samples, alpha_family / 2), quantile(samples, 1 - alpha_family / 2)]
        summaries.append({"n_vocab": case[0], "candidates": case[1], "history": case[2],
                          "pairs": len(pairs), "A_median_us": statistics.median(row["us_per_iter"] for row in a),
                          "B_median_us": statistics.median(row["us_per_iter"] for row in b),
                          "paired_speed_ratios_A_over_B": ratios,
                          "geometric_mean_speed_ratio": math.exp(statistics.fmean(logs)),
                          "bootstrap_ci_95": [quantile(samples, 0.025), quantile(samples, 0.975)],
                          "bootstrap_ci_familywise_95": family_ci,
                          "order_ratios": order_ratios, "wins": wins, "losses": losses,
                          "ties": len(pairs) - n, "sign_test_one_sided_p": p_value,
                          "sign_test_bonferroni_p": min(1.0, p_value * len(CASES)),
                          "checksum_exact": True, "checksum": next(iter(checksums)),
                          "improvement_supported": family_ci[0] > 1 and p_value * len(CASES) <= 0.05
                          and all(value > 1 for value in order_ratios.values())})
    return summaries


def plot(record, output_dir):
    plot_libs = ROOT / "build-speed-evidence/plot-libs"
    if plot_libs.is_dir():
        sys.path.insert(0, str(plot_libs))
    os.environ.setdefault("MPLCONFIGDIR", str(output_dir / "mpl-cache"))
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    rows = record["summary"]
    labels = [f'vocab {r["n_vocab"]:,}, {"full" if r["candidates"] == r["n_vocab"] else "40"} candidates, history {r["history"]}' for r in rows]
    y = list(range(len(rows)))
    fig, (ax, bx) = plt.subplots(1, 2, figsize=(14, 7), gridspec_kw={"width_ratios": [1, 1.2]})
    ax.barh([v - 0.18 for v in y], [r["A_median_us"] for r in rows], height=0.34, label="Baseline A")
    ax.barh([v + 0.18 for v in y], [r["B_median_us"] for r in rows], height=0.34, label="Candidate B")
    ax.set_yticks(y, labels)
    ax.invert_yaxis()
    ax.set_xscale("log")
    ax.set_xlabel("Median microseconds / apply (includes candidate copy)")
    ax.legend()
    ratios = [r["geometric_mean_speed_ratio"] for r in rows]
    errors = [[ratio - r["bootstrap_ci_familywise_95"][0] for ratio, r in zip(ratios, rows)],
              [r["bootstrap_ci_familywise_95"][1] - ratio for ratio, r in zip(ratios, rows)]]
    bx.errorbar(ratios, y, xerr=errors, fmt="o", capsize=3, color="#146b50")
    bx.axvline(1, color="black", linestyle="--", linewidth=1)
    bx.set_yticks(y, [f'{(ratio - 1) * 100:+.1f}%' for ratio in ratios])
    bx.invert_yaxis()
    bx.set_xscale("log")
    bx.set_xlabel("Paired speed ratio A/B; above 1 = faster candidate")
    bx.grid(axis="x", alpha=0.2)
    fig.suptitle("Active penalties microbenchmark: 12 AB/BA pairs, identical harness EXE")
    fig.text(0.5, 0.01, "Intervals: paired bootstrap, 95% familywise Bonferroni (12 cases). This is not model tokens/s.", ha="center", fontsize=9)
    fig.tight_layout(rect=(0, 0.04, 1, 0.95))
    for extension in ("png", "svg"):
        fig.savefig(output_dir / ("penalties-comparison." + extension), dpi=160)
    plt.close(fig)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--candidate", type=Path, default=ROOT / "build-normal/bin/Release/penalties-harness.exe")
    parser.add_argument("--baseline-dir", type=Path, default=WORK / "baseline-vulkan")
    parser.add_argument("--manifest", type=Path, default=WORK / "baseline-manifest.json")
    parser.add_argument("--output-dir", type=Path, default=WORK / "penalties-confirmation")
    parser.add_argument("--timeout", type=float, default=120.0)
    parser.add_argument("--prepare-only", action="store_true", help="Generate the harness source without running benchmarks")
    args = parser.parse_args()
    expected_source, function_hash = harness_source()
    harness = WORK / "penalties-harness.cpp"
    if args.prepare_only:
        harness.write_text(expected_source, encoding="utf-8")
        print(str(harness))
        print("bench_penalties SHA256 " + function_hash)
        return 0
    if harness.read_text(encoding="utf-8") != expected_source:
        raise RuntimeError("Harness differs from test-sampling.cpp; regenerate with --prepare-only and recompile")
    candidate = args.candidate.resolve(strict=True)
    baseline_dir = args.baseline_dir.resolve(strict=True)
    manifest = args.manifest.resolve(strict=True)
    if candidate.parent == baseline_dir:
        raise RuntimeError("Candidate and baseline must use different DLL directories")
    baseline_before = validate_baseline(baseline_dir, manifest)
    candidate_before = candidate_snapshot(candidate)
    baseline = baseline_dir / "penalties-harness-current.exe"
    shutil.copy2(candidate, baseline)
    if sha256(candidate) != sha256(baseline):
        raise RuntimeError("Harness EXE copies differ")
    output_dir = args.output_dir.resolve()
    output_dir.mkdir(parents=True, exist_ok=False)
    result_path = output_dir / "results.json"
    record = {"schema": 1, "started_utc": now(), "completed": False,
              "platform": platform.platform(), "python": sys.version, "logical_cpus": os.cpu_count(),
              "plan": {"pairs": 12, "orders": ORDERS, "cases": CASES, "warmup_orders": ["AB"],
                       "iterations_per_case": 256, "internal_warmups_per_case": 8,
                       "bootstrap_samples": 50000, "bootstrap_seed": 20261030,
                       "ratio": "baseline microseconds / candidate microseconds",
                       "outlier_removal": False, "confidence": "paired log-ratio bootstrap; Bonferroni across 12 cases",
                       "checksum_scope": "Printed sum of first candidate logit over 256 iterations; not a full output hash"},
              "harness": {"source": describe(harness), "function_sha256": function_hash,
                          "candidate_exe": describe(candidate), "baseline_exe": describe(baseline)},
              "baseline_before": baseline_before, "candidate_before": candidate_before,
              "warmups": [], "pairs": []}
    save(result_path, record)
    exes = {"A": baseline, "B": candidate}
    try:
        for side in "AB":
            run = run_one(side, exes[side], "warmup-" + side, output_dir, args.timeout)
            record["warmups"].append(run)
            save(result_path, record)
            if "error" in run:
                raise RuntimeError("Warmup failed: " + run["error"])
        for pair_index, order in enumerate(ORDERS, 1):
            pair = {"index": pair_index, "order": order, "runs": {}}
            record["pairs"].append(pair)
            for side in order:
                prefix = f"pair-{pair_index:02d}-{side}"
                run = run_one(side, exes[side], prefix, output_dir, args.timeout)
                pair["runs"][side] = run
                save(result_path, record)
                if "error" in run:
                    raise RuntimeError(prefix + " failed: " + run["error"])
            print(f"Completed pair {pair_index}/12 ({order})", flush=True)
        record["baseline_after"] = validate_baseline(baseline_dir, manifest)
        record["candidate_after"] = candidate_snapshot(candidate)
        if record["baseline_after"] != baseline_before or record["candidate_after"] != candidate_before:
            raise RuntimeError("A binary or baseline manifest changed during measurement")
        if sha256(baseline) != record["harness"]["candidate_exe"]["sha256"]:
            raise RuntimeError("Baseline harness changed during measurement")
        record["summary"] = summarize(record["pairs"])
        record["completed"] = True
    except Exception as error:
        record["error"] = str(error)
    finally:
        record["finished_utc"] = now()
        save(result_path, record)
    if not record["completed"]:
        print("Benchmark incomplete: " + record.get("error", "unknown failure"), file=sys.stderr)
        return 1
    try:
        plot(record, output_dir)
        record["plots"] = [str(output_dir / ("penalties-comparison." + ext)) for ext in ("png", "svg")]
    except Exception as error:
        record["plot_error"] = str(error)
        print("Measurements saved; plots unavailable: " + str(error), file=sys.stderr)
    save(result_path, record)
    print(str(result_path))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
