"""저장된 rf.links 다시 채점 (scripts/rf_rescore.py)."""

import importlib.util
import json
from pathlib import Path

import yaml
from fastapi.testclient import TestClient
from rf_links_helpers import CAMERA, UPLOAD, links_message, ticks

from rafi.server.app import create_app

ROOT = Path(__file__).parents[1]
spec = importlib.util.spec_from_file_location("rf_rescore", ROOT / "scripts" / "rf_rescore.py")
rf_rescore = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rf_rescore)

WEAKER = {**CAMERA, "tx": "d-cam02", "label": "N02", "peak_strength": 150}  # 4.5점


def write_jsonl(path: Path) -> None:
    with open(path, "w", encoding="utf-8") as f:
        for at in ticks(10):
            f.write(json.dumps(links_message(at, [CAMERA, WEAKER, UPLOAD])) + "\n")


def strict_params(tmp_path: Path) -> Path:
    data = yaml.safe_load((ROOT / "config" / "rf_ws.yaml").read_text(encoding="utf-8"))
    data.update(version="ws-try-strict", cut=5.0)
    path = tmp_path / "strict.yaml"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    return path


def test_compare_two_param_files(tmp_path, capsys):
    jsonl = tmp_path / "links.jsonl"
    write_jsonl(jsonl)
    out = tmp_path / "out"
    code = rf_rescore.main(
        ["--jsonl", str(jsonl), "--ws", str(ROOT / "config" / "rf_ws.yaml"),
         "--ws", str(strict_params(tmp_path)), "--out", str(out)]
    )
    assert code == 0
    text = capsys.readouterr().out
    assert "ws-v1" in text and "ws-try-strict" in text

    base = rf_rescore.read_jsonl(jsonl)
    assert len(base) == 10
    events_v1 = (out / "events_ws-v1.csv").read_text(encoding="utf-8-sig")
    events_strict = (out / "events_ws-try-strict.csv").read_text(encoding="utf-8-sig")
    assert "d-cam02" in events_v1 and "d-cam02" not in events_strict
    assert "d-cam01" in events_strict
    assert "d-lap01" not in events_v1


def test_reads_server_db(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("RAFI_RF_WS", raising=False)
    db = tmp_path / "rafi.db"
    with TestClient(create_app(ROOT / "config" / "rafi.yaml", db)) as client:
        for at in ticks(3):
            client.post("/api/v1/messages", json=links_message(at, [CAMERA]))
    assert rf_rescore.main(["--db", str(db)]) == 0
    assert "rf.links 3틱" in capsys.readouterr().out
