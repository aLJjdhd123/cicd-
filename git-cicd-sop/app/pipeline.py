"""流水线状态机、CICD 部署模拟、监控采集与回滚逻辑。

状态流转：
idle -> mr_submitted -> (mr_rejected)
                     -> review -> (review_rejected)
                              -> deploying -> monitoring -> success
                                                       -> alert -> rolled_back
"""

import asyncio
import copy
import os
import random
import re
from datetime import datetime

from . import branch_store
from . import config as config_store
from .adapters.git_adapter import (
    build_git_adapter,
    build_git_test_adapter,
    describe_git_adapter,
)
from .adapters.monitor_adapter import (
    MockMonitorAdapter,
    build_monitor_adapter,
    build_monitor_test_adapter,
    describe_monitor_adapter,
)
from .adapters.notify_adapter import (
    build_notify_adapter,
    build_notify_test_adapter,
    describe_notify_adapter,
)
from .errors import PipelineError
from .storage import read_json, write_json

ACTIVE_STAGES = {"mr_submitted", "review", "deploying", "monitoring", "alert"}
STAGE_LABELS = {
    "idle": "等待提交 MR",
    "mr_submitted": "MR 待审核",
    "mr_rejected": "MR 审核驳回",
    "review": "上线评审中",
    "review_rejected": "评审驳回",
    "deploying": "CICD 部署中",
    "monitoring": "监控观测中",
    "alert": "监控告警",
    "success": "发布成功",
    "rolled_back": "已回滚",
}
DEPLOY_ENVIRONMENTS = ["本地环境", "测试环境", "生产环境"]

pipeline = {}
versions = {}
monitor = {}
flow_task = None
_lock = asyncio.Lock()
spike_ticks = 0
adapter_status = {
    "git": {"last_test_at": None, "last_test_ok": None, "last_error": None},
    "monitor": {"last_test_at": None, "last_test_ok": None, "last_error": None},
    "notify": {"last_test_at": None, "last_test_ok": None, "last_error": None},
}


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _now_time() -> str:
    return datetime.now().strftime("%H:%M:%S")


def _merge(base: dict, override: dict) -> dict:
    for key, value in (override or {}).items():
        if isinstance(value, dict) and isinstance(base.get(key), dict):
            _merge(base[key], value)
        else:
            base[key] = value
    return base


def _default_review() -> dict:
    return {
        "status": "idle",
        "participants": [
            {"role": "技术负责人", "name": "王一号 / 王二号", "result": "idle"},
            {"role": "开发", "name": "张开发", "result": "idle"},
            {"role": "测试", "name": "赵测试", "result": "idle"},
            {"role": "产品经理", "name": "钱产品", "result": "idle"},
        ],
    }


def _default_pipeline() -> dict:
    return {
        "stage": "idle",
        "status": "待MR审核",
        "branch": "feature/PROD_013",
        "release_time": None,
        "rollback_time": None,
        "mr": {
            "id": None,
            "title": "PROD-013 订单流程优化",
            "source": "feature/PROD_013",
            "target": "production",
            "submitter": "张开发",
            "reviewer": "李审核",
            "result": "idle",
            "comment": "",
            "url": "",
            "external": False,
        },
        "review": _default_review(),
        "deploy": {
            "environment": "none",
            "steps": [
                {"name": "本地环境", "status": "idle"},
                {"name": "测试环境", "status": "idle"},
                {"name": "生产环境", "status": "idle"},
            ],
        },
        "branches": [
            {"name": "master(main)", "status": "idle"},
            {"name": "develop", "status": "idle"},
            {"name": "production(deploy)", "status": "idle"},
            {"name": "feature/PROD_003", "status": "idle"},
            {"name": "feature/PROD_013", "status": "idle"},
        ],
        "logs": [],
        "updated_at": _now(),
    }


def _default_versions() -> dict:
    return {
        "current_version": "v1.2.0",
        "previous_stable": "v1.1.9",
        "versions": [
            {
                "version": "v1.2.0",
                "image": "git-cicd-sop:v1.2.0",
                "created_at": "2026-12-08 10:00:00",
                "status": "stable",
                "environment": "production",
                "commit": "a3f91c2",
                "note": "当前稳定版本",
                "snapshot": {
                    "branch": "production(deploy)",
                    "image": "git-cicd-sop:v1.2.0",
                    "created_at": "2026-12-08 10:00:00",
                },
            }
        ],
    }


def _total_minutes() -> int:
    override = os.getenv("MONITOR_TOTAL_MINUTES")
    if override:
        return max(1, int(override))
    return max(1, int(config_store.get_config().get("monitor_total_minutes", 60)))


def _tick_seconds() -> float:
    return max(0.1, float(os.getenv("MONITOR_TICK_SECONDS", "1")))


def _idle_monitor() -> dict:
    config = config_store.get_config()
    total = _total_minutes()
    return {
        "running": False,
        "source_version": versions.get("current_version", "v1.0.0"),
        "started_at": None,
        "elapsed_minutes": 0,
        "total_minutes": total,
        "remaining_minutes": total,
        "thresholds": copy.deepcopy(config["thresholds"]),
        "metrics": {
            "cpu": 0,
            "memory": 0,
            "error_rate": 0,
            "latency": 0,
            "timestamp": None,
            "source": None,
        },
        "history": [],
        "logs": [],
        "abnormal": False,
        "abnormal_ticks": 0,
        "result": "idle",
        "adapter": describe_monitor_adapter(config),
    }


def _log(level: str, message: str) -> None:
    pipeline["logs"].append({"time": _now_time(), "level": level, "message": message})
    pipeline["logs"] = pipeline["logs"][-100:]
    pipeline["updated_at"] = _now()


def _monitor_log(level: str, message: str) -> None:
    monitor["logs"].append({"time": _now_time(), "level": level, "message": message})
    monitor["logs"] = monitor["logs"][-120:]


def _save_pipeline() -> None:
    write_json("pipeline.json", pipeline)


def _save_versions() -> None:
    write_json("version.json", versions)


def _save_all() -> None:
    _save_pipeline()
    _save_versions()


def init() -> None:
    """加载持久化状态；服务异常重启时终止未完成的流水线。"""
    global pipeline, versions, monitor, flow_task, spike_ticks
    config_store.get_config()
    branch_store.init()

    loaded_pipeline = read_json("pipeline.json", _default_pipeline())
    pipeline = _merge(_default_pipeline(), loaded_pipeline)
    loaded_versions = read_json("version.json", _default_versions())
    versions = _merge(_default_versions(), loaded_versions)

    monitor = _idle_monitor()
    spike_ticks = 0
    for service in adapter_status:
        adapter_status[service] = {
            "last_test_at": None,
            "last_test_ok": None,
            "last_error": None,
        }

    if pipeline.get("stage") in ACTIVE_STAGES:
        pipeline["stage"] = "idle"
        pipeline["status"] = "待MR审核"
        _log("warn", "服务重启，检测到未完成的流水线，已重置为待 MR 状态")
        _save_pipeline()

    flow_task = None


async def shutdown() -> None:
    global flow_task
    monitor["running"] = False
    if flow_task and not flow_task.done():
        flow_task.cancel()
        try:
            await flow_task
        except asyncio.CancelledError:
            pass
    flow_task = None


def _service_configured(config: dict, service: str) -> bool:
    if service == "git":
        git_config = config.get("git") or {}
        return bool(git_config.get("project_id") and git_config.get("token"))
    if service == "monitor":
        return bool((config.get("prometheus") or {}).get("base_url"))
    return bool((config.get("notify") or {}).get("webhook_url"))


def get_adapter_status() -> dict:
    config = config_store.get_config()
    providers = {
        "git": (config.get("git") or {}).get("provider", "gitlab"),
        "monitor": "prometheus",
        "notify": (config.get("notify") or {}).get("provider", "wecom"),
    }
    describes = {
        "git": describe_git_adapter(config),
        "monitor": describe_monitor_adapter(config),
        "notify": describe_notify_adapter(config),
    }
    result = {}
    for service in ("git", "monitor", "notify"):
        tested = adapter_status.get(service, {})
        result[service] = {
            "mode": config_store.service_mode(config, service),
            "provider": providers[service],
            "configured": _service_configured(config, service),
            "effective": describes[service],
            "last_test_at": tested.get("last_test_at"),
            "last_test_ok": tested.get("last_test_ok"),
            "last_error": tested.get("last_error"),
        }
    return result


def _record_adapter_test(service: str, ok: bool, error: str | None = None) -> None:
    adapter_status[service] = {
        "last_test_at": _now(),
        "last_test_ok": ok,
        "last_error": error,
    }


def _reset_adapter_test(service: str) -> None:
    adapter_status[service] = {
        "last_test_at": None,
        "last_test_ok": None,
        "last_error": None,
    }


async def set_service_mode(service: str, mode: str, provider: str | None = None) -> dict:
    """按服务切换模拟/外部模式；部署/监控/告警期间禁止切换。"""
    if service not in ("git", "monitor", "notify"):
        raise PipelineError("未知服务，仅支持 git / monitor / notify")
    if mode not in ("mock", "external"):
        raise PipelineError("模式只能是 mock 或 external")

    async with _lock:
        if pipeline["stage"] in ("deploying", "monitoring", "alert"):
            raise PipelineError("流水线运行中，不能切换服务模式")
        config = config_store.get_config()
        if service == "git" and mode == "external" and not _service_configured(config, "git"):
            raise PipelineError("请先填写并保存 Git 项目 ID 和 Token，再切换到外部 Git")

        payload = {"adapters": {service: {"mode": mode}}}
        if service == "notify" and provider:
            if provider not in ("wecom", "webhook"):
                raise PipelineError("通知 provider 只能是 wecom 或 webhook")
            payload["notify"] = {"provider": provider}
            _reset_adapter_test("notify")
        config_store.update_config(payload)

        label = {"git": "Git", "monitor": "监控", "notify": "通知"}[service]
        _log("info", f"服务接入模式更新：{label} → {'外部' if mode == 'external' else '模拟'}")
        _save_pipeline()

    return get_adapter_status()


async def set_all_service_modes(mode: str) -> dict:
    """兼容旧接口：一次性切换三个服务。"""
    if mode not in ("mock", "external"):
        raise PipelineError("模式只能是 mock 或 external")
    async with _lock:
        if pipeline["stage"] in ("deploying", "monitoring", "alert"):
            raise PipelineError("流水线运行中，不能切换服务模式")
        config = config_store.get_config()
        if mode == "external" and not _service_configured(config, "git"):
            raise PipelineError("Git 未配置，不能全部切换到外部模式")
        config_store.update_config(
            {"adapters": {name: {"mode": mode} for name in ("git", "monitor", "notify")}}
        )
        _log("info", f"三个服务统一切换为：{'外部' if mode == 'external' else '模拟'}模式")
        _save_pipeline()
    return get_adapter_status()


def get_status() -> dict:
    config = config_store.get_config()
    modes = [config_store.service_mode(config, name) for name in ("git", "monitor", "notify")]
    if all(mode == "mock" for mode in modes):
        overall_mode = "mock"
    elif all(mode == "external" for mode in modes):
        overall_mode = "external"
    else:
        overall_mode = "mixed"
    return {
        "pipeline": pipeline,
        "current_version": versions.get("current_version"),
        "previous_stable": versions.get("previous_stable"),
        "mode": overall_mode,
        "adapters": {
            "git": describe_git_adapter(config),
            "monitor": describe_monitor_adapter(config),
            "notify": describe_notify_adapter(config),
        },
        "adapter_status": get_adapter_status(),
        "server_time": _now(),
    }


def get_versions() -> dict:
    return versions


def get_monitor() -> dict:
    return monitor


def get_public_config() -> dict:
    config = config_store.get_config()
    return {
        "config": config_store.public_config(),
        "adapters": {
            "git": describe_git_adapter(config),
            "monitor": describe_monitor_adapter(config),
            "notify": describe_notify_adapter(config),
        },
    }


async def update_config(payload: dict) -> dict:
    async with _lock:
        config_store.update_config(payload)
        # 配置变化后，对应的连接测试结果失效
        for service, key in (("git", "git"), ("monitor", "prometheus"), ("notify", "notify")):
            if key in payload:
                _reset_adapter_test(service)
        _log("info", "服务接入配置已更新")
        _save_pipeline()
    return get_public_config()


async def test_git_adapter() -> dict:
    config = config_store.get_config()
    if not _service_configured(config, "git"):
        raise PipelineError("请先填写并保存 Git 项目 ID 和 Token")
    try:
        adapter = build_git_test_adapter(config)
        branches = await adapter.list_branches()
    except Exception as exc:
        _record_adapter_test("git", False, str(exc))
        raise

    _record_adapter_test("git", True)
    async with _lock:
        _log("success", f"Git 连接测试成功：{len(branches)} 个分支")
        _save_pipeline()
    return {
        "ok": True,
        "message": f"Git 连接成功，共 {len(branches)} 个分支",
        "branch_count": len(branches),
        "adapter_status": get_adapter_status(),
    }


async def test_monitor_adapter() -> dict:
    config = config_store.get_config()
    if not _service_configured(config, "monitor"):
        raise PipelineError("请先填写并保存 Prometheus 地址")
    try:
        adapter = build_monitor_test_adapter(config)
        result = await adapter.test_connection()
    except Exception as exc:
        _record_adapter_test("monitor", False, str(exc))
        raise

    _record_adapter_test("monitor", True)
    async with _lock:
        _log("success", f"Prometheus 连接测试成功：{result['instances']} 个实例")
        _save_pipeline()
    return {
        "ok": True,
        "message": f"Prometheus 连接成功，返回 {result['instances']} 个实例",
        "adapter_status": get_adapter_status(),
    }


async def test_notify_adapter() -> dict:
    config = config_store.get_config()
    if not _service_configured(config, "notify"):
        raise PipelineError("请先填写并保存通知 Webhook")
    try:
        adapter = build_notify_test_adapter(config)
        await adapter.send("SOP Demo 通知测试", "这是一条来自 SOP Demo 的测试消息")
    except Exception as exc:
        _record_adapter_test("notify", False, str(exc))
        raise

    _record_adapter_test("notify", True)
    async with _lock:
        _log("success", "通知 Webhook 测试消息发送成功")
        _save_pipeline()
    return {
        "ok": True,
        "message": "通知测试消息发送成功",
        "adapter_status": get_adapter_status(),
    }


async def get_git_branches() -> dict:
    """通过 Git 适配器读取分支列表：模拟分支带元数据，外部分支来自真实平台。"""
    config = config_store.get_config()
    adapter = build_git_adapter(config)
    git_config = config.get("git") or {}
    protected = set(branch_store.protected_names(config))
    current = (pipeline.get("mr") or {}).get("source")

    if adapter.name == "模拟 Git":
        branch_store.ensure()
        details = branch_store.details(protected, current)
        branches = [item["name"] for item in details]
    else:
        branches = await adapter.list_branches()
        details = [
            {
                "name": name,
                "type": branch_store.branch_type(name),
                "base": None,
                "created_at": None,
                "protected": name in protected,
                "current": name == current,
            }
            for name in branches
        ]

    return {
        "ok": True,
        "source": adapter.name,
        "branches": branches,
        "details": details,
        "default_source": git_config.get("source_branch") or "feature/PROD_013",
        "default_target": git_config.get("target_branch") or "production",
        "protected_branches": sorted(protected),
    }


def _validate_branch_name(name: str) -> None:
    """分支名只允许常见 Git 字符，避免空格、特殊符号导致平台拒绝。"""
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,99}", name):
        raise PipelineError("分支名称仅支持字母、数字、点、下划线、斜杠，且必须以字母或数字开头")
    if ".." in name or "//" in name:
        raise PipelineError("分支名称不能包含 .. 或 //")
    if name.endswith(("/", ".", ".lock")):
        raise PipelineError("分支名称不能以 /、. 或 .lock 结尾")


async def create_branch(name: str, base_branch: str) -> dict:
    """创建分支：模拟模式写入 branches.json；外部模式调用真实 Git API。"""
    name = (name or "").strip()
    base = (base_branch or "").strip()
    if not name:
        raise PipelineError("请输入分支名称")
    if not base:
        raise PipelineError("请选择基础分支")
    if name == base:
        raise PipelineError("新分支不能与基础分支同名")
    _validate_branch_name(name)

    async with _lock:
        config = config_store.get_config()
        protected = set(branch_store.protected_names(config))
        if name in protected:
            raise PipelineError("该名称为受保护分支保留名，不能创建")
        adapter = build_git_adapter(config)
        await adapter.create_branch(name, base)
        adapter_name = adapter.name
        _log("success", f"创建分支成功：{base} → {name}（{adapter_name}）")
        _save_pipeline()

    payload = await get_git_branches()
    return {
        "ok": True,
        "message": f"分支 {name} 创建成功",
        "name": name,
        "base": base,
        "source": adapter_name,
        **payload,
    }


async def rename_branch(old_name: str, new_name: str) -> dict:
    """重命名分支：运行中禁止；受保护分支禁止；同步更新当前选择与默认分支。"""
    old_name = (old_name or "").strip()
    new_name = (new_name or "").strip()
    if not old_name:
        raise PipelineError("请选择要编辑的分支")
    if not new_name:
        raise PipelineError("请输入新的分支名称")
    if old_name == new_name:
        raise PipelineError("新分支名称与原名称相同")
    _validate_branch_name(new_name)

    async with _lock:
        if pipeline["stage"] in ACTIVE_STAGES:
            raise PipelineError("流水线运行中，不能重命名分支")
        config = config_store.get_config()
        protected = set(branch_store.protected_names(config))
        if old_name in protected:
            raise PipelineError("受保护分支不允许重命名")
        if new_name in protected:
            raise PipelineError("不能重命名为受保护分支名称")

        adapter = build_git_adapter(config)
        await adapter.rename_branch(old_name, new_name)
        adapter_name = adapter.name

        # 同步当前 MR 源分支与默认源分支
        mr = pipeline.get("mr") or {}
        if mr.get("source") == old_name:
            mr["source"] = new_name
            if pipeline["stage"] == "idle":
                pipeline["branch"] = new_name
            elif pipeline["stage"] in ("mr_rejected", "review_rejected"):
                pipeline["branch"] = f"{new_name} → {mr.get('target', 'production')}"
        if (config.get("git") or {}).get("source_branch") == old_name:
            config_store.update_config({"git": {"source_branch": new_name}})

        _log("success", f"重命名分支：{old_name} → {new_name}（{adapter_name}）")
        _save_pipeline()

    payload = await get_git_branches()
    return {
        "ok": True,
        "message": f"分支已重命名为 {new_name}",
        "old_name": old_name,
        "new_name": new_name,
        "source": adapter_name,
        **payload,
    }


async def delete_branch(name: str) -> dict:
    """删除分支：受保护、当前选中、运行中的分支不允许删除。"""
    name = (name or "").strip()
    if not name:
        raise PipelineError("请选择要删除的分支")

    async with _lock:
        if pipeline["stage"] in ACTIVE_STAGES:
            raise PipelineError("流水线运行中，不能删除分支")
        config = config_store.get_config()
        protected = set(branch_store.protected_names(config))
        if name in protected:
            raise PipelineError("受保护分支不允许删除")
        mr = pipeline.get("mr") or {}
        if mr.get("source") == name:
            raise PipelineError("当前选中的源分支不能删除，请先切换源分支")

        adapter = build_git_adapter(config)
        await adapter.delete_branch(name)
        adapter_name = adapter.name

        # 如果删除的是默认源分支，自动切到 develop 或剩余的第一个分支
        if (config.get("git") or {}).get("source_branch") == name:
            remaining = await adapter.list_branches()
            fallback = "develop" if "develop" in remaining else (remaining[0] if remaining else "")
            config_store.update_config({"git": {"source_branch": fallback}})

        _log("success", f"删除分支：{name}（{adapter_name}）")
        _save_pipeline()

    payload = await get_git_branches()
    return {
        "ok": True,
        "message": f"分支 {name} 已删除",
        "name": name,
        "source": adapter_name,
        **payload,
    }


async def get_mr_status() -> dict:
    """查询当前 MR：外部模式会实时请求 Git 平台状态。"""
    adapter = build_git_adapter(config_store.get_config())
    mr = pipeline["mr"]
    if adapter.name == "外部 Git" and mr.get("id"):
        remote = await adapter.get_mr(mr["id"])
        return {"ok": True, "source": adapter.name, "local": mr, "remote": remote}
    return {"ok": True, "source": adapter.name, "local": mr}


def _branch_display_names(branches: list, source: str) -> list:
    """生成页面展示用的分支列表，并确保选中的源分支在其中。"""
    names = ["master(main)", "develop", "production(deploy)"]
    for name in branches or []:
        if name and name not in names and name != source:
            names.append(name)
        if len(names) >= 4:
            break
    if source and source not in names:
        names.append(source)
    return names


async def submit_mr(source_branch: str | None = None, target_branch: str | None = None) -> dict:
    """提交 MR；支持页面选择源分支，外部模式下调用真实 Git 平台开放 API。"""
    global monitor, spike_ticks
    async with _lock:
        if pipeline["stage"] in ACTIVE_STAGES:
            raise PipelineError("当前流水线正在执行中，请等待结束或先执行回滚")

        config = config_store.get_config()
        git_config = config.get("git") or {}
        source = (source_branch or git_config.get("source_branch") or "feature/PROD_013").strip()
        target = (target_branch or git_config.get("target_branch") or "production").strip()

        # 分支校验：源分支必填，且不能与目标分支相同；Demo 固定合并到 production
        if not source:
            raise PipelineError("请选择源分支")
        if not target:
            raise PipelineError("请选择目标分支")
        if source == target:
            raise PipelineError("源分支不能与目标分支相同")
        if target not in ("production", "production(deploy)"):
            raise PipelineError("当前演示流程仅支持合并到 production(deploy)")
        target = "production"

        adapter = build_git_adapter(config)
        branches = []
        if adapter.name != "外部 Git":
            # 模拟模式严格校验分支；外部模式交给 Git 平台校验，避免只取到前 50 个分支造成误判
            branches = await adapter.list_branches()
            if source not in branches:
                available = "、".join(branches[:8])
                raise PipelineError(f"源分支 {source} 不存在，可选：{available}")

        mr_id = None
        mr_url = ""
        if adapter.name == "外部 Git":
            remote = await adapter.create_mr(
                source,
                target,
                "PROD-013 订单流程优化",
                "SOP Demo 自动创建的模拟 MR",
            )
            mr_id = remote.get("mr_id")
            mr_url = remote.get("url", "")

        pipeline["stage"] = "mr_submitted"
        pipeline["status"] = "待MR审核"
        pipeline["branch"] = f"{source} → {target}"
        pipeline["release_time"] = None
        pipeline["rollback_time"] = None
        pipeline["mr"] = {
            "id": mr_id or "MR-MOCK-001",
            "title": "PROD-013 订单流程优化",
            "source": source,
            "target": target,
            "submitter": "张开发",
            "reviewer": "李审核",
            "result": "pending",
            "comment": "",
            "url": mr_url,
            "external": adapter.name == "外部 Git",
        }
        pipeline["review"] = _default_review()
        pipeline["deploy"] = {
            "environment": "none",
            "steps": [{"name": name, "status": "idle"} for name in DEPLOY_ENVIRONMENTS],
        }
        pipeline["branches"] = [
            {"name": name, "status": "active" if name == source else "idle"}
            for name in _branch_display_names(branches, source)
        ]
        pipeline["logs"] = []
        monitor = _idle_monitor()
        spike_ticks = 0

        _log("info", f"开发提交 MR：{source} → {target}（数据源：{adapter.name}）")
        _save_pipeline()
        return {"ok": True, "message": "MR 已提交，等待审核", "mr": pipeline["mr"]}


async def review_mr(approved: bool, comment: str = "") -> dict:
    """审核 MR：通过后合并分支并进入上线评审。"""
    async with _lock:
        if pipeline["stage"] != "mr_submitted":
            raise PipelineError("当前没有待审核的 MR")

        config = config_store.get_config()
        adapter = build_git_adapter(config)
        mr = pipeline["mr"]
        remote_state = "opened"

        # 外部模式：先拉取真实 MR 状态，再做审核动作
        if adapter.name == "外部 Git" and mr.get("id"):
            remote = await adapter.get_mr(mr["id"])
            remote_state = remote.get("state", "opened")
            mr["remote_state"] = remote_state
            if approved and remote_state == "closed":
                raise PipelineError("外部 Git 平台显示该 MR 已关闭，无法审核通过")
            if not approved:
                try:
                    await adapter.close_mr(mr["id"])
                except Exception:
                    pass

        mr["comment"] = comment
        if not approved:
            mr["result"] = "rejected"
            pipeline["stage"] = "mr_rejected"
            pipeline["status"] = "MR审核驳回"
            _log("error", f"MR 审核驳回：{comment or '代码不符合合并要求'}，流程终止")
            _save_pipeline()
            return {"ok": True, "message": "MR 已驳回，流程终止"}

        # 外部模式：真实合并 MR
        if adapter.name == "外部 Git" and remote_state != "merged":
            await adapter.merge_mr(mr["id"])
            _log("success", "外部 Git 平台 MR 已合并")
        else:
            _log("success", "模拟模式：MR 审核通过，feature 分支已合并")

        mr["result"] = "approved"
        for branch in pipeline["branches"]:
            if branch["name"] in (mr["source"], "develop", "production(deploy)"):
                branch["status"] = "merged"

        # 合并到 production 后进入 Code Review 上线评审会
        pipeline["stage"] = "review"
        pipeline["status"] = "评审中"
        pipeline["branch"] = "production(deploy)"
        pipeline["review"] = {
            "status": "in_progress",
            "participants": [
                {"role": "技术负责人", "name": "王一号 / 王二号", "result": "pending"},
                {"role": "开发", "name": "张开发", "result": "pending"},
                {"role": "测试", "name": "赵测试", "result": "pending"},
                {"role": "产品经理", "name": "钱产品", "result": "pending"},
            ],
        }
        _log("info", "变更已合并至 production(deploy)，进入 Code Review 上线评审会")
        _save_pipeline()
        return {
            "ok": True,
            "message": "MR 审核通过，已进入上线评审会",
            "review": pipeline["review"],
        }


async def start_review() -> dict:
    """发起评审（MR 通过后会自动进入评审，此接口用于外部调用/幂等重试）。"""
    async with _lock:
        if pipeline["stage"] == "review":
            return {"ok": True, "message": "评审会已在进行中"}
        if pipeline["stage"] != "mr_submitted" or pipeline["mr"]["result"] != "approved":
            raise PipelineError("MR 审核通过后才能发起上线评审")
        pipeline["stage"] = "review"
        pipeline["status"] = "评审中"
        _log("info", "发起 Code Review 上线评审会")
        _save_pipeline()
        return {"ok": True, "message": "评审会已发起"}


def _approve_review_locked() -> None:
    pipeline["review"]["status"] = "passed"
    for participant in pipeline["review"]["participants"]:
        participant["result"] = "passed"
    pipeline["stage"] = "deploying"
    pipeline["status"] = "部署中"
    _log("success", "评审会通过，触发 CICD 自动化部署")
    _save_pipeline()


async def review_decision(approved: bool) -> dict:
    """上线评审会结论；通过后异步触发 CICD 部署。"""
    started = False
    async with _lock:
        if pipeline["stage"] != "review":
            raise PipelineError("当前不在上线评审阶段")
        if approved:
            _approve_review_locked()
            started = True
            message = "评审通过，已触发 CICD 部署"
        else:
            pipeline["review"]["status"] = "rejected"
            for participant in pipeline["review"]["participants"]:
                participant["result"] = "rejected"
            pipeline["stage"] = "review_rejected"
            pipeline["status"] = "评审驳回"
            _log("error", "上线评审驳回，流程终止")
            _save_pipeline()
            message = "评审已驳回，流程终止"
    if started:
        _start_flow_task()
    return {"ok": True, "message": message}


async def trigger_deploy() -> dict:
    """直接触发部署（供脚本/外部系统调用）。"""
    started = False
    async with _lock:
        if pipeline["stage"] in ("deploying", "monitoring", "alert"):
            return {"ok": True, "message": "部署/监控已在进行中"}
        if pipeline["stage"] != "review":
            raise PipelineError("评审通过后才能触发部署")
        _approve_review_locked()
        started = True
    if started:
        _start_flow_task()
    return {"ok": True, "message": "已触发 CICD 部署"}


def _start_flow_task() -> None:
    global flow_task
    if flow_task and not flow_task.done():
        return
    flow_task = asyncio.create_task(_deploy_flow())


def _next_version() -> str:
    best_major, best_minor = 1, 2
    for item in versions.get("versions", []):
        try:
            parts = str(item.get("version", "")).lstrip("v").split(".")
            major, minor = int(parts[0]), int(parts[1]) if len(parts) > 1 else 0
        except (ValueError, IndexError):
            continue
        if (major, minor) > (best_major, best_minor):
            best_major, best_minor = major, minor
    return f"v{best_major}.{best_minor + 1}.0"


async def _deploy_flow() -> None:
    """CICD 链路 A：本地 -> 测试 -> 生产，然后进入监控链路 B。"""
    try:
        async with _lock:
            old_current = versions.get("current_version", "v1.0.0")
            new_version = _next_version()
            now = _now()
            entry = {
                "version": new_version,
                "image": f"git-cicd-sop:{new_version}",
                "created_at": now,
                "status": "deploying",
                "environment": "production",
                "commit": "".join(random.choices("0123456789abcdef", k=7)),
                "note": "CICD 自动部署版本",
                "snapshot": {
                    "branch": "production(deploy)",
                    "image": f"git-cicd-sop:{new_version}",
                    "created_at": now,
                },
            }
            versions["versions"].insert(0, entry)
            versions["current_version"] = new_version
            versions["previous_stable"] = old_current
            pipeline["deploy"] = {
                "environment": "none",
                "steps": [{"name": name, "status": "idle"} for name in DEPLOY_ENVIRONMENTS],
            }
            _log("info", f"CICD：创建版本 {new_version}，镜像标记 {entry['image']}")
            _save_all()

        for index, environment in enumerate(DEPLOY_ENVIRONMENTS):
            async with _lock:
                for step_index, step in enumerate(pipeline["deploy"]["steps"]):
                    if step_index < index:
                        step["status"] = "done"
                    elif step_index == index:
                        step["status"] = "running"
                    else:
                        step["status"] = "idle"
                pipeline["deploy"]["environment"] = environment
                _log("info", f"CICD：开始部署至{environment} ...")
                _save_pipeline()

            await asyncio.sleep(1.2)

            async with _lock:
                pipeline["deploy"]["steps"][index]["status"] = "done"
                _log("success", f"CICD：{environment}部署完成")
                if environment == "生产环境":
                    pipeline["release_time"] = _now()
                    _log("success", f"生产环境全量发布完成：{versions['current_version']}")
                _save_pipeline()

        # 链路 B：启动监控观测
        async with _lock:
            total = _total_minutes()
            monitor.clear()
            monitor.update(_idle_monitor())
            monitor.update(
                {
                    "running": True,
                    "source_version": versions["current_version"],
                    "started_at": _now(),
                    "total_minutes": total,
                    "remaining_minutes": total,
                    "result": "monitoring",
                    "adapter": describe_monitor_adapter(config_store.get_config()),
                }
            )
            _monitor_log("info", f"启动监控：观测对象 {versions['current_version']}，窗口 {total} 个模拟分钟")
            pipeline["stage"] = "monitoring"
            pipeline["status"] = "监控观测中"
            pipeline["branch"] = "production(deploy)"
            _log("info", f"CICD：启动大盘监控，持续观测 {total} 个模拟分钟")
            _save_pipeline()

        await _monitoring_loop(total)
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # 保证后台任务异常不会吞掉界面状态
        async with _lock:
            _log("error", f"CICD 部署失败：{exc}")
            pipeline["stage"] = "alert"
            pipeline["status"] = "告警异常"
            _save_pipeline()


def _spike_metrics() -> dict:
    return {
        "cpu": round(random.uniform(88, 97), 1),
        "memory": round(random.uniform(82, 90), 1),
        "error_rate": round(random.uniform(7, 14), 2),
        "latency": random.randint(900, 1500),
    }


def _exceeded(metrics: dict, thresholds: dict) -> list:
    """阈值判断：任意指标超过配置阈值即产生告警。"""
    result = []
    checks = [
        ("cpu", "CPU", "%"),
        ("memory", "内存", "%"),
        ("error_rate", "错误率", "%"),
        ("latency", "响应耗时", "ms"),
    ]
    for key, label, unit in checks:
        value = float(metrics.get(key, 0))
        threshold = float(thresholds.get(key, 0))
        if value > threshold:
            result.append(f"{label} {value}{unit} > 阈值 {threshold}{unit}")
    return result


async def _monitoring_loop(total: int) -> None:
    """链路 B：每秒采集一次指标，模拟一小时观测窗口。"""
    global spike_ticks
    for minute in range(1, total + 1):
        await asyncio.sleep(_tick_seconds())

        config = config_store.get_config()
        adapter = build_monitor_adapter(config)
        source = adapter.name
        fallback_note = None
        try:
            metrics = await adapter.collect()
        except Exception as exc:
            # 外部监控不可用时自动回退模拟指标，避免演示中断
            metrics = await MockMonitorAdapter().collect()
            source = "模拟监控（外部失败回退）"
            fallback_note = str(exc)

        alert_text = ""
        auto_rollback = None
        async with _lock:
            if not monitor.get("running"):
                return

            # 模拟异常注入只覆盖模拟监控数据
            if spike_ticks > 0 and source.startswith("模拟监控"):
                metrics = _spike_metrics()
                spike_ticks -= 1

            thresholds = copy.deepcopy(config["thresholds"])
            exceeded = _exceeded(metrics, thresholds)
            monitor["thresholds"] = thresholds
            monitor["metrics"] = {**metrics, "timestamp": _now_time(), "source": source}
            monitor["history"].append(
                {"time": _now_time(), **metrics, "abnormal": bool(exceeded)}
            )
            monitor["history"] = monitor["history"][-max(total, 60):]
            monitor["elapsed_minutes"] = minute
            monitor["remaining_minutes"] = total - minute
            monitor["adapter"] = source

            if fallback_note:
                _monitor_log("warn", f"外部监控拉取失败，已回退模拟指标：{fallback_note}")

            if exceeded:
                monitor["abnormal"] = True
                monitor["abnormal_ticks"] += 1
                alert_text = "；".join(exceeded)
                _monitor_log(
                    "error",
                    f"第 {minute} 分钟 | CPU {metrics['cpu']}% | 内存 {metrics['memory']}% | "
                    f"错误率 {metrics['error_rate']}% | 响应 {metrics['latency']}ms | 告警：{alert_text}",
                )
                if monitor["abnormal_ticks"] == 1:
                    pipeline["stage"] = "alert"
                    pipeline["status"] = "告警异常"
                    _log("error", f"监控指标超过阈值：{alert_text}")
                    _save_pipeline()
                # 连续 5 个周期异常则自动回滚，仍支持手动立即回滚
                if monitor["abnormal_ticks"] >= 5:
                    _monitor_log("error", "连续 5 个观测周期指标异常，自动触发回滚")
                    auto_rollback = _rollback_locked("连续 5 个周期指标异常，自动回滚")
            else:
                if monitor["abnormal_ticks"] > 0:
                    _monitor_log("success", "指标恢复正常")
                monitor["abnormal"] = False
                monitor["abnormal_ticks"] = 0
                if pipeline["stage"] == "alert":
                    pipeline["stage"] = "monitoring"
                    pipeline["status"] = "监控观测中"
                    _log("success", "监控指标恢复正常，继续观测")
                _monitor_log(
                    "info",
                    f"第 {minute} 分钟 | CPU {metrics['cpu']}% | 内存 {metrics['memory']}% | "
                    f"错误率 {metrics['error_rate']}% | 响应 {metrics['latency']}ms | 全部正常",
                )

            if auto_rollback:
                _save_all()

        if auto_rollback:
            await _send_notification(
                "版本回滚通知",
                f"{auto_rollback['from']} 发布后监控异常，已自动回滚至 {auto_rollback['to']}。",
            )
            return

        if alert_text:
            await _send_notification(
                "监控告警通知",
                f"版本 {monitor['source_version']} 监控指标异常：{alert_text}",
            )

    # 监控窗口结束且未触发回滚 -> 发布成功
    async with _lock:
        if not monitor.get("running"):
            return
        monitor["running"] = False
        monitor["result"] = "success"
        monitor["abnormal"] = False
        pipeline["stage"] = "success"
        pipeline["status"] = "发布成功"
        current = versions.get("current_version")
        for item in versions.get("versions", []):
            if item["version"] == current:
                item["status"] = "stable"
                item["environment"] = "production"
                break
        _monitor_log("success", "监控窗口结束，全部指标正常，发布成功")
        _log(
            "success",
            f"监控 {total} 个模拟分钟指标正常，{current} 发布成功，已生成上线报告并发送通知",
        )
        release_time = pipeline.get("release_time") or _now()
        pipeline["release_report"] = {
            "version": current,
            "release_time": release_time,
            "monitor_minutes": total,
            "metrics": copy.deepcopy(monitor.get("metrics", {})),
            "result": "success",
        }
        _save_all()

    await _send_notification(
        "发布成功通知",
        f"版本 {current} 已发布至生产环境。\n发布时间：{release_time}\n"
        f"监控窗口：{total} 个模拟分钟，全部指标正常。",
    )


def _rollback_locked(reason: str) -> dict:
    """回滚逻辑：切换 current_version 到上一稳定版本，并同步监控对象。"""
    current = versions.get("current_version")
    items = versions.get("versions", [])
    current_index = next((index for index, item in enumerate(items) if item["version"] == current), -1)
    if current_index < 0:
        raise PipelineError(f"版本记录中不存在当前版本 {current}")

    target = next(
        (item for item in items[current_index + 1:] if item.get("status") == "stable"),
        None,
    )
    if not target:
        raise PipelineError("没有可回滚的历史稳定版本")

    current_item = items[current_index]
    if current_item.get("status") in ("stable", "deploying"):
        current_item["status"] = "rolled_back"

    target_version = target["version"]
    versions["current_version"] = target_version

    # 扩展点：如需真实切换容器镜像，可在此调用镜像仓库 API 或 docker pull <target["image"]>，
    # 然后重启/替换生产服务；本 Demo 用版本指针模拟部署切换。

    target_index = items.index(target)
    older_stable = next(
        (item for item in items[target_index + 1:] if item.get("status") == "stable"),
        None,
    )
    versions["previous_stable"] = older_stable["version"] if older_stable else None

    pipeline["stage"] = "rolled_back"
    pipeline["status"] = "已回滚"
    pipeline["branch"] = "production(deploy)"
    pipeline["rollback_time"] = _now()
    pipeline["rollback_report"] = {
        "from": current,
        "to": target_version,
        "reason": reason,
        "time": pipeline["rollback_time"],
    }

    monitor["running"] = False
    monitor["result"] = "rolled_back"
    monitor["source_version"] = target_version
    monitor["abnormal"] = False
    monitor["abnormal_ticks"] = 0
    _monitor_log("warn", f"回滚完成，监控观测对象已切换至 {target_version}（旧版本镜像可直接拉起）")
    _log("warn", f"{reason}：版本 {current} → {target_version}，监控对象同步切换")

    _save_all()
    return {"from": current, "to": target_version, "reason": reason}


async def rollback(reason: str = "手动触发回滚") -> dict:
    async with _lock:
        if pipeline["stage"] not in ("monitoring", "alert", "success"):
            raise PipelineError("仅监控中、告警或发布成功后支持回滚")
        result = _rollback_locked(reason)

    await _send_notification(
        "版本回滚通知",
        f"已执行回滚：{result['from']} → {result['to']}。原因：{reason}",
    )
    return {
        "ok": True,
        "message": f"已回滚到上一稳定版本 {result['to']}",
        **result,
    }


async def inject_spike() -> dict:
    """演示用：注入 12 个周期的模拟异常指标。"""
    global spike_ticks
    async with _lock:
        if not monitor.get("running"):
            raise PipelineError("监控未运行，无法注入异常")
        config = config_store.get_config()
        if (
            config.get("mode") == "external"
            and (config.get("prometheus") or {}).get("base_url")
        ):
            raise PipelineError("外部 Prometheus 模式不支持注入模拟异常，请切换到模拟模式")
        spike_ticks = 12
        _monitor_log("warn", "已注入模拟异常：未来 12 个观测周期指标将超过阈值")
        return {"ok": True, "message": "已注入模拟异常，请观察监控面板告警"}


async def _send_notification(title: str, message: str) -> None:
    """通知发送失败不影响主流程，仅记录日志。"""
    config = config_store.get_config()
    adapter = build_notify_adapter(config)
    try:
        result = await adapter.send(title, message)
        detail = result.get("detail", "发送成功")
        level = "info"
    except Exception as exc:
        detail = f"发送失败：{exc}"
        level = "warn"

    async with _lock:
        _log(level, f"通知[{adapter.name}]：{title} — {detail}")
        _save_pipeline()
