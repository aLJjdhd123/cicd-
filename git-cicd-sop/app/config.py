import copy
import json
import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
CONFIG_PATH = Path(os.getenv("CONFIG_PATH", str(BASE_DIR / "config.json")))

DEFAULT_CONFIG = {
    "mode": "mock",
    "adapters": {
        "git": {"mode": "mock"},
        "monitor": {"mode": "mock"},
        "notify": {"mode": "mock"},
    },
    "monitor_total_minutes": 60,
    "thresholds": {
        "cpu": 80,
        "memory": 85,
        "error_rate": 5,
        "latency": 800,
    },
    "git": {
        "provider": "gitlab",
        "base_url": "https://gitlab.com",
        "project_id": "",
        "token": "",
        "source_branch": "feature/PROD_013",
        "target_branch": "production",
        "mock_branches": [
            "master(main)",
            "develop",
            "production(deploy)",
            "feature/PROD_003",
            "feature/PROD_013",
        ],
        "protected_branches": ["master(main)", "develop", "production(deploy)"],
        "branch_prefixes": ["feature/", "hotfix/", "release/"],
        "timeout_seconds": 8,
        "verify_ssl": True,
    },
    "prometheus": {
        "base_url": "",
        "query_cpu": "100 - (avg(rate(node_cpu_seconds_total{mode=\"idle\"}[5m])) * 100)",
        "query_memory": "(1 - node_memory_MemAvailable_bytes / node_memory_MemTotal_bytes) * 100",
        "query_error_rate": "sum(rate(http_requests_total{status=~\"5..\"}[5m])) / sum(rate(http_requests_total[5m])) * 100",
        "query_latency": "histogram_quantile(0.95, sum(rate(http_request_duration_seconds_bucket[5m])) by (le)) * 1000",
        "timeout_seconds": 5,
    },
    "notify": {
        "provider": "wecom",
        "webhook_url": "",
        "timeout_seconds": 5,
    },
}

_config = None


def _deep_merge(base: dict, override: dict) -> dict:
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(base.get(key), dict):
            _deep_merge(base[key], value)
        else:
            base[key] = value
    return base


def _write(config: dict) -> None:
    CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    with CONFIG_PATH.open("w", encoding="utf-8") as file:
        json.dump(config, file, ensure_ascii=False, indent=2)


def _load() -> dict:
    if not CONFIG_PATH.exists():
        config = copy.deepcopy(DEFAULT_CONFIG)
        _write(config)
        return config
    try:
        with CONFIG_PATH.open("r", encoding="utf-8") as file:
            disk = json.load(file)
    except (json.JSONDecodeError, OSError):
        disk = {}

    # 兼容旧配置：没有 adapters 时按顶层 mode 迁移；有部分 adapters 时补齐缺失服务
    if isinstance(disk, dict):
        legacy_mode = disk.get("mode", "mock")
        adapters = disk.setdefault("adapters", {})
        for name in ("git", "monitor", "notify"):
            adapters.setdefault(name, {"mode": legacy_mode})

    return _deep_merge(copy.deepcopy(DEFAULT_CONFIG), disk)


def service_mode(config: dict, service: str) -> str:
    """读取单个服务的模式，兼容旧版顶层 mode。"""
    adapters = config.get("adapters") or {}
    mode = (adapters.get(service) or {}).get("mode") or config.get("mode") or "mock"
    return mode if mode in ("mock", "external") else "mock"


def get_config() -> dict:
    global _config
    if _config is None:
        _config = _load()
    return _config


def update_config(payload: dict) -> dict:
    """更新并持久化配置；空 token / webhook 表示保留原值。"""
    global _config
    allowed = {"mode", "adapters", "monitor_total_minutes", "thresholds", "git", "prometheus", "notify"}
    clean = {key: value for key, value in (payload or {}).items() if key in allowed}

    # 前端出于安全不回显密钥；提交空字符串时视为“不修改”
    git_update = dict(clean.get("git") or {})
    if "token" in git_update and not git_update.get("token"):
        git_update.pop("token")
    if git_update:
        clean["git"] = git_update
    notify_update = dict(clean.get("notify") or {})
    if "webhook_url" in notify_update and not notify_update.get("webhook_url"):
        notify_update.pop("webhook_url")
    if notify_update:
        clean["notify"] = notify_update

    config = copy.deepcopy(get_config())
    _deep_merge(config, clean)

    if config["mode"] not in ("mock", "external"):
        raise ValueError("mode 只能是 mock 或 external")
    adapters = config.get("adapters") or {}
    for name in ("git", "monitor", "notify"):
        mode = (adapters.get(name) or {}).get("mode", "mock")
        if mode not in ("mock", "external"):
            raise ValueError(f"adapters.{name}.mode 只能是 mock 或 external")
    total = int(config.get("monitor_total_minutes", 60))
    if total < 1 or total > 1440:
        raise ValueError("monitor_total_minutes 必须在 1-1440 之间")
    for key in ("cpu", "memory", "error_rate", "latency"):
        if float(config["thresholds"][key]) <= 0:
            raise ValueError(f"阈值 {key} 必须大于 0")

    _write(config)
    _config = config
    return config


def public_config() -> dict:
    """返回给前端的安全配置：不泄露 token / webhook 明文。"""
    config = copy.deepcopy(get_config())
    token = config.get("git", {}).pop("token", "")
    webhook = config.get("notify", {}).pop("webhook_url", "")
    config["git"]["token_set"] = bool(token)
    config["notify"]["webhook_set"] = bool(webhook)
    return config
