from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import pipeline
from .errors import AdapterError, PipelineError

BASE_DIR = Path(__file__).resolve().parent.parent
STATIC_DIR = BASE_DIR / "static"


class UTF8JSONResponse(JSONResponse):
    """显式声明 UTF-8，兼容 Windows PowerShell 5 对中文 JSON 的解码。"""

    media_type = "application/json; charset=utf-8"


@asynccontextmanager
async def lifespan(app: FastAPI):
    # 启动时加载 JSON 状态，关闭时终止后台监控任务
    pipeline.init()
    yield
    await pipeline.shutdown()


app = FastAPI(
    title="Git 分支与 CICD 上线流程 SOP Demo",
    lifespan=lifespan,
    default_response_class=UTF8JSONResponse,
)


@app.exception_handler(PipelineError)
async def pipeline_error_handler(request, exc: PipelineError):
    return UTF8JSONResponse(status_code=400, content={"ok": False, "message": str(exc)})


@app.exception_handler(AdapterError)
async def adapter_error_handler(request, exc: AdapterError):
    return UTF8JSONResponse(status_code=502, content={"ok": False, "message": str(exc)})


class ReviewPayload(BaseModel):
    approved: bool
    comment: str = ""


class SubmitMRPayload(BaseModel):
    source_branch: str | None = None
    target_branch: str | None = None


class CreateBranchPayload(BaseModel):
    name: str
    base_branch: str


class RenameBranchPayload(BaseModel):
    old_name: str
    new_name: str


class DecisionPayload(BaseModel):
    approved: bool


class ModePayload(BaseModel):
    mode: str


class ServiceModePayload(BaseModel):
    mode: str
    provider: str | None = None


@app.get("/api/health")
async def health():
    return {"ok": True, "service": "git-cicd-sop", "time": pipeline._now()}


@app.get("/api/status")
async def status():
    """流水线状态：当前节点、分支、发布时间、状态、版本与适配器信息。"""
    return pipeline.get_status()


@app.get("/api/versions")
async def version_list():
    """版本清单，用于历史版本展示和回滚脚本读取。"""
    return pipeline.get_versions()


@app.get("/api/monitor")
async def monitor_data():
    """监控指标、历史和日志。"""
    return pipeline.get_monitor()


@app.get("/api/git/branches")
async def git_branches():
    """读取分支列表；外部模式会调用真实 Git 平台 API。"""
    return await pipeline.get_git_branches()


@app.post("/api/git/branches")
async def create_branch(payload: CreateBranchPayload):
    """创建分支；模拟模式写入 branches.json，外部模式调用真实 Git API。"""
    return await pipeline.create_branch(payload.name, payload.base_branch)


@app.patch("/api/git/branches")
async def rename_branch(payload: RenameBranchPayload):
    """重命名分支；外部模式为创建新分支 + 删除旧分支。"""
    return await pipeline.rename_branch(payload.old_name, payload.new_name)


@app.delete("/api/git/branches")
async def delete_branch(name: str):
    """删除分支；受保护分支、当前选中分支、运行中的分支不可删除。"""
    return await pipeline.delete_branch(name)


@app.get("/api/mr/status")
async def mr_status():
    """查询 MR 状态；外部模式会实时拉取 Git 平台状态。"""
    return await pipeline.get_mr_status()


@app.get("/api/config")
async def get_config():
    """安全配置（不返回 token / webhook 明文）。"""
    return pipeline.get_public_config()


@app.post("/api/config")
async def save_config(payload: dict):
    try:
        result = await pipeline.update_config(payload)
        return {"ok": True, "message": "配置已保存", **result}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.get("/api/adapters/status")
async def adapters_status():
    """三个服务各自的模式、配置完整性、最近测试结果。"""
    return pipeline.get_adapter_status()


@app.post("/api/adapters/{service}/mode")
async def service_mode(service: str, payload: ServiceModePayload):
    """按服务切换模拟/外部模式；Git 外部模式必须先配置完整。"""
    statuses = await pipeline.set_service_mode(service, payload.mode, payload.provider)
    info = statuses.get(service, {})
    if payload.mode == "external" and not info.get("configured"):
        message = "已切换为外部模式，但配置不完整，当前会回退模拟"
    else:
        message = "服务模式已更新"
    return {"ok": True, "message": message, "adapter_status": statuses}


@app.post("/api/adapters/git/test")
async def test_git():
    return await pipeline.test_git_adapter()


@app.post("/api/adapters/monitor/test")
async def test_monitor():
    return await pipeline.test_monitor_adapter()


@app.post("/api/adapters/notify/test")
async def test_notify():
    return await pipeline.test_notify_adapter()


@app.post("/api/mode")
async def switch_mode(payload: ModePayload):
    """兼容旧接口：一次性切换三个服务。"""
    statuses = await pipeline.set_all_service_modes(payload.mode)
    return {
        "ok": True,
        "message": f"三个服务已切换为 {'外部' if payload.mode == 'external' else '模拟'} 模式",
        "adapter_status": statuses,
    }


@app.post("/api/mr/submit")
async def submit_mr(payload: SubmitMRPayload | None = None):
    return await pipeline.submit_mr(
        source_branch=payload.source_branch if payload else None,
        target_branch=payload.target_branch if payload else None,
    )


@app.post("/api/mr/review")
async def review_mr(payload: ReviewPayload):
    return await pipeline.review_mr(payload.approved, payload.comment)


@app.post("/api/review/start")
async def start_review():
    return await pipeline.start_review()


@app.post("/api/review/decision")
async def review_decision(payload: DecisionPayload):
    return await pipeline.review_decision(payload.approved)


@app.post("/api/deploy")
async def deploy():
    return await pipeline.trigger_deploy()


@app.post("/api/rollback")
async def rollback():
    return await pipeline.rollback()


@app.post("/api/monitor/spike")
async def monitor_spike():
    return await pipeline.inject_spike()


# 前端静态资源与首页
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/")
async def index():
    # 页面不缓存，避免更新后仍看到旧版分支管理界面
    return FileResponse(
        STATIC_DIR / "index.html",
        headers={"Cache-Control": "no-store, max-age=0"},
    )


@app.get("/favicon.ico", include_in_schema=False)
async def favicon():
    return Response(status_code=204)
