import argparse
import concurrent.futures
import json
import pathlib
import socket
import subprocess
import time
import urllib.error
import urllib.request


def check(binary, model, output, batch_threads):
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    base = f"http://127.0.0.1:{port}"
    log_path = output.with_name(f"{output.stem}-batch-{batch_threads}.server.log")

    def request(path, data=None):
        body = None if data is None else json.dumps(data).encode()
        req = urllib.request.Request(base + path, body, {"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=30) as response:
            return json.load(response)

    def completion(prompt):
        result = request("/completion", {
            "prompt": prompt,
            "n_predict": 32,
            "temperature": 0,
            "ignore_eos": True,
            "cache_prompt": False,
            "return_tokens": True,
        })
        assert len(result["tokens"]) == 32, result
        return {"tokens": result["tokens"], "content": result["content"]}

    record = {"generation_threads": 2, "batch_threads": batch_threads, "sleep_cycles": 0, "matches": 0}
    command = [str(binary.resolve()), "-m", str(model.resolve()), "--host", "127.0.0.1", "--port", str(port),
               "-c", "2048", "-b", "64", "-ub", "64", "-t", "2", "-tb", str(batch_threads), "-np", "2",
               "-ngl", "0", "--sleep-idle-seconds", "1", "--offline", "--no-webui"]
    with log_path.open("wb") as log:
        process = subprocess.Popen(command, stdout=log, stderr=log, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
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

            prompts = ["Once upon a time, a little cat lived in a garden. " * 8,
                       "A kind boy went to the park with his friend. " * 8]
            expected = [completion(prompt) for prompt in prompts]
            for _ in range(2):
                deadline = time.monotonic() + 15
                while not request("/props")["is_sleeping"]:
                    if process.poll() is not None or time.monotonic() > deadline:
                        raise RuntimeError("server did not enter sleep")
                    time.sleep(0.1)
                record["sleep_cycles"] += 1
                with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
                    actual = list(pool.map(completion, prompts * 2))
                for index, result in enumerate(actual):
                    assert result == expected[index % 2], {"index": index, "actual": result, "expected": expected[index % 2]}
                record["matches"] += len(actual)
            record["passed"] = True
        except Exception as error:
            record["passed"] = False
            record["error"] = repr(error)
        finally:
            if process.poll() is None:
                process.terminate()
            try:
                process.wait(timeout=20)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=20)

    log_text = log_path.read_text(errors="replace")
    marker = f"CPU threadpools: generation = 2, batch = {batch_threads}, shared = {int(batch_threads == 2)}"
    record["pool_initializations"] = log_text.count(marker)
    record["passed"] = record["passed"] and record["pool_initializations"] == 3
    return record


def main():
    parser = argparse.ArgumentParser(description="Check server CPU threadpool reuse and sleep/resume with a small GGUF model.")
    parser.add_argument("binary", type=pathlib.Path)
    parser.add_argument("output", type=pathlib.Path)
    parser.add_argument("--model", type=pathlib.Path, required=True)
    args = parser.parse_args()
    records = [check(args.binary, args.model, args.output, count) for count in (2, 4)]
    args.output.write_text(json.dumps(records, indent=2), encoding="utf-8")
    print(json.dumps(records, indent=2))
    return 0 if all(record["passed"] for record in records) else 1


if __name__ == "__main__":
    raise SystemExit(main())
