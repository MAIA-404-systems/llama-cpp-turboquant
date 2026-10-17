import argparse
import concurrent.futures
import json
import pathlib
import socket
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.request


parser = argparse.ArgumentParser(description="Check that deferred requests can use a free slot behind a busy pinned request.")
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
    return urllib.request.urlopen(urllib.request.Request(base + path, body, {"Content-Type": "application/json"}), timeout=30)


def request(path, data=None):
    with open_request(path, data) as response:
        return json.load(response)


def payload(count=16):
    return {"prompt": "Once upon a time", "n_predict": count, "temperature": 0, "ignore_eos": True, "cache_prompt": False, "return_tokens": True}


def hold_slot(slot, started, stop):
    with open_request("/completion", {**payload(-1), "stream": True, "id_slot": slot}) as response:
        for line in response:
            if line.startswith(b"data: "):
                chunk = json.loads(line[6:])
                if chunk.get("tokens"):
                    started.set()
                if stop.is_set():
                    return
                if chunk.get("stop"):
                    raise AssertionError("holder stopped before cancellation")


def wait_until(predicate, description, timeout=10):
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() >= deadline:
            raise AssertionError(f"timed out waiting for {description}")
        time.sleep(0.01)


records = {}
log_path = args.output.with_suffix(".server.log")
with tempfile.TemporaryDirectory(prefix="llama-deferred-") as slot_path, log_path.open("wb") as log:
    process = subprocess.Popen([str(args.binary.resolve()), "-m", str(args.model.resolve()), "--host", "127.0.0.1", "--port", str(port), "-c", "4096", "-b", "64", "-ub", "64", "-t", "2", "-tb", "2", "-np", "2", "-ngl", "0", "--cache-ram", "0", "--offline", "--no-webui", "--slots", "--slot-save-path", slot_path, "-v"], stdout=log, stderr=log, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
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
        expected = request("/completion", payload())
        for kind in ("wrapped_completion", "slot_erase"):
            started = [threading.Event(), threading.Event()]
            stop = [threading.Event(), threading.Event()]
            with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
                holders = [pool.submit(hold_slot, i, started[i], stop[i]) for i in range(2)]
                try:
                    wait_until(lambda: all(event.is_set() for event in started), "two occupied slots")
                    def deferred_count():
                        return log_path.read_text(errors="replace").count("defer task, id_task")
                    before = deferred_count()
                    if kind == "wrapped_completion":
                        blocked = pool.submit(request, "/completion", {**payload(), "id_slot": 2})
                    else:
                        blocked = pool.submit(request, "/slots/2?action=erase", {})
                    wait_until(lambda: deferred_count() > before, "pinned request deferral")
                    before = deferred_count()
                    runnable = pool.submit(request, "/completion", payload())
                    wait_until(lambda: deferred_count() > before, "generic request deferral")
                    release_time = time.monotonic()
                    stop[1].set()
                    passed = False
                    error = None
                    try:
                        result = runnable.result(timeout=2)
                        passed = result["tokens"] == expected["tokens"] and not blocked.done()
                    except concurrent.futures.TimeoutError:
                        error = "free slot remained idle behind the pinned request"
                    records[kind] = {"passed": passed, "seconds_after_slot_release": time.monotonic() - release_time, "pinned_still_waiting": not blocked.done(), "error": error}
                    print(kind, records[kind], flush=True)
                finally:
                    for event in stop:
                        event.set()
                    for holder in holders:
                        holder.result(timeout=10)
            wait_until(lambda: not any(slot["is_processing"] for slot in request("/slots")), "idle slots")
        records["passed"] = all(records[kind]["passed"] for kind in ("wrapped_completion", "slot_erase"))
    except Exception as error:
        records["error"] = repr(error)
        records["passed"] = False
    finally:
        if process.poll() is None:
            process.terminate()
        process.wait(timeout=20)
        args.output.write_text(json.dumps(records, indent=2), encoding="utf-8")
        print(json.dumps(records, indent=2))
raise SystemExit(0 if records.get("passed") else 1)
