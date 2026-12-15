import json
import os
from copy import deepcopy
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.getenv("DATA_DIR", str(BASE_DIR / "data")))
DATA_DIR.mkdir(parents=True, exist_ok=True)


def read_json(name: str, default: dict) -> dict:
    """读取 data 目录下的 JSON；不存在或损坏时用默认值初始化。"""
    path = DATA_DIR / name
    if not path.exists():
        write_json(name, default)
        return deepcopy(default)
    try:
        with path.open("r", encoding="utf-8") as file:
            return json.load(file)
    except (json.JSONDecodeError, OSError):
        return deepcopy(default)


def write_json(name: str, data: dict) -> None:
    """直接覆盖写入，适配 Docker Desktop on Windows 的绑定挂载。"""
    path = DATA_DIR / name
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as file:
        json.dump(data, file, ensure_ascii=False, indent=2)
