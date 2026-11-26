"""Paquetes para migrar a un VPS; código sin secretos y datos sólo con captura detenida."""

import argparse
import hashlib
import io
import json
import sqlite3
import tarfile
import tempfile
from contextlib import ExitStack, closing
from pathlib import Path

from ..config import load_config, load_env_file
from ..wallets.lock import collector_lock

CODE_DIRS = ("src", "config", "deploy", "scripts", "docs", "tests")
CODE_FILES = ("pyproject.toml", "README.md", "Dockerfile", "docker-compose.yml")
DATA_DIRS = ("raw", "parquet", "state", "news", "wallets")


def regular_files(root):
    for path in sorted(root.rglob("*")):
        if any(p in {"__pycache__", ".pytest_cache", ".git", ".venv"} for p in path.parts):
            continue
        if path.is_symlink():
            raise ValueError("no se exportan enlaces simbólicos")
        if path.is_file() and path.suffix not in {".pyc", ".key", ".pem"}:
            if not path.name.startswith(".env"):
                yield path


def write_archive(root, output, files, *, databases=False):
    output = Path(output).resolve()
    if output.exists():
        raise ValueError("el paquete ya existe; elegir otro nombre para conservarlo")
    output.parent.mkdir(parents=True, exist_ok=True)
    count = 0
    with tempfile.TemporaryDirectory() as scratch:
        with output.open("xb") as handle, tarfile.open(fileobj=handle, mode="w:gz") as archive:
            for path in files:
                if path.resolve() == output or not path.resolve().is_relative_to(root):
                    raise ValueError("archivo fuera del proyecto o paquete dentro de su entrada")
                relative = path.relative_to(root).as_posix()
                source = path
                if databases and path.suffix in {".sqlite3", ".db"}:
                    source = Path(scratch) / f"database-{count}.sqlite3"
                    with closing(
                        sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
                    ) as db:
                        if db.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                            raise ValueError("base SQLite dañada; no exportar como válida")
                        with closing(sqlite3.connect(source)) as destination:
                            db.backup(destination)
                info = archive.gettarinfo(str(source), arcname=relative)
                info.uid = info.gid = 0
                info.uname = info.gname = ""
                info.mode = 0o600 if databases else 0o644
                if not databases and path.suffix in {".sh", ".service", ".timer"}:
                    content = source.read_bytes().replace(b"\r\n", b"\n")
                    info.size = len(content)
                    archive.addfile(info, io.BytesIO(content))
                else:
                    with source.open("rb") as data:
                        archive.addfile(info, data)
                count += 1
    with output.open("rb") as handle:
        digest = hashlib.file_digest(handle, "sha256").hexdigest()
    output.with_suffix(output.suffix + ".sha256").write_text(
        f"{digest}  {output.name}\n", encoding="ascii"
    )
    return {"package": str(output), "files": count, "sha256": digest, "includes_env": False}


def export_code(root, output):
    root = Path(root).resolve()
    files = [root / name for name in CODE_FILES if (root / name).is_file()]
    for name in CODE_DIRS:
        files.extend(regular_files(root / name))
    return write_archive(root, output, files)


def export_data(root, output, cfg):
    root = Path(root).resolve()
    if not (root / "data/operations/supervisor.stop").exists():
        raise ValueError("detener primero la captura; no generar un corte con procesos activos")
    paths = [
        root / "data/operations/supervisor",
        root / cfg.storage.raw_dir / "listener",
        root / cfg.wallets.state_path,
        root / cfg.news.state_path,
        root / "data/operations/review",
    ]
    # Custom state outside data is deliberately refused: do not silently omit quota/history.
    for path in (
        cfg.storage.raw_dir,
        cfg.storage.parquet_dir,
        cfg.wallets.state_path,
        cfg.news.state_path,
        cfg.rpc.credit_state_path,
        cfg.tracking.pending_state_path,
        cfg.prefilter.state_path,
    ):
        if path and not any(
            (root / path).resolve().is_relative_to(root / "data" / directory)
            for directory in DATA_DIRS
        ):
            raise ValueError("hay rutas fuera de los directorios exportados; ajustar la migración")
    with ExitStack() as stack:
        for path in paths:
            stack.enter_context(collector_lock(path))
        files = []
        for directory in DATA_DIRS:
            files.extend(
                p
                for p in regular_files(root / "data" / directory)
                if not p.name.endswith((".lock", "-wal", "-shm", "-journal", ".tmp"))
            )
        files.extend(sorted((root / "data/operations").glob("*.sqlite3")))
        files.extend(regular_files(root / "data/operations/reports"))
        return write_archive(root, output, files, databases=True)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("kind", choices=("code", "data"))
    ap.add_argument("--root", default=".")
    ap.add_argument("--output", required=True)
    args = ap.parse_args(argv)
    root = Path(args.root).resolve()
    if args.kind == "code":
        result = export_code(root, args.output)
    else:
        load_env_file(str(root / ".env"))
        result = export_data(root, args.output, load_config(root / "config/default.toml"))
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
