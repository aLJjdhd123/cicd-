"""通知适配器：模拟通知 + 企业微信 / 通用 Webhook。

切换逻辑：
- config.mode == "mock"                         -> MockNotifyAdapter
- config.mode == "external" 且 webhook_url 已配置 -> WebhookNotifyAdapter
- 外部模式但未配置 webhook                        -> 自动回退 MockNotifyAdapter
"""

import httpx

from .. import config as config_store
from ..errors import AdapterError


class NotifyAdapter:
    name = "模拟通知"

    async def send(self, title: str, message: str) -> dict:
        raise NotImplementedError


class MockNotifyAdapter(NotifyAdapter):
    """只记录日志，不产生真实网络请求。"""

    name = "模拟通知"

    async def send(self, title: str, message: str) -> dict:
        return {"ok": True, "channel": "mock", "detail": "模拟通知已记录"}


class WebhookNotifyAdapter(NotifyAdapter):
    """企业微信机器人或通用 JSON Webhook。"""

    name = "外部通知"

    def __init__(self, config: dict):
        self.config = config

    @property
    def webhook_url(self) -> str:
        url = self.config.get("webhook_url") or ""
        if not url:
            raise AdapterError("外部通知需要配置 webhook_url")
        return url

    async def send(self, title: str, message: str) -> dict:
        provider = (self.config.get("provider") or "wecom").lower()
        content = f"{title}\n{message}"

        # 企业微信机器人使用标准 text 消息体
        if provider == "wecom":
            payload = {"msgtype": "text", "text": {"content": content}}
        # 其他公开 Webhook（飞书、Slack 网关、邮件网关等）使用通用 JSON
        else:
            payload = {"title": title, "message": message, "content": content}

        try:
            async with httpx.AsyncClient(timeout=float(self.config.get("timeout_seconds", 5))) as client:
                response = await client.post(self.webhook_url, json=payload)
        except httpx.HTTPError as exc:
            raise AdapterError(f"通知发送失败：{exc}") from exc

        if response.status_code >= 400:
            raise AdapterError(f"通知接口返回 HTTP {response.status_code}")

        if provider == "wecom":
            try:
                data = response.json()
            except ValueError:
                data = {}
            if data.get("errcode") not in (0, None):
                raise AdapterError(f"企业微信返回错误：{data.get('errmsg', data.get('errcode'))}")

        return {"ok": True, "channel": provider, "detail": "通知发送成功"}


def build_notify_adapter(config: dict) -> NotifyAdapter:
    """适配器切换逻辑。"""
    mode = config_store.service_mode(config, "notify")
    notify = config.get("notify") or {}
    if mode == "external" and notify.get("webhook_url"):
        return WebhookNotifyAdapter(notify)
    return MockNotifyAdapter()


def build_notify_test_adapter(config: dict) -> NotifyAdapter:
    """测试连接时绕过模式开关，直接测试 Webhook 配置。"""
    notify = config.get("notify") or {}
    if not notify.get("webhook_url"):
        raise AdapterError("请先填写并保存通知 Webhook")
    return WebhookNotifyAdapter(notify)


def describe_notify_adapter(config: dict) -> str:
    mode = config_store.service_mode(config, "notify")
    notify = config.get("notify") or {}
    if mode == "external":
        if notify.get("webhook_url"):
            return f"外部通知（{notify.get('provider', 'wecom')}）"
        return "模拟通知（Webhook 未配置，已回退）"
    return "模拟通知"
