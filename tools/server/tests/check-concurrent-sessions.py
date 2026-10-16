import argparse
import concurrent.futures
import json
import pathlib
import socket
import subprocess
import time
import urllib.error
import urllib.request

parser = argparse.ArgumentParser(description="Check concurrent sessions using a small deterministic GGUF model.")
parser.add_argument("binary", type=pathlib.Path)
parser.add_argument("output", type=pathlib.Path)
parser.add_argument("--model", type=pathlib.Path, required=True)
args = parser.parse_args()
with socket.socket() as listener:
    listener.bind(("127.0.0.1", 0))
    port = listener.getsockname()[1]
base = f"http://127.0.0.1:{port}"


def open_request(path, data=None):
    body = None if data is None else json.dumps(data).encode()
    return urllib.request.urlopen(urllib.request.Request(base + path, body, {"Content-Type": "application/json"}), timeout=60)


def request(path, data=None):
    with open_request(path, data) as response:
        return json.load(response)


def stream(data, first=None, cancel=False):
    chunks = []
    with open_request("/completion", {**data, "stream": True}) as response:
        for line in response:
            if not line.startswith(b"data: ") or line[6:].strip() == b"[DONE]":
                continue
            chunk = json.loads(line[6:])
            chunks.append(chunk)
            if not chunk.get("stop") and chunk.get("tokens"):
                if first:
                    first()
                    first = None
                if cancel:
                    return chunks
    assert chunks[-1]["stop"], chunks[-1]
    return chunks


def normalized(chunks):
    if isinstance(chunks, dict):
        return {"tokens": chunks["tokens"], "content": chunks["content"]}
    return {"tokens": [token for c in chunks for token in c.get("tokens", [])], "content": "".join(c["content"] for c in chunks)}


def payload(prompt, count=64):
    return {"prompt": prompt, "n_predict": count, "temperature": 0, "ignore_eos": True, "cache_prompt": False, "return_tokens": True}


records = {}
log_path = args.output.with_suffix(".server.log")
with log_path.open("wb") as log:
    process = subprocess.Popen([str(args.binary.resolve()), "-m", str(args.model.resolve()), "--host", "127.0.0.1", "--port", str(port), "-c", "8192", "-b", "64", "-ub", "64", "-t", "2", "-tb", "2", "-np", "4", "-ngl", "0", "--cache-ram", "64", "--offline", "--no-webui", "--slots", "-v"], stdout=log, stderr=log, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    try:
        deadline = time.monotonic() + 60
        while True:
            try:
                request("/health")
                break
            except (urllib.error.URLError, TimeoutError):
                if process.poll() is not None or time.monotonic() > deadline:
                    raise RuntimeError("server failed to start")
                time.sleep(0.1)
        cached = {**payload("Once upon a time, a little cat lived in a garden. " * 4, 8), "id_slot": 0, "cache_prompt": True}
        active = {**payload("Write a very long story about a brave knight exploring a castle.", 256), "id_slot": 0}
        b_expected = request("/completion", cached)
        a_expected = request("/completion", active)
        request("/completion", cached)
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            queued = []
            a_actual = stream(active, first=lambda: queued.append(pool.submit(request, "/completion", cached)))
            b_actual = queued[0].result()
        records["busy_slot"] = {"active_matches": normalized(a_actual) == normalized(a_expected), "queued_matches": normalized(b_actual) == normalized(b_expected), "active_count": len(normalized(a_actual)["tokens"])}
        print("busy_slot", records["busy_slot"], flush=True)

        prompts = ["Once upon a time", "A little girl went to the park", "The cat played with a ball", "One day, a kind boy"]
        expected = [normalized(request("/completion", payload(p))) for p in prompts]
        def parallel(index):
            data = payload(prompts[index % len(prompts)])
            result = stream(data) if index % 2 else request("/completion", data)
            return normalized(result) == expected[index % len(prompts)]
        start = time.monotonic()
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            matches = list(pool.map(parallel, range(24)))
        records["parallel"] = {"clients": 8, "slots": 4, "requests": len(matches), "matches": sum(matches), "elapsed_seconds": time.monotonic() - start}
        print("parallel", records["parallel"], flush=True)

        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            cancelled = [pool.submit(stream, payload(prompts[i % 4], 1024), cancel=True) for i in range(4)]
            normal = [pool.submit(parallel, i) for i in range(8)]
            for future in cancelled:
                assert future.result()
            survivors = [future.result() for future in normal]
        deadline = time.monotonic() + 10
        while any(slot["is_processing"] for slot in request("/slots")) and time.monotonic() < deadline:
            time.sleep(0.1)
        idle = not any(slot["is_processing"] for slot in request("/slots"))
        records["cancellation"] = {"survivors": sum(survivors), "requests": len(survivors), "slots_idle": idle}
        print("cancellation", records["cancellation"], flush=True)
        records["passed"] = all(records["busy_slot"][k] for k in ("active_matches", "queued_matches")) and all(matches) and all(survivors) and idle
    except Exception as error:
        records["error"] = repr(error)
        records["passed"] = False
        print("FAIL", repr(error), flush=True)
    finally:
        if process.poll() is None:
            process.terminate()
        process.wait(timeout=20)
        log.flush()
        records["busy_slot_deferred"] = "requested slot is unavailable, defer task" in log_path.read_text(errors="replace")
        args.output.write_text(json.dumps(records, indent=2), encoding="utf-8")
        print(json.dumps(records, indent=2))
raise SystemExit(0 if records.get("passed") and records["busy_slot_deferred"] else 1)
