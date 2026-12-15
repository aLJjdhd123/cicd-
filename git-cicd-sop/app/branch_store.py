"""模拟分支元数据存储。

模拟模式的分支数据保存在 data/branches.json，包含：
name / type / base / created_at / protected
"""

import copy
from datetime import datetime

from . import config as config_store
from .errors import PipelineError
from .storage import read_json, write_json

FILE = "branches.json"
MAINLINE = ["master(main)", "develop", "production(deploy)"]
_branches = None


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def branch_type(name: str) -> str:
    if name in MAINLINE:
        return "mainline"
    if name.startswith("feature/"):
        return "feature"
    if name.startswith("hotfix/"):
        return "hotfix"
    if name.startswith("release/"):
        return "release"
    return "branch"


def protected_names(config: dict) -> list:
    git_config = config.get("git") or {}
    configured = git_config.get("protected_branches")
    return list(configured) if isinstance(configured, list) and configured else list(MAINLINE)


def _seed(config: dict) -> dict:
    names = (config.get("git") or {}).get("mock_branches") or list(MAINLINE)
    protected = set(protected_names(config))
    entries = []
    for name in names:
        kind = branch_type(name)
        entries.append(
            {
                "name": name,
                "type": kind,
                "base": "develop" if kind in ("feature", "hotfix", "release") else None,
                "created_at": "2026-12-08 10:00:00",
                "protected": name in protected,
            }
        )
    return {"branches": entries}


def _save() -> None:
    write_json(FILE, _branches)


def init() -> None:
    """加载/迁移分支数据：首次从 config.git.mock_branches 生成。"""
    global _branches
    config = config_store.get_config()
    _branches = read_json(FILE, _seed(config))
    _branches.setdefault("branches", [])

    existing = {item["name"] for item in _branches["branches"]}
    changed = False

    # 保证主干分支始终存在
    for name in MAINLINE:
        if name not in existing:
            _branches["branches"].append(
                {
                    "name": name,
                    "type": "mainline",
                    "base": None,
                    "created_at": "2026-12-08 10:00:00",
                    "protected": True,
                }
            )
            existing.add(name)
            changed = True

    # 迁移旧 config 中新增的分支
    for name in (config.get("git") or {}).get("mock_branches") or []:
        if name and name not in existing:
            kind = branch_type(name)
            _branches["branches"].append(
                {
                    "name": name,
                    "type": kind,
                    "base": "develop" if kind in ("feature", "hotfix", "release") else None,
                    "created_at": _now(),
                    "protected": False,
                }
            )
            existing.add(name)
            changed = True

    # 同步受保护标记
    protected = set(protected_names(config))
    for item in _branches["branches"]:
        expected = item["name"] in protected
        if bool(item.get("protected")) != expected:
            item["protected"] = expected
            changed = True

    if changed:
        _save()


def ensure() -> None:
    if _branches is None:
        init()


def names() -> list:
    ensure()
    return [item["name"] for item in _branches["branches"]]


def details(protected: set, current: str | None) -> list:
    ensure()
    return [
        {
            "name": item["name"],
            "type": item.get("type", branch_type(item["name"])),
            "base": item.get("base"),
            "created_at": item.get("created_at"),
            "protected": item["name"] in protected,
            "current": item["name"] == current,
        }
        for item in _branches["branches"]
    ]


def _find(name: str) -> dict | None:
    ensure()
    return next((item for item in _branches["branches"] if item["name"] == name), None)


def exists(name: str) -> bool:
    return _find(name) is not None


def get(name: str) -> dict:
    item = _find(name)
    if not item:
        raise PipelineError(f"分支 {name} 不存在")
    return copy.deepcopy(item)


def create(name: str, base: str) -> dict:
    ensure()
    if exists(name):
        raise PipelineError(f"分支 {name} 已存在")
    if not exists(base):
        raise PipelineError(f"基础分支 {base} 不存在")
    item = {
        "name": name,
        "type": branch_type(name),
        "base": base,
        "created_at": _now(),
        "protected": False,
    }
    _branches["branches"].append(item)
    _save()
    return copy.deepcopy(item)


def rename(old_name: str, new_name: str) -> dict:
    ensure()
    if old_name == new_name:
        return get(old_name)
    if not exists(old_name):
        raise PipelineError(f"分支 {old_name} 不存在")
    if exists(new_name):
        raise PipelineError(f"分支 {new_name} 已存在")

    item = _find(old_name)
    item["name"] = new_name
    item["type"] = branch_type(new_name)

    # 同步其他分支的 base 引用
    for other in _branches["branches"]:
        if other.get("base") == old_name:
            other["base"] = new_name

    _save()
    return copy.deepcopy(item)


def delete(name: str) -> dict:
    ensure()
    item = _find(name)
    if not item:
        raise PipelineError(f"分支 {name} 不存在")
    if item["name"] in MAINLINE:
        raise PipelineError("主干分支不允许删除")

    _branches["branches"].remove(item)
    # 其他分支如果以它为 base，回退到被删除分支的 base
    for other in _branches["branches"]:
        if other.get("base") == name:
            other["base"] = item.get("base")

    _save()
    return copy.deepcopy(item)
