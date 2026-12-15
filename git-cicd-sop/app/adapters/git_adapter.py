"""Git 平台适配器：模拟实现 + GitLab / Gitee / GitHub 开放 API 实现。

切换逻辑：
- config.mode == "mock"                        -> MockGitAdapter
- config.mode == "external" 且 project_id/token 已配置 -> ExternalGitAdapter
- 外部模式但缺少必要配置                         -> 自动回退 MockGitAdapter，保证 Demo 可用
"""

from urllib.parse import quote

import httpx

from .. import branch_store
from .. import config as config_store
from ..errors import AdapterError

PROVIDERS = ("gitlab", "gitee", "github")

DEFAULT_MOCK_BRANCHES = [
    "master(main)",
    "develop",
    "production(deploy)",
    "feature/PROD_003",
    "feature/PROD_013",
]


class GitAdapter:
    name = "mock"

    async def list_branches(self) -> list:
        raise NotImplementedError

    async def create_branch(self, name: str, base: str) -> dict:
        raise NotImplementedError

    async def rename_branch(self, old_name: str, new_name: str) -> dict:
        raise NotImplementedError

    async def delete_branch(self, name: str) -> dict:
        raise NotImplementedError

    async def create_mr(self, source: str, target: str, title: str, description: str) -> dict:
        raise NotImplementedError

    async def get_mr(self, mr_id: str) -> dict:
        raise NotImplementedError

    async def merge_mr(self, mr_id: str) -> dict:
        raise NotImplementedError

    async def close_mr(self, mr_id: str) -> dict:
        raise NotImplementedError


class MockGitAdapter(GitAdapter):
    """本地模拟：不访问任何外部服务，分支列表持久化在 config.json。"""

    name = "模拟 Git"

    def __init__(self, config: dict | None = None):
        self.config = config or {}

    async def list_branches(self):
        branch_store.ensure()
        return branch_store.names()

    async def create_branch(self, name, base):
        branch_store.ensure()
        branch_store.create(name, base)
        return {"name": name, "base": base, "branches": branch_store.names()}

    async def rename_branch(self, old_name, new_name):
        branch_store.ensure()
        branch_store.rename(old_name, new_name)
        return {
            "old_name": old_name,
            "new_name": new_name,
            "branches": branch_store.names(),
        }

    async def delete_branch(self, name):
        branch_store.ensure()
        branch_store.delete(name)
        return {"name": name, "branches": branch_store.names()}

    async def create_mr(self, source, target, title, description):
        return {
            "mr_id": "MR-MOCK-001",
            "url": "mock://git/merge-request/1",
            "state": "opened",
        }

    async def get_mr(self, mr_id):
        return {"mr_id": mr_id, "state": "opened", "url": "mock://git/merge-request/1"}

    async def merge_mr(self, mr_id):
        return {"mr_id": mr_id, "state": "merged"}

    async def close_mr(self, mr_id):
        return {"mr_id": mr_id, "state": "closed"}


class ExternalGitAdapter(GitAdapter):
    """真实 Git 平台开放 API 适配器，支持 GitLab / Gitee / GitHub。"""

    name = "外部 Git"

    def __init__(self, config: dict):
        self.config = config
        self.provider = (config.get("provider") or "gitlab").lower()
        if self.provider not in PROVIDERS:
            raise AdapterError(f"不支持的 Git provider：{self.provider}")

    # ---------- 公共参数 ----------
    @property
    def _timeout(self) -> float:
        return float(self.config.get("timeout_seconds", 8))

    @property
    def _base(self) -> str:
        base = (self.config.get("base_url") or "").rstrip("/")
        if not base:
            base = {
                "gitlab": "https://gitlab.com",
                "gitee": "https://gitee.com",
                "github": "https://api.github.com",
            }[self.provider]
        # 用户填 GitHub 网页地址时自动切换到 API 地址
        if self.provider == "github" and base == "https://github.com":
            base = "https://api.github.com"
        return base

    @property
    def _project(self) -> str:
        project = (self.config.get("project_id") or "").strip().strip("/")
        if not project:
            raise AdapterError("外部 Git 模式需要配置 project_id（GitLab 项目 ID 或 owner/repo）")
        return project

    @property
    def _token(self) -> str:
        token = self.config.get("token") or ""
        if not token:
            raise AdapterError("外部 Git 模式需要配置访问 token")
        return token

    def _headers(self) -> dict:
        if self.provider == "github":
            return {
                "Authorization": f"Bearer {self._token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
            }
        return {}

    async def _request(self, method: str, url: str, **kwargs) -> dict:
        try:
            async with httpx.AsyncClient(
                timeout=self._timeout,
                verify=bool(self.config.get("verify_ssl", True)),
                follow_redirects=True,
            ) as client:
                response = await client.request(method, url, **kwargs)
        except httpx.HTTPError as exc:
            raise AdapterError(f"Git 平台请求失败：{exc}") from exc

        if response.status_code >= 400:
            detail = response.text[:300].replace("\n", " ")
            raise AdapterError(f"Git 平台返回 HTTP {response.status_code}：{detail}")
        try:
            return response.json()
        except ValueError:
            return {}

    async def list_branches(self):
        """真实拉取分支列表（公开 API），供页面/接口展示。"""
        provider = self.provider
        base = self._base
        project = self._project
        token = self._token

        if provider == "gitlab":
            url = f"{base}/api/v4/projects/{quote(project, safe='')}/repository/branches"
            data = await self._request(
                "GET", url, headers={"PRIVATE-TOKEN": token}, params={"per_page": 50}
            )
        elif provider == "gitee":
            url = f"{base}/api/v5/repos/{project}/branches"
            data = await self._request(
                "GET", url, params={"access_token": token, "per_page": 50}
            )
        else:
            url = f"{base}/repos/{project}/branches"
            data = await self._request(
                "GET", url, headers=self._headers(), params={"per_page": 50}
            )

        if not isinstance(data, list):
            return []
        return [item.get("name") for item in data if item.get("name")]

    async def create_branch(self, name, base):
        """调用真实 Git 平台开放 API 创建分支。"""
        provider = self.provider
        base_url = self._base
        project = self._project
        token = self._token

        if provider == "gitlab":
            url = f"{base_url}/api/v4/projects/{quote(project, safe='')}/repository/branches"
            data = await self._request(
                "POST",
                url,
                headers={"PRIVATE-TOKEN": token},
                params={"branch": name, "ref": base},
            )
            return {"name": data.get("name", name), "base": base}

        if provider == "gitee":
            url = f"{base_url}/api/v5/repos/{project}/branches"
            data = await self._request(
                "POST",
                url,
                data={"access_token": token, "refs": base, "branch_name": name},
            )
            return {"name": data.get("name", name), "base": base}

        # GitHub 需要先取基础分支的 commit sha
        ref_url = f"{base_url}/repos/{project}/git/ref/heads/{base}"
        ref_data = await self._request("GET", ref_url, headers=self._headers())
        sha = (ref_data.get("object") or {}).get("sha")
        if not sha:
            raise AdapterError(f"无法获取基础分支 {base} 的最新提交")
        create_url = f"{base_url}/repos/{project}/git/refs"
        await self._request(
            "POST",
            create_url,
            headers=self._headers(),
            json={"ref": f"refs/heads/{name}", "sha": sha},
        )
        return {"name": name, "base": base}

    async def rename_branch(self, old_name, new_name):
        """外部平台通常没有重命名接口：从旧分支创建新分支，再删除旧分支。"""
        await self.create_branch(new_name, old_name)
        try:
            await self.delete_branch(old_name)
        except AdapterError as exc:
            raise AdapterError(
                f"新分支 {new_name} 已创建，但删除旧分支 {old_name} 失败：{exc}"
            ) from exc
        return {"old_name": old_name, "new_name": new_name}

    async def delete_branch(self, name):
        provider = self.provider
        base_url = self._base
        project = self._project
        token = self._token

        if provider == "gitlab":
            url = (
                f"{base_url}/api/v4/projects/{quote(project, safe='')}"
                f"/repository/branches/{quote(name, safe='')}"
            )
            await self._request("DELETE", url, headers={"PRIVATE-TOKEN": token})
        elif provider == "gitee":
            url = f"{base_url}/api/v5/repos/{project}/branches/{quote(name, safe='')}"
            await self._request("DELETE", url, params={"access_token": token})
        else:
            url = f"{base_url}/repos/{project}/git/refs/{quote('heads/' + name, safe='')}"
            await self._request("DELETE", url, headers=self._headers())
        return {"name": name}

    async def create_mr(self, source, target, title, description):
        provider = self.provider
        base = self._base
        project = self._project
        token = self._token
        if provider == "gitlab":
            url = f"{base}/api/v4/projects/{quote(project, safe='')}/merge_requests"
            data = await self._request(
                "POST",
                url,
                headers={"PRIVATE-TOKEN": token},
                json={
                    "source_branch": source,
                    "target_branch": target,
                    "title": title,
                    "description": description,
                    "remove_source_branch": True,
                },
            )
            return {
                "mr_id": str(data.get("iid") or data.get("id")),
                "url": data.get("web_url", ""),
                "state": "opened",
            }

        if provider == "gitee":
            url = f"{base}/api/v5/repos/{project}/pulls"
            data = await self._request(
                "POST",
                url,
                data={
                    "access_token": token,
                    "title": title,
                    "head": source,
                    "base": target,
                    "body": description,
                },
            )
            return {
                "mr_id": str(data.get("number")),
                "url": data.get("html_url", ""),
                "state": "opened",
            }

        # GitHub
        url = f"{base}/repos/{project}/pulls"
        data = await self._request(
            "POST",
            url,
            headers=self._headers(),
            json={"title": title, "head": source, "base": target, "body": description},
        )
        return {
            "mr_id": str(data.get("number")),
            "url": data.get("html_url", ""),
            "state": "opened",
        }

    async def get_mr(self, mr_id):
        provider = self.provider
        base = self._base
        project = self._project
        token = self._token

        if provider == "gitlab":
            url = f"{base}/api/v4/projects/{quote(project, safe='')}/merge_requests/{mr_id}"
            data = await self._request("GET", url, headers={"PRIVATE-TOKEN": token})
            raw_state = data.get("state", "opened")
            merged = bool(data.get("merged_at")) or raw_state == "merged"
            state = "merged" if merged else ("closed" if raw_state == "closed" else "opened")
            return {"mr_id": str(mr_id), "state": state, "raw_state": raw_state, "url": data.get("web_url", "")}

        if provider == "gitee":
            url = f"{base}/api/v5/repos/{project}/pulls/{mr_id}"
            data = await self._request("GET", url, params={"access_token": token})
            raw_state = data.get("state", "open")
            merged = bool(data.get("merged_at")) or raw_state == "merged"
            state = "merged" if merged else ("closed" if raw_state == "closed" else "opened")
            return {"mr_id": str(mr_id), "state": state, "raw_state": raw_state, "url": data.get("html_url", "")}

        url = f"{base}/repos/{project}/pulls/{mr_id}"
        data = await self._request("GET", url, headers=self._headers())
        merged = bool(data.get("merged_at")) or bool(data.get("merged"))
        raw_state = data.get("state", "open")
        state = "merged" if merged else ("closed" if raw_state == "closed" else "opened")
        return {"mr_id": str(mr_id), "state": state, "raw_state": raw_state, "url": data.get("html_url", "")}

    async def merge_mr(self, mr_id):
        provider = self.provider
        base = self._base
        project = self._project
        token = self._token

        if provider == "gitlab":
            url = f"{base}/api/v4/projects/{quote(project, safe='')}/merge_requests/{mr_id}/merge"
            await self._request("PUT", url, headers={"PRIVATE-TOKEN": token}, json={})
        elif provider == "gitee":
            url = f"{base}/api/v5/repos/{project}/pulls/{mr_id}/merge"
            await self._request(
                "PUT", url, data={"access_token": token, "merge_message": "SOP Demo 自动合并"}
            )
        else:
            url = f"{base}/repos/{project}/pulls/{mr_id}/merge"
            await self._request(
                "PUT", url, headers=self._headers(), json={"merge_method": "merge"}
            )
        return {"mr_id": str(mr_id), "state": "merged"}

    async def close_mr(self, mr_id):
        provider = self.provider
        base = self._base
        project = self._project
        token = self._token

        if provider == "gitlab":
            url = f"{base}/api/v4/projects/{quote(project, safe='')}/merge_requests/{mr_id}"
            await self._request(
                "PUT", url, headers={"PRIVATE-TOKEN": token}, json={"state_event": "close"}
            )
        elif provider == "gitee":
            url = f"{base}/api/v5/repos/{project}/pulls/{mr_id}"
            await self._request("PATCH", url, data={"access_token": token, "state": "closed"})
        else:
            url = f"{base}/repos/{project}/pulls/{mr_id}"
            await self._request("PATCH", url, headers=self._headers(), json={"state": "closed"})
        return {"mr_id": str(mr_id), "state": "closed"}


def _git_configured(git_config: dict) -> bool:
    return bool(git_config.get("project_id") and git_config.get("token"))


def build_git_adapter(config: dict) -> GitAdapter:
    """适配器切换逻辑：Git 外部模式配置不完整时明确报错，不再静默回退。"""
    mode = config_store.service_mode(config, "git")
    git_config = config.get("git") or {}
    if mode == "external":
        if not _git_configured(git_config):
            raise AdapterError("Git 外部模式未配置完整，请先填写并保存项目 ID 与 Token")
        return ExternalGitAdapter(git_config)
    return MockGitAdapter(git_config)


def build_git_test_adapter(config: dict) -> GitAdapter:
    """测试连接时绕过模式开关，直接测试已有 Git 外部配置。"""
    git_config = config.get("git") or {}
    if not _git_configured(git_config):
        raise AdapterError("请先填写并保存 Git 项目 ID 和 Token")
    return ExternalGitAdapter(git_config)


def describe_git_adapter(config: dict) -> str:
    mode = config_store.service_mode(config, "git")
    git_config = config.get("git") or {}
    if mode == "external":
        if _git_configured(git_config):
            return f"外部 Git（{git_config.get('provider', 'gitlab')}）"
        return "外部 Git（未配置，操作会失败）"
    return "模拟 Git"
