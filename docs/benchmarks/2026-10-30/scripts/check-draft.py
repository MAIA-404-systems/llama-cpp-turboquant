"""Compare draft-simple outputs from frozen and candidate local servers.

This is a correctness check, not a statistically controlled speed benchmark.
Example: python build-speed-oct29/check-draft.py --depths 1,3,8 --threads 3
"""

import argparse
import importlib.util
import pathlib
import sys
import time
import traceback


ROOT = pathlib.Path(__file__).resolve().parents[1]
HELPER = ROOT / "tools/server/tests/bench-paired.py"
SPEC = importlib.util.spec_from_file_location("bench_paired", HELPER)
bench = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(bench)

PROMPTS = {
    "greedy": "Explain how a computer stores information. Give a clear example and continue with practical details.",
    "multibatch": "The following notes describe a village library. " + " ".join(
        f"Shelf {i} holds books about science, history, gardening and travel. Readers borrow books and return them each week."
        for i in range(1, 13)
    ) + " Explain an efficient way to organize this library and help its readers.",
    "cache": "A garden has tomatoes, beans and carrots. The gardener waters the plants each morning and checks the soil. "
        "Explain how to care for this garden during a dry summer, with detailed practical advice.",
    "stochastic": "Write an imaginative story about a traveller finding a mysterious key beside a river. "
        "Invent unusual characters and unexpected events. The story begins:",
}


def arguments():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", type=pathlib.Path, default=ROOT / "build-speed-oct29/baseline-vulkan/llama-server.exe")
    parser.add_argument("--candidate", type=pathlib.Path, default=ROOT / "build-normal/bin/Release/llama-server.exe")
    parser.add_argument("--model", type=pathlib.Path, default=pathlib.Path(r"D:\github site etu\etu-ai\ai-server\models\Llama-3.2-1B-Instruct-Q4_K_M.gguf"))
    parser.add_argument("--output", type=pathlib.Path, default=ROOT / "build-speed-oct29/check-draft-results.json")
    parser.add_argument("--depths", default="1,3,8")
    parser.add_argument("--threads", type=int, default=3)
    parser.add_argument("--threads-batch", type=int, default=3)
    parser.add_argument("--gpu-layers", type=int, default=0)
    parser.add_argument("--draft-gpu-layers", type=int, default=0)
    parser.add_argument("--slots", type=int, default=4)
    parser.add_argument("--context", type=int, default=4096, help="Total context across all slots")
    parser.add_argument("--batch", type=int, default=64)
    parser.add_argument("--ubatch", type=int, default=64)
    parser.add_argument("--tokens", type=int, default=24)
    parser.add_argument("--seed", type=int, default=1729)
    parser.add_argument("--timeout", type=float, default=600)
    args = parser.parse_args()
    try:
        args.depths = [int(value) for value in args.depths.split(",")]
    except ValueError:
        parser.error("depths must be comma-separated positive integers")
    if not args.depths or min(args.depths) < 1 or len(args.depths) != len(set(args.depths)):
        parser.error("depths must be unique positive integers")
    if args.slots < 2 or not 24 <= args.tokens <= 48:
        parser.error("use at least two slots and 24-48 generated tokens")
    if min(args.context, args.batch, args.ubatch, args.threads, args.threads_batch) <= 0:
        parser.error("context, batch sizes and thread counts must be positive")
    if args.ubatch > args.batch or args.batch < args.slots * (max(args.depths) + 1):
        parser.error("batch must fit all speculative rows, and ubatch must not exceed batch")
    for name in ("baseline", "candidate", "model"):
        path = getattr(args, name).resolve()
        if not path.is_file():
            parser.error(f"{name} does not exist: {path}")
        setattr(args, name, path)
    args.output = args.output.resolve()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    if args.output.exists():
        parser.error("output already exists; select another --output to preserve prior evidence")
    return args


def build_plan(args, depth):
    return {
        "executables": {name: {"path": str(getattr(args, name))} for name in ("baseline", "candidate")},
        "model": {"path": str(args.model)},
        "settings": {
            "gpu_layers": args.gpu_layers, "threads": args.threads,
            "threads_batch": args.threads_batch, "slots": args.slots,
            "context": args.context, "batch": args.batch, "ubatch": args.ubatch,
            "common_args": [
                "--spec-type", "draft-simple", "--spec-draft-model", str(args.model),
                "--spec-draft-n-max", str(depth), "--spec-draft-n-min", "0",
                "--spec-draft-p-min", "0", "--spec-draft-ngl", str(args.draft_gpu_layers),
                "--spec-draft-threads", str(args.threads),
                "--spec-draft-threads-batch", str(args.threads_batch),
                "--flash-attn", "on",
            ],
            "baseline_args": [], "candidate_args": [],
        },
    }


def prepare_prompts(base, args):
    texts = dict(PROMPTS)
    for index in range(args.slots):
        texts[f"parallel_{index}"] = bench.PROMPTS[index % len(bench.PROMPTS)] + f" Include example number {index + 1}."
    prompts = {}
    for name, text in texts.items():
        result = bench.post_json(base, "/tokenize", {"content": text, "add_special": True}, args.timeout)
        tokens = result.get("tokens")
        if not isinstance(tokens, list) or not tokens or not all(isinstance(token, int) for token in tokens):
            raise RuntimeError(f"invalid tokenization for {name}: {result!r}")
        if len(tokens) + 48 + max(args.depths) + 4 >= args.context // args.slots:
            raise RuntimeError(f"prompt {name} exceeds per-slot context; increase --context")
        prompts[name] = {"text": text, "token_ids": tokens, "sha256": bench.json_hash(tokens)}
    if len(prompts["multibatch"]["token_ids"]) <= max(args.batch, args.ubatch):
        raise RuntimeError("multibatch prompt is too short for these batch sizes")
    return prompts


def case_payloads(args, prompts):
    def payload(name, **overrides):
        result = {
            "prompt": prompts[name]["token_ids"], "n_predict": args.tokens,
            "temperature": 0.0, "top_k": 1, "seed": args.seed,
            "ignore_eos": True, "cache_prompt": False, "return_tokens": True,
            "stream": False, "id_slot": 0,
        }
        result.update(overrides)
        return result

    return [
        ("greedy", payload("greedy")),
        ("multibatch", payload("multibatch")),
        ("parallel", payload("greedy", id_slot=-1, prompt=[prompts[f"parallel_{i}"]["token_ids"] for i in range(args.slots)])),
        ("cache_warm", payload("cache", cache_prompt=True)),
        ("cache_reuse", payload("cache", cache_prompt=True)),
        ("stochastic", payload("stochastic", temperature=0.8, top_k=40, top_p=0.95, n_predict=48)),
    ]


def completion_records(response):
    records = response if isinstance(response, list) else [response]
    if not records or any(not isinstance(item, dict) or "error" in item for item in records):
        raise RuntimeError(f"invalid completion response: {response!r}")
    if len(records) > 1 and all(isinstance(item.get("index"), int) for item in records):
        records = sorted(records, key=lambda item: item["index"])
    return records


def validate_case(case, args):
    name, payload = case["name"], case["payload"]
    replies = completion_records(case["response"])
    errors = []
    expected_count = args.slots if name == "parallel" else 1
    if len(replies) != expected_count:
        errors.append(f"expected {expected_count} completions, received {len(replies)}")
    for index, reply in enumerate(replies):
        if len(reply.get("tokens", [])) != payload["n_predict"]:
            errors.append(f"completion {index}: missing generated token IDs")
        if reply.get("tokens_predicted") != payload["n_predict"] or reply.get("truncated", False):
            errors.append(f"completion {index}: truncated or incomplete output")
        if reply.get("timings", {}).get("draft_n", 0) <= 0:
            errors.append(f"completion {index}: draft path was not exercised")
    if name == "parallel" and len({reply.get("id_slot") for reply in replies}) != args.slots:
        errors.append("parallel requests did not occupy distinct slots")
    if name == "multibatch" and replies[0].get("timings", {}).get("prompt_n", 0) <= args.batch:
        errors.append("prefill did not span multiple batches")
    if name == "cache_reuse" and replies[0].get("timings", {}).get("cache_n", 0) <= 0:
        errors.append("cached prefix was not reused")
    case["coverage_errors"] = errors
    case["valid"] = not errors


def compare_runs(baseline, candidate):
    comparisons = []
    for before, after in zip(baseline["cases"], candidate["cases"]):
        item = {"case": before["name"], "requests": [], "coverage_ok": before["valid"] and after["valid"]}
        left, right = completion_records(before["response"]), completion_records(after["response"])
        item["response_count_equal"] = len(left) == len(right)
        for index, (old, new) in enumerate(zip(left, right)):
            old_timings, new_timings = old.get("timings", {}), new.get("timings", {})
            counts = {key: {"baseline": old_timings.get(key), "candidate": new_timings.get(key)}
                      for key in ("draft_n", "draft_n_accepted")}
            token_equal = old.get("tokens") == new.get("tokens")
            content_equal = old.get("content") == new.get("content")
            count_equal = all(value["baseline"] == value["candidate"] for value in counts.values())
            first_difference = None
            if not token_equal:
                old_ids, new_ids = old.get("tokens", []), new.get("tokens", [])
                first_difference = next((i for i, pair in enumerate(zip(old_ids, new_ids)) if pair[0] != pair[1]), min(len(old_ids), len(new_ids)))
            item["requests"].append({
                "index": index, "token_ids_equal": token_equal, "content_equal": content_equal,
                "draft_counts_equal": count_equal, "draft_counts": counts,
                "first_differing_token": first_difference,
                "pass": token_equal and content_equal and count_equal,
            })
        item["pass"] = item["coverage_ok"] and item["response_count_equal"] and all(row["pass"] for row in item["requests"])
        comparisons.append(item)
    return comparisons


def main():
    args = arguments()
    report = {
        "kind": "draft-simple correctness regression", "started_utc": bench.utc_now(),
        "settings": {key: str(value) if isinstance(value, pathlib.Path) else value for key, value in vars(args).items()},
        "environment": bench.inherited_environment(), "runs": [], "comparisons": [],
        "executables": {name: {"path": str(getattr(args, name)), "sha256": bench.file_hash(getattr(args, name))}
                        for name in ("baseline", "candidate")},
        "model": {"path": str(args.model), "bytes": args.model.stat().st_size},
        "completed": False, "pass": False,
    }
    bench.save_json(args.output, report)
    try:
        with bench.keep_awake():
            for depth in args.depths:
                plan = build_plan(args, depth)
                pair = []
                for label in ("baseline", "candidate"):
                    log_path = args.output.with_suffix(f".depth-{depth}-{label}.server.log")
                    run = {"depth": depth, "version": label, "log": str(log_path), "cases": [], "completed": False}
                    report["runs"].append(run)
                    pair.append(run)
                    bench.save_json(args.output, report)
                    with bench.server(label, plan, log_path, args.timeout) as (base, process, command):
                        run.update({"argv": command, "pid": process.pid})
                        if "prompts" not in report:
                            report["prompts"] = prepare_prompts(base, args)
                        bench.save_json(args.output, report)
                        for name, payload in case_payloads(args, report["prompts"]):
                            case = {"name": name, "payload": payload}
                            run["cases"].append(case)
                            bench.save_json(args.output, report)
                            started = time.perf_counter()
                            case["response"] = bench.post_json(base, "/completion", payload, args.timeout)
                            case["elapsed_seconds"] = time.perf_counter() - started
                            validate_case(case, args)
                            bench.save_json(args.output, report)
                            print(f"depth={depth} {label} {name}: coverage={case['valid']}", flush=True)
                    run["completed"] = True
                    bench.save_json(args.output, report)
                comparison = {"depth": depth, "cases": compare_runs(*pair)}
                comparison["pass"] = all(case["pass"] for case in comparison["cases"])
                report["comparisons"].append(comparison)
                bench.save_json(args.output, report)
                print(f"depth={depth}: exact comparison={comparison['pass']}", flush=True)
        stochastic = [reply for run in report["runs"] for case in run["cases"] if case["name"] == "stochastic"
                      for reply in completion_records(case["response"])]
        report["rejection_path_observed"] = any(reply.get("timings", {}).get("draft_n", 0) > reply.get("timings", {}).get("draft_n_accepted", 0) for reply in stochastic)
        report["completed"] = True
        report["pass"] = all(pair["pass"] for pair in report["comparisons"]) and report["rejection_path_observed"]
    except (Exception, KeyboardInterrupt) as error:
        report["error"] = repr(error)
        report["traceback"] = traceback.format_exc()
        print(report["traceback"], file=sys.stderr)
    finally:
        report["finished_utc"] = bench.utc_now()
        bench.save_json(args.output, report)
    print(f"PASS={report['pass']}; results: {args.output}", flush=True)
    return 0 if report["pass"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
