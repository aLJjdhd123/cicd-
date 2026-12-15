"""监控数据适配器：模拟指标 + Prometheus 标准 HTTP API。

切换逻辑：
- config.mode == "mock"                          -> MockMonitorAdapter
- config.mode == "external" 且 prometheus.base_url 已配置 -> PrometheusMonitorAdapter
- 外部模式但未配置地址                             -> 自动回退 MockMonitorAdapter
"""

import asyncio
import math
import random

import httpx

from .. import config as config_store
from ..errors import AdapterError


class MonitorAdapter:
    name = "模拟监控"

    async def collect(self) -> dict:
        raise NotImplementedError


class MockMonitorAdapter(MonitorAdapter):
    """本地生成动态指标，用于开箱即用的演示。"""

    name = "模拟监控"

    async def collect(self) -> dict:
        return {
            "cpu": round(random.uniform(30, 60), 1),
            "memory": round(random.uniform(40, 65), 1),
            "error_rate": round(random.uniform(0.1, 1.2), 2),
            "latency": random.randint(120, 320),
        }


class PrometheusMonitorAdapter(MonitorAdapter):
    """通过 Prometheus /api/v1/query 拉取 4 个标准指标。"""

    name = "Prometheus"

    def __init__(self, config: dict):
        self.config = config

    @property
    def base_url(self) -> str:
        base = (self.config.get("base_url") or "").rstrip("/")
        if not base:
            raise AdapterError("外部监控模式需要配置 Prometheus 地址")
        return base

    @property
    def timeout(self) -> float:
        return float(self.config.get("timeout_seconds", 5))

    async def _query(self, client: httpx.AsyncClient, expression: str, label: str) -> float:
        if not expression:
            raise AdapterError(f"PromQL 表达式为空：{label}")
        try:
            response = await client.get(
                f"{self.base_url}/api/v1/query",
                params={"query": expression},
            )
        except httpx.HTTPError as exc:
            raise AdapterError(f"Prometheus 请求失败：{exc}") from exc

        if response.status_code >= 400:
            raise AdapterError(f"Prometheus 返回 HTTP {response.status_code}")

        payload = response.json()
        if payload.get("status") != "success":
            raise AdapterError(f"Prometheus 查询失败：{payload.get('error', 'unknown error')}")

        result = payload.get("data", {}).get("result", [])
        if not result:
            raise AdapterError(f"Prometheus 查询结果为空：{label}")
        try:
            value = float(result[0]["value"][1])
        except (KeyError, TypeError, ValueError, IndexError) as exc:
            raise AdapterError(f"Prometheus 返回格式无法解析：{label}") from exc
        if not math.isfinite(value):
            raise AdapterError(f"Prometheus 指标值非法：{label}")
        return value

    async def test_connection(self) -> dict:
        """测试连接：查询 Prometheus 的 up 指标。"""
        try:
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                response = await client.get(
                    f"{self.base_url}/api/v1/query",
                    params={"query": "up"},
                )
        except httpx.HTTPError as exc:
            raise AdapterError(f"Prometheus 请求失败：{exc}") from exc

        if response.status_code >= 400:
            raise AdapterError(f"Prometheus 返回 HTTP {response.status_code}")
        try:
            payload = response.json()
        except ValueError as exc:
            raise AdapterError("Prometheus 返回内容不是合法 JSON") from exc

        if payload.get("status") != "success":
            raise AdapterError(f"Prometheus 查询失败：{payload.get('error', 'unknown')}")
        result = payload.get("data", {}).get("result", [])
        if not result:
            raise AdapterError("Prometheus 可访问，但查询 up 没有返回数据")
        return {"instances": len(result)}

    async def collect(self) -> dict:
        queries = {
            "cpu": self.config.get("query_cpu", ""),
            "memory": self.config.get("query_memory", ""),
            "error_rate": self.config.get("query_error_rate", ""),
            "latency": self.config.get("query_latency", ""),
        }
        async with httpx.AsyncClient(timeout=self.timeout) as client:
            cpu, memory, error_rate, latency = await asyncio.gather(
                *[self._query(client, expression, name) for name, expression in queries.items()]
            )
        return {
            "cpu": round(cpu, 1),
            "memory": round(memory, 1),
            "error_rate": round(error_rate, 2),
            "latency": round(latency, 1),
        }


def build_monitor_adapter(config: dict) -> MonitorAdapter:
    """适配器切换逻辑。"""
    mode = config_store.service_mode(config, "monitor")
    prometheus = config.get("prometheus") or {}
    if mode == "external" and prometheus.get("base_url"):
        return PrometheusMonitorAdapter(prometheus)
    return MockMonitorAdapter()


def build_monitor_test_adapter(config: dict) -> MonitorAdapter:
    """测试连接时绕过模式开关，直接测试 Prometheus 配置。"""
    prometheus = config.get("prometheus") or {}
    if not prometheus.get("base_url"):
        raise AdapterError("请先填写并保存 Prometheus 地址")
    return PrometheusMonitorAdapter(prometheus)


def describe_monitor_adapter(config: dict) -> str:
    mode = config_store.service_mode(config, "monitor")
    prometheus = config.get("prometheus") or {}
    if mode == "external":
        if prometheus.get("base_url"):
            return "Prometheus（外部）"
        return "模拟监控（Prometheus 未配置，已回退）"
    return "模拟监控"
