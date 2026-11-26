import signal
import sqlite3
import tarfile
from contextlib import closing

import pytest

from memecoin.config import AppConfig
from memecoin.operations.migration import export_code, export_data
from memecoin.operations.supervisor import main
from memecoin.wallets.lock import collector_lock


def test_code_package_excludes_secrets_and_data_and_preserves_dirty_source(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src/app.py").write_text("modified = True")
    (tmp_path / "src/.env.local").write_text("private")
    (tmp_path / ".env").write_text("private")
    (tmp_path / "data").mkdir()
    (tmp_path / "data/token.key").write_text("private")
    archive = tmp_path / "exports/code.tar.gz"
    result = export_code(tmp_path, archive)
    with tarfile.open(archive) as package:
        assert package.getnames() == ["src/app.py"]
        assert package.extractfile("src/app.py").read() == b"modified = True"
    assert not result["includes_env"]
    assert archive.with_suffix(".gz.sha256").exists()
    with pytest.raises(ValueError):
        export_code(tmp_path, archive)


def test_data_export_requires_stop_and_unlocked_collectors(tmp_path):
    cfg = AppConfig()
    with pytest.raises(ValueError, match="detener"):
        export_data(tmp_path, tmp_path / "data.tar.gz", cfg)
    (tmp_path / "data/operations").mkdir(parents=True)
    (tmp_path / "data/operations/supervisor.stop").touch()
    with collector_lock(tmp_path / cfg.wallets.state_path):
        with pytest.raises(ValueError, match="activa"):
            export_data(tmp_path, tmp_path / "data.tar.gz", cfg)
    assert not (tmp_path / "data.tar.gz").exists()


def test_data_export_preserves_database_and_omits_runtime_markers(tmp_path):
    (tmp_path / "data/operations").mkdir(parents=True)
    (tmp_path / "data/operations/supervisor.stop").touch()
    (tmp_path / "data/operations/status.json").write_text('{"pid":123}')
    db_path = tmp_path / "data/state/rpc_credits.sqlite3"
    db_path.parent.mkdir()
    with closing(sqlite3.connect(db_path)) as db:
        db.execute("CREATE TABLE credits (count INTEGER)")
        db.execute("INSERT INTO credits VALUES (123)")
        db.commit()
    archive = tmp_path / "snapshot.tar.gz"
    export_data(tmp_path, archive, AppConfig())
    with tarfile.open(archive) as package:
        assert package.getnames() == ["data/state/rpc_credits.sqlite3"]
        restored = tmp_path / "restored.db"
        restored.write_bytes(package.extractfile(package.getnames()[0]).read())
    with closing(sqlite3.connect(restored)) as db:
        assert db.execute("SELECT count FROM credits").fetchone()[0] == 123


def test_sigterm_flush_path_does_not_leave_a_stop_marker_blocking_next_boot(tmp_path, monkeypatch):
    def serve(root, *_):
        signal.getsignal(signal.SIGTERM)(signal.SIGTERM, None)
        assert (root / "data/operations/supervisor.stop").exists()

    monkeypatch.setattr("memecoin.operations.supervisor.serve", serve)
    previous = signal.getsignal(signal.SIGTERM)
    main(["run", "--root", str(tmp_path)])
    assert signal.getsignal(signal.SIGTERM) == previous
    assert not (tmp_path / "data/operations/supervisor.stop").exists()


def test_explicit_stop_marker_remains_after_signal(tmp_path, monkeypatch):
    main(["stop", "--root", str(tmp_path)])
    monkeypatch.setattr(
        "memecoin.operations.supervisor.serve",
        lambda *_: signal.getsignal(signal.SIGTERM)(signal.SIGTERM, None),
    )
    main(["run", "--root", str(tmp_path)])
    assert (tmp_path / "data/operations/supervisor.stop").exists()
