"""Run predeclared, paired comparisons of two local llama-server binaries.

Each side starts a fresh server, warms every case, and submits a token-ID prompt
batch in one HTTP request. Use separate pilot and confirmation plans. Examples:

  bench-paired.py run --baseline before.exe --candidate after.exe --model model.gguf \
      --output block.json --plan plan.json --pairs 12 --concurrency 1,4
  bench-paired.py summarize block1.json block2.json --output combined.json
"""

import argparse
import contextlib
import ctypes
import hashlib
import json
import math
import os
import pathlib
import platform
import random
import socket
import statistics
import subprocess
import threading
import time
import urllib.error
import urllib.request


PROMPTS = [
    "Explain why the sky appears blue during the day and red near sunset. Use simple words and give an example.",
    "Write a short story about a traveller finding an old map in a small village beside a river.",
    "Describe how to grow tomatoes in a small garden, from planting the seeds to picking the fruit.",
    "Explain how a computer stores information and what happens when a program reads a file.",
    "Write a story about two friends who build a boat and explore a lake during their summer holiday.",
    "Describe a practical way to organize a library so that people can find the books they want.",
    "Explain how rain forms in clouds and why some places receive more rain than other places.",
    "Write a short story about a musician learning a new song for a concert in the town square.",
]


def utc_now():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


@contextlib.contextmanager
def keep_awake():
    restore = None
    if os.name == "nt":
        execution_state = ctypes.WinDLL("kernel32", use_last_error=True).SetThreadExecutionState
        execution_state.argtypes = [ctypes.c_uint32]
        execution_state.restype = ctypes.c_uint32
        previous = execution_state(0x80000001)
        if previous:
            restore = lambda: execution_state(previous | 0x80000000)
        else:
            print("WARNING: could not inhibit automatic system sleep", flush=True)
    try:
        yield
    finally:
        if restore:
            restore()


def json_hash(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def file_hash(path):
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def inherited_environment():
    prefixes = ("LLAMA_", "GGML_", "TURBO_", "OMP_", "KMP_", "GOMP_")
    device_names = {
        "CUDA_VISIBLE_DEVICES", "HIP_VISIBLE_DEVICES", "ROCR_VISIBLE_DEVICES", "ONEAPI_DEVICE_SELECTOR",
        "SYCL_DEVICE_FILTER", "VK_ICD_FILENAMES", "VK_DRIVER_FILES", "MESA_VK_DEVICE_SELECT",
    }
    secret_parts = ("KEY", "TOKEN", "SECRET", "PASSWORD", "CREDENTIAL", "AUTH", "HEADER")
    variables = {}
    redacted_names = []
    for name, value in sorted(os.environ.items()):
        upper = name.upper()
        if upper.startswith(prefixes) or upper in device_names:
            if any(part in upper for part in secret_parts):
                redacted_names.append(name)
            else:
                variables[name] = value
    return {"variables": variables, "redacted_names": redacted_names}


def save_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


def percentile(values, fraction):
    ordered = sorted(values)
    position = (len(ordered) - 1) * fraction
    lower = int(position)
    upper = min(lower + 1, len(ordered) - 1)
    return ordered[lower] + (ordered[upper] - ordered[lower]) * (position - lower)


class MemorySampler:
    def __init__(self, pid):
        self.pid = pid
        self.samples = []
        self.stop = threading.Event()
        self.thread = None
        self.handle = None
        if os.name != "nt":
            return
        from ctypes import wintypes

        class Counters(ctypes.Structure):
            _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD)] + [
                (name, ctypes.c_size_t) for name in (
                    "PeakWorkingSetSize", "WorkingSetSize", "QuotaPeakPagedPoolUsage",
                    "QuotaPagedPoolUsage", "QuotaPeakNonPagedPoolUsage", "QuotaNonPagedPoolUsage",
                    "PagefileUsage", "PeakPagefileUsage", "PrivateUsage",
                )
            ]

        class MemoryStatus(ctypes.Structure):
            _fields_ = [("length", wintypes.DWORD), ("load_percent", wintypes.DWORD)] + [
                (name, ctypes.c_ulonglong) for name in (
                    "total_physical", "available_physical", "total_pagefile", "available_pagefile",
                    "total_virtual", "available_virtual", "available_extended_virtual",
                )
            ]

        self.counters_type = Counters
        self.memory_status_type = MemoryStatus
        self.kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        self.psapi = ctypes.WinDLL("psapi", use_last_error=True)
        self.kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        self.kernel.OpenProcess.restype = wintypes.HANDLE
        self.kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        self.kernel.GlobalMemoryStatusEx.argtypes = [ctypes.POINTER(MemoryStatus)]
        self.psapi.GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.POINTER(Counters), wintypes.DWORD]
        self.handle = self.kernel.OpenProcess(0x0410, False, pid)

    def sample(self):
        if not self.handle:
            return
        counters = self.counters_type()
        counters.cb = ctypes.sizeof(counters)
        if self.psapi.GetProcessMemoryInfo(self.handle, ctypes.byref(counters), counters.cb):
            sample = {
                "elapsed_seconds": time.perf_counter() - self.started,
                "working_set_bytes": counters.WorkingSetSize,
                "private_commit_bytes": counters.PrivateUsage,
            }
            memory = self.memory_status_type()
            memory.length = ctypes.sizeof(memory)
            if self.kernel.GlobalMemoryStatusEx(ctypes.byref(memory)):
                sample["system_available_physical_bytes"] = memory.available_physical
                sample["system_memory_load_percent"] = memory.load_percent
            self.samples.append(sample)

    def poll(self):
        while not self.stop.wait(0.1):
            self.sample()

    def __enter__(self):
        self.started = time.perf_counter()
        self.sample()
        if self.handle:
            self.thread = threading.Thread(target=self.poll, daemon=True)
            self.thread.start()
        return self

    def __exit__(self, *unused):
        self.stop.set()
        if self.thread:
            self.thread.join()
        self.sample()
        if self.handle:
            self.kernel.CloseHandle(self.handle)


def post_json(base, route, payload, timeout):
    request = urllib.request.Request(base + route, json.dumps(payload).encode(), {"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.load(response)


@contextlib.contextmanager
def server(label, plan, log_path, timeout):
    settings = plan["settings"]
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    base = f"http://127.0.0.1:{port}"
    command = [
        plan["executables"][label]["path"], "-m", plan["model"]["path"],
        "--host", "127.0.0.1", "--port", str(port), "--offline", "--no-webui",
        "-ngl", str(settings["gpu_layers"]), "-t", str(settings["threads"]),
        "-tb", str(settings["threads_batch"]), "-np", str(settings["slots"]),
        "-c", str(settings["context"]), "-b", str(settings["batch"]), "-ub", str(settings["ubatch"]),
        "-ctk", "f16", "-ctv", "f16",
    ] + settings["common_args"] + settings[label + "_args"]
    with log_path.open("wb") as log:
        process = subprocess.Popen(command, stdout=log, stderr=log, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        try:
            deadline = time.monotonic() + timeout
            while True:
                if process.poll() is not None:
                    raise RuntimeError(f"server exited with {process.returncode}; see {log_path}")
                try:
                    with urllib.request.urlopen(base + "/health", timeout=2) as response:
                        if response.status == 200:
                            break
                except (urllib.error.URLError, TimeoutError):
                    if time.monotonic() >= deadline:
                        raise RuntimeError(f"server startup timed out; see {log_path}")
                    time.sleep(0.1)
            yield base, process, command
        finally:
            if process.poll() is None:
                process.terminate()
            try:
                process.wait(timeout=20)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=20)


def measure_batch(base, case, plan, timeout):
    settings = plan["settings"]
    prompts = plan["prompts"][:case["concurrency"]]
    payload = {
        "prompt": [prompt["token_ids"] for prompt in prompts],
        "n_predict": settings["tokens"], "temperature": 0, "seed": 1234,
        "ignore_eos": True, "cache_prompt": False, "return_tokens": True, "stream": True,
    }
    request = urllib.request.Request(base + "/completion", json.dumps(payload).encode(), {"Content-Type": "application/json"})
    states = [{"content": [], "tokens": [], "token_events": [], "final": None} for _ in prompts]
    started = time.perf_counter()
    with urllib.request.urlopen(request, timeout=timeout) as response:
        if "text/event-stream" not in response.headers.get("Content-Type", ""):
            raise RuntimeError(f"expected an SSE response, received {response.read(4096)!r}")
        for line in response:
            if not line.startswith(b"data:"):
                continue
            event = line[5:].strip()
            if event == b"[DONE]":
                continue
            chunk = json.loads(event)
            if chunk is None:
                continue
            if not isinstance(chunk, dict):
                raise RuntimeError(f"expected an SSE object or null, received {type(chunk).__name__}")
            if "error" in chunk:
                raise RuntimeError(chunk["error"])
            index = chunk.get("index")
            if not isinstance(index, int) or not 0 <= index < len(states):
                raise RuntimeError(f"invalid completion index: {index}")
            state = states[index]
            if state["final"] is not None:
                raise RuntimeError(f"received another event after completion {index}")
            elapsed = time.perf_counter() - started
            tokens = chunk.get("tokens", [])
            state["content"].append(chunk.get("content", ""))
            state["tokens"].extend(tokens)
            if tokens:
                state["token_events"].append({"elapsed_seconds": elapsed, "count": len(tokens)})
            if chunk.get("stop"):
                state["final"] = chunk
                state["finished_seconds"] = elapsed
    elapsed = time.perf_counter() - started
    requests = []
    for index, state in enumerate(states):
        final = state["final"]
        events = state["token_events"]
        if final is None or not events:
            raise RuntimeError(f"completion {index} ended without generated token events and a final result")
        first, last = events[0]["elapsed_seconds"], events[-1]["elapsed_seconds"]
        requests.append({
            "index": index, "prompt_tokens": len(prompts[index]["token_ids"]),
            "prompt_tokens_sha256": prompts[index]["tokens_sha256"],
            "tokens": final["tokens_predicted"], "streamed_token_ids": len(state["tokens"]),
            "streamed_tokens_sha256": json_hash(state["tokens"]),
            "content_sha256": hashlib.sha256("".join(state["content"]).encode()).hexdigest(),
            "token_events": events, "ttft_ms": first * 1000, "decode_ms": (last - first) * 1000,
            "latency_ms": state["finished_seconds"] * 1000,
            "tokens_evaluated": final.get("tokens_evaluated"), "tokens_cached": final.get("tokens_cached"),
            "truncated": final.get("truncated", False), "stop_type": final.get("stop_type"),
            "server_timings": final.get("timings", {}),
        })
    total_tokens = sum(item["tokens"] for item in requests)
    return {
        "case_id": case["id"], "concurrency": case["concurrency"], "elapsed_seconds": elapsed,
        "total_tokens": total_tokens, "tokens_per_second": total_tokens / elapsed,
        "mean_ttft_ms": statistics.mean(item["ttft_ms"] for item in requests),
        "mean_decode_ms": statistics.mean(item["decode_ms"] for item in requests),
        "mean_latency_ms": statistics.mean(item["latency_ms"] for item in requests),
        "valid": all(item["tokens"] == settings["tokens"] and not item["truncated"] for item in requests),
        "requests": requests,
    }


def run_side(label, pair, plan, args, records):
    log_path = args.output.with_suffix(f".p{pair['id']:02d}-{label}.server.log")
    record = {"pair_id": pair["id"], "version": label, "started_utc": utc_now(), "server_log": str(log_path), "warmups": [], "batches": [], "completed": False}
    records["runs"].append(record)
    save_json(args.output, records)
    try:
        with server(label, plan, log_path, args.timeout) as (base, process, command):
            record["argv"] = command
            save_json(args.output, records)
            for case_id in pair["case_order"]:
                case = next(case for case in plan["cases"] if case["id"] == case_id)
                for _ in range(plan["settings"]["warmups"]):
                    record["warmups"].append(measure_batch(base, case, plan, args.timeout))
                    save_json(args.output, records)
                with MemorySampler(process.pid) as memory:
                    measured = measure_batch(base, case, plan, args.timeout)
                measured["memory_samples"] = memory.samples
                record["batches"].append(measured)
                save_json(args.output, records)
                print(f"pair {pair['id'] + 1}/{len(plan['pairs'])} {label} {case_id}: {measured['tokens_per_second']:.3f} tokens/s, valid={measured['valid']}", flush=True)
        record["completed"] = True
    except (Exception, KeyboardInterrupt) as error:
        record["error"] = repr(error)
        raise
    finally:
        record["finished_utc"] = utc_now()
        save_json(args.output, records)


def ratio_summary(ratios, alpha, seed):
    logs = [math.log(value) for value in ratios]
    rng = random.Random(seed)
    means = [math.exp(statistics.mean(rng.choices(logs, k=len(logs)))) for _ in range(10000)]
    return {
        "paired_ratios": ratios,
        "geometric_mean_ratio": math.exp(statistics.mean(logs)),
        "bootstrap_interval": [percentile(means, alpha / 2), percentile(means, 1 - alpha / 2)],
        "interval_coverage": 1 - alpha, "bootstrap_repetitions": len(means),
        "pairs_above_one": sum(value > 1 for value in ratios),
        "pairs_below_one": sum(value < 1 for value in ratios),
    }


def sign_test(ratios, comparisons):
    wins = sum(value > 1 for value in ratios)
    losses = sum(value < 1 for value in ratios)
    count = wins + losses
    probability = sum(math.comb(count, value) for value in range(wins, count + 1)) / (2 ** count)
    return {
        "wins": wins, "losses": losses, "ties_excluded": len(ratios) - count,
        "one_sided_p_value": probability, "bonferroni_p_value": min(1.0, probability * comparisons),
        "planned_comparisons": comparisons,
    }


def signature(batch):
    return [(item["index"], item["tokens"], item["content_sha256"], item["streamed_tokens_sha256"]) for item in batch["requests"]]


def sampling_gap(batch):
    samples = batch.get("memory_samples", [])
    return max((after["elapsed_seconds"] - before["elapsed_seconds"] for before, after in zip(samples, samples[1:])), default=0)


def summarize(plan, runs):
    rows = []
    expected_pairs = {pair["id"] for pair in plan["pairs"]}
    indexed = {}
    completed_runs = {}
    for run in runs:
        key = (run["pair_id"], run["version"])
        if key in indexed:
            raise ValueError(f"duplicate run: {key}; do not select between repeated runs")
        indexed[key] = {batch["case_id"]: batch for batch in run["batches"]}
        completed_runs[key] = run.get("completed", True)
    for case in plan["cases"]:
        pairs = []
        for pair in plan["pairs"]:
            sides = [indexed.get((pair["id"], label), {}).get(case["id"]) for label in ("baseline", "candidate")]
            if all(side is not None for side in sides):
                pairs.append((pair, *sides))
        if not pairs:
            continue
        complete = {pair["id"] for pair, _, _ in pairs} == expected_pairs
        outputs_match = all(signature(before) == signature(after) for _, before, after in pairs)
        stable = all(len({json_hash(signature(sides[side])) for _, *sides in pairs}) == 1 for side in (0, 1))
        valid = all(before["valid"] and after["valid"] for _, before, after in pairs)
        maximum_gap = max(sampling_gap(batch) for _, *sides in pairs for batch in sides)
        continuous = maximum_gap <= plan["settings"].get("max_sample_gap", 5.0)
        runs_complete = all(completed_runs[(pair["id"], label)] for pair, _, _ in pairs for label in ("baseline", "candidate"))
        row = {
            "case_id": case["id"], "concurrency": case["concurrency"], "pairs": len(pairs),
            "all_planned_pairs_present": complete, "valid_counts_and_context": valid,
            "all_server_runs_completed": runs_complete,
            "paired_outputs_equal": outputs_match, "outputs_stable_within_each_version": stable,
            "maximum_sampling_gap_seconds": maximum_gap, "timing_observation_continuous": continuous,
            "versions": {}, "metrics": {}, "order_strata": {},
        }
        for side, label in enumerate(("baseline", "candidate")):
            batches = [sides[side] for _, *sides in pairs]
            requests = [request for batch in batches for request in batch["requests"]]
            memory = [sample for batch in batches for sample in batch.get("memory_samples", [])]
            row["versions"][label] = {
                "tokens_per_second": [batch["tokens_per_second"] for batch in batches],
                "median_tokens_per_second": statistics.median(batch["tokens_per_second"] for batch in batches),
                "ttft_p50_ms": percentile([item["ttft_ms"] for item in requests], 0.5),
                "ttft_p95_ms": percentile([item["ttft_ms"] for item in requests], 0.95),
                "latency_p50_ms": percentile([item["latency_ms"] for item in requests], 0.5),
                "latency_p95_ms": percentile([item["latency_ms"] for item in requests], 0.95),
                "sampled_peak_working_set_bytes": max((sample["working_set_bytes"] for sample in memory), default=None),
                "sampled_peak_private_commit_bytes": max((sample["private_commit_bytes"] for sample in memory), default=None),
                "minimum_system_available_physical_bytes": min((sample["system_available_physical_bytes"] for sample in memory if "system_available_physical_bytes" in sample), default=None),
            }
        for metric in ("tokens_per_second", "mean_ttft_ms", "mean_decode_ms", "mean_latency_ms"):
            ratios = [after[metric] / before[metric] for _, before, after in pairs if before[metric] > 0 and after[metric] > 0]
            if len(ratios) == len(pairs):
                alpha = 0.05 / len(plan["cases"]) if metric == "tokens_per_second" else 0.05
                row["metrics"][metric] = ratio_summary(ratios, alpha, plan["settings"]["seed"])
        for first in ("baseline", "candidate"):
            ratios = [after["tokens_per_second"] / before["tokens_per_second"] for pair, before, after in pairs if pair["order"][0] == first]
            row["order_strata"][first + "_first"] = {
                "pairs": len(ratios), "geometric_mean_throughput_ratio": math.exp(statistics.mean(math.log(value) for value in ratios)) if ratios else None,
            }
        consistent_order = all(value["pairs"] > 0 and value["geometric_mean_throughput_ratio"] > 1 for value in row["order_strata"].values())
        throughput = row["metrics"]["tokens_per_second"]
        throughput["sign_test"] = sign_test(throughput["paired_ratios"], len(plan["cases"]))
        eligible = complete and runs_complete and len(pairs) >= 8 and valid and continuous and outputs_match and stable and plan["settings"]["stage"] == "confirmation"
        row["confirmation_eligible"] = eligible
        row["throughput_improvement_supported"] = eligible and throughput["bootstrap_interval"][0] > 1 and throughput["sign_test"]["bonferroni_p_value"] <= 0.05 and consistent_order
        row["minimum_useful_throughput_gain"] = 0.05
        row["observed_throughput_gain_at_least_five_percent"] = throughput["geometric_mean_ratio"] >= 1.05
        row["throughput_gain_at_least_five_percent_supported"] = row["throughput_improvement_supported"] and throughput["bootstrap_interval"][0] >= 1.05
        rows.append(row)
    return rows


def create_plan(args, settings, identities):
    rng = random.Random(settings["seed"])
    orders = [["baseline", "candidate"], ["candidate", "baseline"]] * (settings["pairs"] // 2)
    rng.shuffle(orders)
    cases = [{"id": f"c{count}", "concurrency": count} for count in settings["concurrency"]]
    pairs = []
    for index, order in enumerate(orders):
        case_order = [case["id"] for case in cases]
        rng.shuffle(case_order)
        pairs.append({"id": index, "order": order, "case_order": case_order})
    plan = {"schema_version": 1, "created_utc": utc_now(), "settings": settings, **identities, "cases": cases, "pairs": pairs, "prompts": []}
    with server("baseline", plan, args.output.with_suffix(".prepare.server.log"), args.timeout) as (base, _, _):
        for index in range(max(settings["concurrency"])):
            prompt = ((args.prompt or PROMPTS[index % len(PROMPTS)]) + "\n") * settings["prompt_repeat"]
            tokens = post_json(base, "/tokenize", {"content": prompt, "add_special": True}, args.timeout)["tokens"]
            if not tokens or not all(isinstance(token, int) for token in tokens):
                raise RuntimeError("tokenizer did not return a non-empty integer token list")
            plan["prompts"].append({"text": prompt, "token_ids": tokens, "tokens_sha256": json_hash(tokens)})
    plan["plan_sha256"] = json_hash(plan)
    save_json(args.plan, plan)
    return plan


def run(args):
    settings = {key: getattr(args, key) for key in (
        "pairs", "stage", "seed", "concurrency", "tokens", "threads", "threads_batch", "slots", "context",
        "batch", "ubatch", "gpu_layers", "warmups", "prompt_repeat", "prompt", "max_sample_gap", "common_args", "baseline_args", "candidate_args",
    )}
    identities = {"model": {"path": str(args.model), "sha256": file_hash(args.model)}, "executables": {}, "inherited_environment": inherited_environment()}
    for label in ("baseline", "candidate"):
        binary = getattr(args, label)
        version = subprocess.run([str(binary), "--version"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=30, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        identities["executables"][label] = {"path": str(binary), "sha256": file_hash(binary), "version_output": version.stdout.decode(errors="replace"), "version_exit_code": version.returncode}
        identities["executables"][label]["adjacent_dlls"] = {
            path.name: file_hash(path) for path in sorted(binary.parent.glob("*.dll"))
        }
    if args.plan.exists():
        plan = json.loads(args.plan.read_text(encoding="utf-8"))
        if plan["plan_sha256"] != json_hash({key: value for key, value in plan.items() if key != "plan_sha256"}):
            raise ValueError("saved plan checksum does not match")
        if plan["settings"] != settings or any(plan.get(key) != value for key, value in identities.items()):
            raise ValueError("settings, model, binaries or inherited environment differ from the saved plan; use a new plan for a new experiment")
    else:
        plan = create_plan(args, settings, identities)
    records = {
        "schema_version": 1, "created_utc": utc_now(), "plan": plan, "platform": platform.platform(),
        "python": platform.python_version(), "logical_cpus": os.cpu_count(), "script_sha256": file_hash(pathlib.Path(__file__)),
        "notes": [
            "One HTTP request posts the complete batch of token-ID prompts; results are indexed. This is synchronized server batching, not a stochastic arrival load test.",
            "Every side of every pair uses a fresh process. Startup, tokenization and the declared warmups are excluded. cache_prompt is false.",
            "TTFT and latency start at the common HTTP request start. Decode is first-to-last delivered token per completion; it can include stalls and is not pure kernel time.",
            "Primary endpoint is end-to-end batch tokens/s. Paired geometric mean ratios use a fixed-seed percentile bootstrap, 10000 resamples. Throughput intervals have Bonferroni coverage across all planned cases; other metrics are descriptive 95% intervals.",
            "Bootstrap intervals assume independent pairs and do not rule out systematic confounding, thermal drift or other workloads. All samples, orders and output hashes must be inspected.",
            "The one-sided exact binomial sign test counts positive throughput ratios among non-tied pairs. Ties do not count as wins; all ties produce p=1. P-values have Bonferroni correction across planned cases and assume independent pairs.",
            "A pilot never confirms a gain. Confirmation requires all planned pairs and server runs complete, at least eight pairs, stable equal outputs, valid counts and context, throughput interval above one, corrected sign-test p<=0.05, and improvement in both order strata.",
            "Practical gain is reported separately: the observed estimate must reach 5%. Support for at least 5% also requires statistical support and a throughput interval lower bound of at least 1.05.",
            "The plan records inherited LLAMA_, GGML_, TURBO_, OpenMP and device-selection variables. Values of secret-like variable names are omitted. Power state, temperatures and unrelated background workloads are not controlled by this script.",
            "Streamed token IDs may omit incomplete UTF-8 prefixes. Their hashes are compared conservatively, but tokens_predicted supplies throughput counts.",
            "Windows memory samples are taken every 100 ms during measured batches, with boundary samples. Sampled peaks can miss short spikes and exclude loading and warmup.",
            "The benchmark requests temporary Windows system wakefulness and restores the calling thread's execution state afterwards. It does not alter the power plan or prevent manual sleep.",
            "All measurements are retained. A Windows sampling gap above the predeclared max_sample_gap excludes the experiment from confirmation; it can indicate suspension or observer starvation, not a server speedup. This check is unavailable without memory samples and cannot rule out shorter interference.",
        ],
        "runs": [], "completed": False,
    }
    save_json(args.output, records)
    if args.prepare_only:
        print(f"Prepared immutable plan: {args.plan}")
        return 0
    try:
        selected = plan["pairs"][args.pair_start:args.pair_start + args.pair_count]
        for pair in selected:
            for label in pair["order"]:
                run_side(label, pair, plan, args, records)
        records["completed"] = True
    except (Exception, KeyboardInterrupt) as error:
        records["error"] = repr(error)
        print(f"FAILED: {error}", flush=True)
    finally:
        records["summary"] = summarize(plan, records["runs"])
        records["finished_utc"] = utc_now()
        save_json(args.output, records)
    print(json.dumps(records["summary"], indent=2))
    print(f"Results: {args.output}")
    return 0 if records["completed"] else 1


def combine(args):
    blocks = [json.loads(path.read_text(encoding="utf-8")) for path in args.inputs]
    first = blocks[0]
    for block in blocks:
        if block["plan"] != first["plan"] or block["script_sha256"] != first["script_sha256"] or block["platform"] != first["platform"]:
            raise ValueError("blocks must share the exact plan, benchmark script and platform")
    runs = [run for block in blocks for run in block["runs"]]
    result = {
        "schema_version": 1, "created_utc": utc_now(), "plan": first["plan"], "platform": first["platform"],
        "script_sha256": first["script_sha256"], "notes": first["notes"], "input_files": [str(path) for path in args.inputs],
        "completed": all(block["completed"] for block in blocks), "runs": runs, "summary": summarize(first["plan"], runs),
    }
    save_json(args.output, result)
    print(json.dumps(result["summary"], indent=2))
    return 0 if result["completed"] else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    run_parser = commands.add_parser("run", help="Create or continue a fixed experiment plan in a new result file")
    for name in ("baseline", "candidate", "model", "output", "plan"):
        run_parser.add_argument("--" + name, type=pathlib.Path, required=True)
    run_parser.add_argument("--stage", choices=("pilot", "confirmation"), default="confirmation")
    run_parser.add_argument("--concurrency", default="1,4", help="Comma-separated distinct batch sizes")
    for name, default in (
        ("pairs", 12), ("seed", 271828), ("tokens", 64), ("threads", 4), ("threads-batch", 4),
        ("slots", 4), ("context", 8192), ("batch", 512), ("ubatch", 512), ("gpu-layers", 0),
        ("warmups", 1), ("prompt-repeat", 1), ("pair-start", 0),
    ):
        run_parser.add_argument("--" + name, type=int, default=default)
    run_parser.add_argument("--pair-count", type=int, help="Number of pairs in this block, otherwise all remaining pairs")
    run_parser.add_argument("--timeout", type=float, default=300)
    run_parser.add_argument("--max-sample-gap", type=float, default=5.0, help="Maximum Windows memory-sampling gap in seconds for confirmation")
    run_parser.add_argument("--prompt", help="Use this text for all prompts instead of the built-in set")
    run_parser.add_argument("--prepare-only", action="store_true")
    for name in ("common", "baseline", "candidate"):
        run_parser.add_argument(f"--{name}-args-json", default="[]", help="JSON array of additional server arguments, recorded in the plan")
    combine_parser = commands.add_parser("summarize", help="Combine disjoint run blocks from the same fixed plan")
    combine_parser.add_argument("inputs", type=pathlib.Path, nargs="+")
    combine_parser.add_argument("--output", type=pathlib.Path, required=True)
    args = parser.parse_args()
    if args.output.exists():
        parser.error("output already exists; preserve raw measurements and choose a new output file")
    args.output = args.output.resolve()
    if args.command == "summarize":
        return combine(args)
    try:
        args.concurrency = [int(value) for value in args.concurrency.split(",")]
        for name in ("common", "baseline", "candidate"):
            value = json.loads(getattr(args, name + "_args_json"))
            if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
                raise ValueError(f"--{name}-args-json must be a JSON array of strings")
            setattr(args, name + "_args", value)
        if args.pairs < 2 or args.pairs % 2:
            raise ValueError("--pairs must be a positive even number, with at least two pairs")
        if args.stage == "confirmation" and args.pairs < 8:
            raise ValueError("confirmation requires at least eight pairs; use --stage pilot for shorter experiments")
        for name in ("tokens", "threads", "threads_batch", "slots", "context", "batch", "ubatch", "warmups", "prompt_repeat", "timeout", "max_sample_gap"):
            if getattr(args, name) <= 0:
                raise ValueError(f"--{name.replace('_', '-')} must be positive")
        if args.tokens < 2:
            raise ValueError("at least two output tokens are required to measure decode")
        if not args.concurrency or min(args.concurrency) <= 0 or len(set(args.concurrency)) != len(args.concurrency):
            raise ValueError("concurrency levels must be distinct positive integers")
        if args.pair_count is None:
            args.pair_count = args.pairs - args.pair_start
        if args.pair_start < 0 or args.pair_count <= 0 or args.pair_start + args.pair_count > args.pairs:
            raise ValueError("requested pair range is outside the experiment plan")
        for name in ("baseline", "candidate", "model"):
            path = getattr(args, name).resolve()
            if not path.is_file():
                raise ValueError(f"{name} file does not exist: {path}")
            setattr(args, name, path)
        args.plan = args.plan.resolve()
        if args.plan == args.output:
            raise ValueError("plan and output must be different files")
    except (ValueError, json.JSONDecodeError) as error:
        parser.error(str(error))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with keep_awake():
        return run(args)


if __name__ == "__main__":
    raise SystemExit(main())
