"""Benchmark the actual HTTP service and CPU worker in an isolated run directory."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from datetime import datetime
import json
import os
from pathlib import Path
import platform
import secrets
import socket
import subprocess
import sys
from threading import Event, Thread
from time import perf_counter, sleep

import httpx
import psutil
from PIL import Image, ImageOps

from receipt_io import write_json


def timed(client, method, path, **kwargs):
    start = perf_counter()
    response = client.request(method, path, **kwargs)
    return response, perf_counter() - start


def wait_until(check, children, seconds=280):
    deadline = perf_counter() + seconds
    while perf_counter() < deadline:
        if any(child.poll() is not None for child in children):
            raise RuntimeError("Service or worker exited. See local process logs.")
        result = check()
        if result:
            return result
        sleep(.25)
    raise TimeoutError("Benchmark timed out. See local process logs.")


def stop(child):
    if child.poll() is None:
        descendants = psutil.Process(child.pid).children(recursive=True)
        for process in reversed(descendants):
            try:
                process.terminate()
            except psutil.NoSuchProcess:
                pass
        child.terminate()
        child.wait(timeout=20)
        _, alive = psutil.wait_procs(descendants, timeout=5)
        for process in alive:
            process.kill()


def api_rss(process):
    # Windows virtual environments launch the real interpreter as a child.
    return max(entry.memory_info().rss for entry in [process, *process.children(recursive=True)])


def paired_images(output, source):
    from pillow_heif import register_heif_opener

    register_heif_opener()
    with Image.open(source) as image:
        pixels = ImageOps.exif_transpose(image).convert("RGB")
    paths = [output / f"paired-{index}.jpg" for index in (1, 2)]
    for index, path in enumerate(paths, 1):
        pixels.save(path, quality=95, comment=f"Private benchmark copy {index}".encode())
    with Image.open(paths[0]) as first, Image.open(paths[1]) as second:
        if first.tobytes() != second.tobytes() or paths[0].read_bytes() == paths[1].read_bytes():
            raise RuntimeError("Paired images must have identical decoded pixels and distinct file bytes")
    return paths


def run(output, inputs, options, same_pixels=False):
    output = output.resolve()
    output.mkdir(parents=True, exist_ok=False)
    source_labels = [path.name for path in inputs]
    if same_pixels:
        inputs = paired_images(output, inputs[0])
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    token = secrets.token_urlsafe(32)
    env = {key: value for key, value in os.environ.items() if not key.startswith("RECEIPT_API_")}
    env.update(RECEIPT_API_PORT=str(port), RECEIPT_API_STORAGE=str(output / "private"),
               RECEIPT_API_CREDENTIALS=json.dumps([{
                   "token": token, "actor": "benchmark", "tenant": "benchmark", "scopes": ["recognition"],
               }]), RECEIPT_API_REQUESTS_PER_MINUTE="1500",
               PYTHONUNBUFFERED="1", PYTHONIOENCODING="utf-8")
    if os.getenv("RECEIPT_API_MODEL_CACHE"):
        env["RECEIPT_API_MODEL_CACHE"] = os.environ["RECEIPT_API_MODEL_CACHE"]
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    children = []
    with ExitStack() as resources:
        def launch(module, log_file):
            stream = resources.enter_context((output / log_file).open("wb"))
            child = subprocess.Popen([sys.executable, "-m", module], env=env, stdout=stream,
                                     stderr=subprocess.STDOUT, creationflags=flags)
            resources.callback(stop, child)
            children.append(child)
            return child

        client = resources.enter_context(httpx.Client(
            base_url=f"http://127.0.0.1:{port}", headers={"Authorization": f"Bearer {token}"}, timeout=35))

        def healthy(endpoint):
            try:
                return client.get(endpoint).status_code == 200
            except httpx.TransportError:
                return False

        started = perf_counter()
        api = launch("receipt_api.app", "api.log")
        wait_until(lambda: healthy("/health/live"), children)
        api_startup = perf_counter() - started
        worker_start = perf_counter()
        launch("receipt_api.worker", "worker.log")
        wait_until(lambda: healthy("/health/ready"), children)
        worker_startup = perf_counter() - worker_start
        memory = psutil.Process(api.pid)
        api_peak = api_rss(memory)
        stopping = Event()

        def monitor_api_memory():
            nonlocal api_peak
            processes = [memory, *memory.children(recursive=True)]
            while not stopping.wait(.02):
                for process in processes:
                    try:
                        api_peak = max(api_peak, process.memory_info().rss)
                    except psutil.NoSuchProcess:
                        pass

        monitor = Thread(target=monitor_api_memory, daemon=True)
        monitor.start()

        def stop_monitor():
            stopping.set()
            monitor.join()

        resources.callback(stop_monitor)

        def upload(path):
            with path.open("rb") as source:
                response, wall = timed(client, "POST", "/api/v1/receipts/analyze",
                                       files={"file": (path.name, source)}, data={"options": json.dumps(options)})
            response.raise_for_status()
            return path, response.json(), wall, response.headers["Server-Timing"]

        with ThreadPoolExecutor(max_workers=len(inputs)) as executor:
            queued = list(executor.map(upload, inputs))
        runs = []
        for path, job, upload_seconds, server_timing in queued:
            def completed():
                nonlocal api_peak
                response, latency = timed(client, "GET", job["status_url"])
                response.raise_for_status()
                state = response.json()
                api_peak = max(api_peak, api_rss(memory))
                if state["status"] in {"COMPLETED", "FAILED", "CANCELLED"}:
                    return state, latency
                return None

            state, status_seconds = wait_until(completed, children)
            if state["status"] != "COMPLETED":
                raise RuntimeError(str(state))
            response, result_seconds = timed(client, "GET", state["result_url"])
            response.raise_for_status()
            result = response.json()
            receipt_url = "/api/v1/receipts/" + state["receipt_id"]
            metadata = client.get(receipt_url).json()
            published = client.get(receipt_url + "/artifacts").json()["artifacts"]
            timestamps = [datetime.fromisoformat(state[key]) for key in ("created_at", "started_at", "completed_at")]
            runs.append({
                "input_label": path.name, "source": metadata["source"], "upload_http_seconds": upload_seconds,
                "server_timing": server_timing, "queue_wait_seconds": (timestamps[1]-timestamps[0]).total_seconds(),
                "processing_seconds": (timestamps[2]-timestamps[1]).total_seconds(),
                "status_http_seconds": status_seconds, "result_http_seconds": result_seconds,
                "processing": metadata["processing"], "artifact_bytes": sum(item["size_bytes"] for item in published),
                "artifact_count": len(published), "summary": result["summary"], "outcome": result["extraction_outcome"],
                "catalog_version": result["catalog_version"], "engine_version": result["engine_version"],
                "knowledge_version": result["knowledge_version"], "model_version": result["model_version"],
            })
        api_peak = max(api_peak, api_rss(memory))
        write_json(output / "benchmark.json", {
            "api_startup_seconds": api_startup, "worker_startup_seconds": worker_startup,
            "api_peak_sampled_rss": api_peak, "parallel_submissions": len(inputs), "worker_concurrency": 1,
            "original_inputs": source_labels, "identical_decoded_pixels": same_pixels,
            "recognition_options": options, "platform": platform.platform(), "cpu": platform.processor(),
            "physical_cores": psutil.cpu_count(logical=False), "logical_cores": psutil.cpu_count(),
            "host_memory_bytes": psutil.virtual_memory().total, "python": platform.python_version(), "jobs": runs,
        })


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--image", required=True, action="append", type=Path)
    parser.add_argument("--recover", action="store_true")
    parser.add_argument("--same-pixels", action="store_true")
    args = parser.parse_args()
    if args.same_pixels and len(args.image) != 1:
        parser.error("--same-pixels requires exactly one source image")
    run(args.output, args.image, {"deskew": True, "description_recovery": args.recover,
                                 "financial_recovery": args.recover}, args.same_pixels)


if __name__ == "__main__":
    main()
