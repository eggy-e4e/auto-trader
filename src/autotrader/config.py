import json
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = Path(os.environ.get("AUTOTRADER_DATA_DIR", str(ROOT / "data")))


def load_config(path=None):
    if path:
        cfg_path = Path(path)
    elif os.environ.get("AUTOTRADER_CONFIG"):
        cfg_path = Path(os.environ["AUTOTRADER_CONFIG"])
    else:
        cfg_path = ROOT / "config.json"
        if not cfg_path.exists() and (ROOT / "config.example.json").exists():
            cfg_path = ROOT / "config.example.json"
    return json.loads(cfg_path.read_text(encoding="utf-8"))


def stop_file_exists():
    return (DATA_DIR / "STOP").exists()
