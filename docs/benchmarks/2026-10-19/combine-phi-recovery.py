"""Combine completed Phi blocks as descriptive results after an interrupted warmup."""

import argparse
import hashlib
import importlib.util
import json
import pathlib


ROOT = pathlib.Path(__file__).resolve().parents[3]
CONFIRMATION = ROOT / "build-speed-evidence" / "confirmation"
INVALIDATION = "The original planned sequence was interrupted during warmup and resumed later; all combined comparisons are descriptive only."


def file_hash(path):
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--original", type=pathlib.Path, default=CONFIRMATION / "phi-standard.json")
    parser.add_argument("--resume", type=pathlib.Path, default=CONFIRMATION / "phi-standard-resume.json")
    parser.add_argument("--output", type=pathlib.Path, default=CONFIRMATION / "phi-standard-combined.json")
    args = parser.parse_args()
    inputs = [args.original.resolve(), args.resume.resolve()]
    output = args.output.resolve()
    if inputs[0] == inputs[1] or output in inputs or output.exists():
        raise ValueError("Use two distinct input files and a new output file; original evidence must remain unchanged")

    blocks = [json.loads(path.read_text(encoding="utf-8")) for path in inputs]
    original, resumed = blocks
    if not all(block.get("finished_utc") for block in blocks):
        raise ValueError("Both input blocks must have finished; invoke this script manually after the resumed run ends")
    if original.get("completed") is not False or resumed.get("completed") is not True:
        raise ValueError("Expected an interrupted original block and a successfully completed resumed block")
    for field in ("plan", "script_sha256", "platform", "python"):
        if field not in original or any(block.get(field) != original[field] for block in blocks):
            raise ValueError(f"Input blocks differ in {field}")

    benchmark_path = ROOT / "tools" / "server" / "tests" / "bench-paired.py"
    if file_hash(benchmark_path) != original["script_sha256"]:
        raise ValueError("The current benchmark script differs from the script that produced these measurements")
    spec = importlib.util.spec_from_file_location("bench_paired_recovery", benchmark_path)
    benchmark = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(benchmark)
    plan = original["plan"]
    if plan.get("plan_sha256") != benchmark.json_hash({key: value for key, value in plan.items() if key != "plan_sha256"}):
        raise ValueError("The saved experiment plan checksum does not match")

    expected_runs = {(pair["id"], label) for pair in plan["pairs"] for label in ("baseline", "candidate")}
    expected_cases = {case["id"] for case in plan["cases"]}
    seen_runs = set()
    runs = []
    failed_attempts = []
    sources = []
    for path, block in zip(inputs, blocks):
        source_hash = file_hash(path)
        sources.append({
            "path": str(path), "sha256": source_hash, "completed": block["completed"],
            "created_utc": block.get("created_utc"), "finished_utc": block["finished_utc"],
            "error": block.get("error"),
        })
        for run in block["runs"]:
            key = (run["pair_id"], run["version"])
            if key not in expected_runs:
                raise ValueError(f"Unplanned server run: {key}")
            batches = run.get("batches", [])
            if run.get("completed") is not True:
                if batches:
                    raise ValueError(f"Refusing to exclude failed run {key}: it contains measured batches")
                failed_attempts.append({"input_file": str(path), "input_sha256": source_hash, "run": run})
                continue
            if key in seen_runs:
                raise ValueError(f"Duplicate measured server run: {key}")
            case_ids = [batch["case_id"] for batch in batches]
            if len(case_ids) != len(set(case_ids)) or set(case_ids) != expected_cases:
                raise ValueError(f"Completed run {key} must contain each planned case exactly once")
            seen_runs.add(key)
            runs.append(run)
    if seen_runs != expected_runs:
        raise ValueError(f"Missing measured server runs: {sorted(expected_runs - seen_runs)}")
    if not failed_attempts:
        raise ValueError("No failed warmup attempt was found; this recovery analysis does not apply")

    summary = benchmark.summarize(plan, runs)
    invalid_flags = {
        "completed": False,
        "all_server_runs_completed": False,
        "confirmation_eligible": False,
        "throughput_improvement_supported": False,
        "throughput_gain_at_least_five_percent_supported": False,
    }
    for row in summary:
        row.update(invalid_flags)
        row["analysis_status"] = "descriptive_only_after_interruption"
        row["invalidation_reasons"] = [INVALIDATION]
    result = {
        "schema_version": 1, "created_utc": benchmark.utc_now(), "plan": plan,
        "platform": original["platform"], "python": original["python"],
        "script_sha256": original["script_sha256"], "recovery_script_sha256": file_hash(pathlib.Path(__file__)),
        "input_files": [str(path) for path in inputs], "sources": sources,
        "failed_attempts": failed_attempts, "runs": runs, "summary": summary,
        "notes": original.get("notes", []) + [
            INVALIDATION,
            "Only unfinished server attempts with no measured batch are archived separately. No measured failed run or duplicate measurement may be excluded.",
            "The cause of the original timeout is unknown; sleep was not established as the cause.",
        ],
        "analysis_status": "descriptive_only_after_interruption", "invalidation_reasons": [INVALIDATION],
        **invalid_flags,
    }
    benchmark.save_json(output, result)
    print(f"Saved descriptive-only recovery: {output}")
    print(f"Retained {len(runs)} complete server runs and {len(failed_attempts)} failed attempts without measured batches. No improvement claim is supported.")


if __name__ == "__main__":
    main()

