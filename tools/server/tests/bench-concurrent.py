"""Compare two local servers with the same uncached streaming workload."""

import argparse
import concurrent.futures
import ctypes
import hashlib
import json
import os
import pathlib
import platform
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


def file_hash(path):
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def percentile(values, fraction):
    ordered = sorted(values)
    position = (len(ordered) - 1) * fraction
    lower = int(position)
    upper = min(lower + 1, len(ordered) - 1)
    return ordered[lower] + (ordered[upper] - ordered[lower]) * (position - lower)


def process_memory(pid):
    if os.name != "nt":
        return None

    from ctypes import wintypes

    class MemoryCounters(ctypes.Structure):
        _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD)] + [
            (name, ctypes.c_size_t) for name in (
                "PeakWorkingSetSize", "WorkingSetSize", "QuotaPeakPagedPoolUsage",
                "QuotaPagedPoolUsage", "QuotaPeakNonPagedPoolUsage", "QuotaNonPagedPoolUsage",
                "PagefileUsage", "PeakPagefileUsage", "PrivateUsage",
            )
        ]

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    psapi = ctypes.WinDLL("psapi", use_last_error=True)
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    psapi.GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.POINTER(MemoryCounters), wintypes.DWORD]
    handle = kernel.OpenProcess(0x0410, False, pid)
    if not handle:
        return None
    try:
        counters = MemoryCounters()
        counters.cb = ctypes.sizeof(counters)
        if not psapi.GetProcessMemoryInfo(handle, ctypes.byref(counters), counters.cb):
            return None
        return {
            "working_set_bytes": counters.WorkingSetSize,
            "private_commit_bytes": counters.PrivateUsage,
            "lifetime_peak_working_set_bytes": counters.PeakWorkingSetSize,
        }
    finally:
        kernel.CloseHandle(handle)


def stream_request(base, index, args, barrier):
    prompt = (args.prompt or PROMPTS[index % len(PROMPTS)]) * args.prompt_repeat
    data = {
        "prompt": prompt,
        "n_predict": args.tokens,
        "temperature": 0,
        "seed": 1234,
        "ignore_eos": True,
        "cache_prompt": False,
        "return_tokens": True,
        "stream": True,
    }
    request = urllib.request.Request(base + "/completion", json.dumps(data).encode(), {"Content-Type": "application/json"})
    barrier.wait(timeout=args.timeout)
    started = time.perf_counter()
    first_token = None
    tokens = []
    content = []
    final = None
    with urllib.request.urlopen(request, timeout=args.timeout) as response:
        for line in response:
            if not line.startswith(b"data:"):
                continue
            event = line[5:].strip()
            if event == b"[DONE]":
                continue
            chunk = json.loads(event)
            if "error" in chunk:
                raise RuntimeError(chunk["error"])
            chunk_tokens = chunk.get("tokens", [])
            if first_token is None and chunk_tokens:
                first_token = time.perf_counter()
            tokens.extend(chunk_tokens)
            content.append(chunk.get("content", ""))
            if chunk.get("stop"):
                final = chunk
    ended = time.perf_counter()
    if final is None or first_token is None:
        raise RuntimeError("stream ended without a final result or generated tokens")
    if final["tokens_predicted"] != args.tokens:
        raise RuntimeError(f"unexpected token count: {len(tokens)} streamed, {final['tokens_predicted']} reported")
    if final.get("truncated"):
        raise RuntimeError("request exceeded its context; reduce the prompt or increase --context")
    return {
        "request_index": index,
        "prompt_sha256": hashlib.sha256(prompt.encode()).hexdigest(),
        "tokens": final["tokens_predicted"],
        "streamed_token_ids": len(tokens),
        "streamed_tokens_sha256": hashlib.sha256(json.dumps(tokens, separators=(",", ":")).encode()).hexdigest(),
        "content_sha256": hashlib.sha256("".join(content).encode()).hexdigest(),
        "ttft_ms": (first_token - started) * 1000,
        "latency_ms": (ended - started) * 1000,
        "tokens_evaluated": final.get("tokens_evaluated"),
        "tokens_cached": final.get("tokens_cached"),
        "server_timings": final.get("timings"),
    }


def batch(base, concurrency, args):
    barrier = threading.Barrier(concurrency + 1)
    with concurrent.futures.ThreadPoolExecutor(max_workers=concurrency) as pool:
        futures = [pool.submit(stream_request, base, index, args, barrier) for index in range(concurrency)]
        started = time.perf_counter()
        barrier.wait(timeout=args.timeout)
        results = [future.result() for future in futures]
        elapsed = time.perf_counter() - started
    return {
        "concurrency": concurrency,
        "elapsed_seconds": elapsed,
        "total_tokens": sum(result["tokens"] for result in results),
        "tokens_per_second": sum(result["tokens"] for result in results) / elapsed,
        "requests": results,
    }


def run_server(label, run_index, args):
    binary = getattr(args, label)
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    base = f"http://127.0.0.1:{port}"
    command = [
        str(binary), "-m", str(args.model), "--host", "127.0.0.1", "--port", str(port),
        "-ngl", str(args.gpu_layers), "-t", str(args.threads), "-tb", str(args.threads),
        "-np", str(args.slots), "-c", str(args.context), "-b", str(args.batch), "-ub", str(args.ubatch),
        "-ctk", "f16", "-ctv", "f16", "--offline", "--no-webui",
    ]
    log_path = args.output.with_suffix(f".r{run_index:02d}-{label}.server.log")
    record = {"version": label, "run_index": run_index, "argv": command, "server_log": str(log_path), "batches": []}
    with log_path.open("wb") as log:
        process = subprocess.Popen(command, stdout=log, stderr=log, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        try:
            deadline = time.monotonic() + args.timeout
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
            for concurrency in args.concurrency:
                batch(base, concurrency, args)  # Warm each batch size before measurement.
                measured = batch(base, concurrency, args)
                measured["memory_after_batch"] = process_memory(process.pid)
                record["batches"].append(measured)
                print(f"{label} run {run_index + 1}, clients {concurrency}: {measured['tokens_per_second']:.2f} tokens/s", flush=True)
        finally:
            if process.poll() is None:
                process.terminate()
            try:
                process.wait(timeout=20)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=20)
    return record


def summarize(runs, levels):
    summary = []
    for level in levels:
        row = {"concurrency": level, "versions": {}}
        hashes = {}
        for label in ("baseline", "candidate"):
            batches = [batch for run in runs if run["version"] == label for batch in run["batches"] if batch["concurrency"] == level]
            requests = [request for batch in batches for request in batch["requests"]]
            if not requests:
                continue
            latencies = [request["latency_ms"] for request in requests]
            ttfts = [request["ttft_ms"] for request in requests]
            hashes[label] = {}
            for request in requests:
                hashes[label].setdefault(request["request_index"], set()).add((request["tokens"], request["content_sha256"]))
            row["versions"][label] = {
                "runs": len(batches),
                "requests": len(requests),
                "median_batch_tokens_per_second": statistics.median(batch["tokens_per_second"] for batch in batches),
                "batch_tokens_per_second": [batch["tokens_per_second"] for batch in batches],
                "ttft_p50_ms": percentile(ttfts, 0.50),
                "ttft_p95_ms": percentile(ttfts, 0.95),
                "latency_p50_ms": percentile(latencies, 0.50),
                "latency_p95_ms": percentile(latencies, 0.95),
                "output_hashes_stable": all(len(values) == 1 for values in hashes[label].values()),
            }
        if len(row["versions"]) == 2:
            before = row["versions"]["baseline"]["median_batch_tokens_per_second"]
            after = row["versions"]["candidate"]["median_batch_tokens_per_second"]
            row["candidate_throughput_change_percent"] = (after / before - 1) * 100
            row["output_hash_sets_match"] = hashes["baseline"] == hashes["candidate"]
        summary.append(row)
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", type=pathlib.Path, required=True)
    parser.add_argument("--candidate", type=pathlib.Path, required=True)
    parser.add_argument("--model", type=pathlib.Path, required=True)
    parser.add_argument("--output", type=pathlib.Path, required=True)
    parser.add_argument("--concurrency", default="1,4,8", help="Comma-separated client counts")
    parser.add_argument("--repeats", type=int, default=2, help="Runs per version; two repeats use ABBA order")
    parser.add_argument("--tokens", type=int, default=64)
    parser.add_argument("--threads", type=int, default=4)
    parser.add_argument("--slots", type=int, default=4)
    parser.add_argument("--context", type=int, default=8192)
    parser.add_argument("--batch", type=int, default=512)
    parser.add_argument("--ubatch", type=int, default=512)
    parser.add_argument("--gpu-layers", type=int, default=0)
    parser.add_argument("--timeout", type=float, default=300, help="Server startup and socket timeout in seconds")
    parser.add_argument("--prompt", help="Use this prompt for every client instead of the built-in prompt set")
    parser.add_argument("--prompt-repeat", type=int, default=1, help="Repeat each prompt to increase prefill work")
    args = parser.parse_args()
    try:
        args.concurrency = [int(value) for value in args.concurrency.split(",")]
    except ValueError:
        parser.error("--concurrency must contain comma-separated integers")
    for name in ("repeats", "tokens", "threads", "slots", "context", "batch", "ubatch", "timeout", "prompt_repeat"):
        if getattr(args, name) <= 0:
            parser.error(f"--{name.replace('_', '-')} must be positive")
    if not args.concurrency or any(value <= 0 for value in args.concurrency) or len(set(args.concurrency)) != len(args.concurrency):
        parser.error("--concurrency must contain distinct positive integers")
    for name in ("baseline", "candidate", "model"):
        path = getattr(args, name).resolve()
        if not path.is_file():
            parser.error(f"{name} file does not exist: {path}")
        setattr(args, name, path)
    args.output = args.output.resolve()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    order = [label for repetition in range(args.repeats) for label in (("baseline", "candidate") if repetition % 2 == 0 else ("candidate", "baseline"))]
    records = {
        "schema_version": 1,
        "created_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "platform": platform.platform(),
        "python": platform.python_version(),
        "logical_cpus": os.cpu_count(),
        "settings": {name: str(value) if isinstance(value, pathlib.Path) else value for name, value in vars(args).items()},
        "order": order,
        "model_sha256": file_hash(args.model),
        "executables": {},
        "notes": [
            "Each server process warms every concurrency level with one excluded batch; measured requests set cache_prompt=false.",
            "Throughput includes prompt processing, queueing, generation and HTTP delivery. Process startup is excluded.",
            "TTFT starts when each synchronized client begins its request and ends at the first streamed token ID.",
            "Percentiles use linear interpolation over a small sample; inspect raw requests and repeat before generalizing.",
            "Windows memory is sampled after each batch. Lifetime peak working set includes model loading and warmup; private commit is a point sample.",
            "Output comparisons use generated token counts and exact text hashes; matching hashes do not measure model quality.",
            "Streamed token IDs can omit incomplete UTF-8 prefixes. Their count and hash are diagnostic only; throughput uses tokens_predicted.",
        ],
        "runs": [],
    }
    try:
        for label in ("baseline", "candidate"):
            binary = getattr(args, label)
            version = subprocess.run([str(binary), "--version"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=30, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            records["executables"][label] = {"path": str(binary), "sha256": file_hash(binary), "version_output": version.stdout.decode(errors="replace"), "version_exit_code": version.returncode}
        for index, label in enumerate(order):
            records["runs"].append(run_server(label, index, args))
            records["summary"] = summarize(records["runs"], args.concurrency)
            args.output.write_text(json.dumps(records, indent=2), encoding="utf-8")
        records["completed"] = True
    except (Exception, KeyboardInterrupt) as error:
        records["error"] = repr(error)
        records["completed"] = False
        print(f"FAILED: {error}", flush=True)
    finally:
        records["summary"] = summarize(records["runs"], args.concurrency)
        args.output.write_text(json.dumps(records, indent=2), encoding="utf-8")
    print(json.dumps(records["summary"], indent=2))
    print(f"Results: {args.output}")
    return 0 if records["completed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
