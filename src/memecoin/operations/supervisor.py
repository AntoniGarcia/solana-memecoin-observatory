"""Un supervisor local: exclusión mutua, salida ordenada y reinicio con espera."""

import argparse
import hashlib
import json
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

from ..config import load_config, load_env_file
from ..wallets.lock import collector_lock
from .control import atomic_json, read_state

COMPONENTS = {
    "listener": ("memecoin.runner_live", [], 900),
    "wallets": ("memecoin.wallets.runner", ["watch"], 2400),
    "news": ("memecoin.news.runner", ["watch"], 1200),
    "review": ("memecoin.operations.review", ["watch"], 600),
}


def stale(last_progress, now, limit):
    return now - last_progress > limit


def kill_tree(process):
    if os.name == "nt":
        # Popen owns this live PID. Include Windows venv redirector descendants.
        subprocess.run(  # noqa: S603
            [
                str(Path(os.environ["SystemRoot"]) / "System32/taskkill.exe"),
                "/PID",
                str(process.pid),
                "/T",
                "/F",
            ],
            capture_output=True,
            check=False,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
    else:
        process.kill()


class Child:
    def __init__(self, name, root, env_file, config):
        self.name, self.root = name, root
        self.module, self.args, self.stale_s = COMPONENTS[name]
        self.env_file, self.config = env_file, config
        self.process, self.handle = None, None
        self.failures, self.next_start = 0, 0
        self.started, self.last_progress, self.size = 0, 0, 0
        self.stop_at, self.stop_reason = None, None
        self.stop_file = root / "data/operations" / f"{name}.stop"
        self.log = None
        self.exit_code = None

    def start(self, now):
        self.stop_file.unlink(missing_ok=True)
        self.log = self.root / "data/operations/logs" / f"{self.name}-{time.time_ns()}.jsonl"
        self.log.parent.mkdir(parents=True, exist_ok=True)
        self.handle = self.log.open("ab", buffering=0)
        executable = (
            str(Path(sys.executable).with_name("python.exe")) if os.name == "nt" else sys.executable
        )
        command = [
            executable,
            "-u",
            "-m",
            self.module,
            "--config",
            self.config,
            "--env-file",
            self.env_file,
            "--stop-file",
            str(self.stop_file),
            *self.args,
        ]
        try:
            self.process = subprocess.Popen(  # noqa: S603 -- fixed module list; no shell
                command,
                cwd=self.root,
                stdout=self.handle,
                stderr=subprocess.STDOUT,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except Exception:
            self.handle.close()
            self.handle = None
            raise
        self.started = self.last_progress = now
        self.size, self.stop_at, self.stop_reason = 0, None, None

    def request_stop(self, reason, now):
        if self.stop_at is None:
            self.stop_file.touch()
            self.stop_at, self.stop_reason = now, reason

    def tick(self, now):
        if self.process is None:
            if now >= self.next_start:
                self.start(now)
            return
        code = self.process.poll()
        if code is not None:
            self.exit_code = code
            self.handle.close()
            self.process, self.handle = None, None
            self.failures = self.failures + 1 if now - self.started < 300 else 1
            self.next_start = now + min(300, 10 * 2 ** min(self.failures - 1, 5))
            return
        size = self.log.stat().st_size
        if size != self.size:
            self.size, self.last_progress = size, now
        if stale(self.last_progress, now, self.stale_s):
            self.request_stop("stalled_log", now)
        if self.stop_at is not None and now - self.stop_at > 180:
            kill_tree(self.process)

    def state(self):
        return {
            "pid": self.process.pid if self.process else None,
            "log": str(self.log) if self.log else None,
            "last_progress": self.last_progress,
            "started_at": self.started,
            "exit_code": self.exit_code,
            "restart_at": self.next_start,
            "stop_reason": self.stop_reason,
        }


def serve(root, env_file, config):
    directory = root / "data/operations"
    directory.mkdir(parents=True, exist_ok=True)
    # A stop marker intentionally survives restarts. Only the explicit start command removes it.
    stop = directory / "supervisor.stop"
    children = [Child(name, root, env_file, config) for name in COMPONENTS]
    with collector_lock(directory / "supervisor"):
        # After a supervisor crash its children may still be alive. Ask them to exit
        # before removing their stop markers, and verify their OS locks are released.
        previous = directory / "status.json"
        state = read_state(previous)
        if state["status"] == "unreadable":
            digest = hashlib.sha256(previous.read_bytes()).hexdigest()[:16]
            backup = previous.with_name(f"status-corrupt-{digest}.json")
            if not backup.exists():
                shutil.copy2(previous, backup)
        # Always check locks: even a missing/stale status file can leave live children.
        # Do not use PIDs from the status file to kill processes; they can be reused.
        if not stop.exists():
            load_env_file(str(root / env_file))
            cfg = load_config(str(root / config))
            locks = [
                root / cfg.storage.raw_dir / "listener",
                root / cfg.wallets.state_path,
                root / cfg.news.state_path,
                directory / "review",
            ]
            for child in children:
                child.stop_file.touch()
            deadline = time.monotonic() + 180
            while True:
                busy = False
                for path in locks:
                    try:
                        with collector_lock(path):
                            pass
                    except ValueError:
                        busy = True
                if not busy:
                    break
                if time.monotonic() >= deadline:
                    raise RuntimeError("recolector anterior no se detuvo; no crear duplicados")
                time.sleep(1)
        try:
            while not stop.exists():
                now = time.time()
                for child in children:
                    child.tick(now)
                atomic_json(
                    directory / "status.json",
                    {
                        "at": now,
                        "pid": os.getpid(),
                        "status": "running",
                        "components": {c.name: c.state() for c in children},
                    },
                )
                time.sleep(2)
        except KeyboardInterrupt:
            pass
        finally:
            for child in children:
                if child.process:
                    child.request_stop("supervisor_shutdown", time.time())
            deadline = time.monotonic() + 180
            while (
                any(c.process and c.process.poll() is None for c in children)
                and time.monotonic() < deadline
            ):
                time.sleep(1)
            for child in children:
                if child.process and child.process.poll() is None:
                    kill_tree(child.process)
                if child.handle:
                    child.handle.close()
            atomic_json(
                directory / "status.json",
                {"at": time.time(), "pid": os.getpid(), "status": "stopped"},
            )


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("command", choices=("run", "status", "stop"))
    ap.add_argument("--root", default=".")
    ap.add_argument("--env-file", default=".env")
    ap.add_argument("--config", default="config/default.toml")
    args = ap.parse_args(argv)
    root = Path(args.root).resolve()
    directory = root / "data/operations"
    if args.command == "stop":
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "supervisor.stop").touch()
    elif args.command == "status":
        print(json.dumps(read_state(directory / "status.json"), indent=2))
    else:
        # systemd/Docker send SIGTERM. Let the normal stop-file shutdown flush children.
        previous_handler = signal.getsignal(signal.SIGTERM)
        signal_marker = False

        def request_shutdown(_signum, _frame):
            nonlocal signal_marker
            directory.mkdir(parents=True, exist_ok=True)
            if not (directory / "supervisor.stop").exists():
                (directory / "supervisor.stop").touch()
                signal_marker = True

        signal.signal(signal.SIGTERM, request_shutdown)
        try:
            serve(root, args.env_file, args.config)
        finally:
            if signal_marker:
                (directory / "supervisor.stop").unlink(missing_ok=True)
            signal.signal(signal.SIGTERM, previous_handler)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
