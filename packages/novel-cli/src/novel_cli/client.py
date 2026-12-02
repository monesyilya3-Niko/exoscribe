"""对常驻服务的 HTTP 客户端（纯标准库）。"""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from .discovery import ServiceInfo

DEFAULT_TIMEOUT = 60.0


class ServiceUnavailable(Exception):
    """服务不可达：没启动、端口不通、被杀。退出码 3。"""


class ServiceError(Exception):
    """服务返回了业务错误（信封 code != 0 或 HTTP >= 400）。退出码 1。"""

    def __init__(self, message: str, *, code: int = 1, http_status: int = 0) -> None:
        super().__init__(message)
        self.message = message
        self.code = code
        self.http_status = http_status


class Client:
    def __init__(self, info: ServiceInfo, *, token: str | None = None,
                 timeout: float = DEFAULT_TIMEOUT) -> None:
        self.info = info
        # 凭据优先级：显式 --token > EXOSCRIBE_TOKEN / NOVEL_LAB_TOKEN 环境变量 > service.json 里的
        # Agent 令牌（2026-12-01）。最后一项是关键：安装版桌面端启动时会为 Agent
        # 生成持久令牌写进 service.json，CLI 发现服务后自动带上即可，普通用户
        # 不需要知道令牌这回事，「Agent 接入」面板给的命令才真的能跑通。
        env_token = os.environ.get("EXOSCRIBE_TOKEN") or os.environ.get("NOVEL_LAB_TOKEN")
        if token is not None:
            self.token = token or None     # 显式传空 = 不带令牌
        elif env_token:
            self.token = env_token
        else:
            self.token = info.token or None
        self.timeout = timeout

    # -- 内部 ---------------------------------------------------------------

    def _build_url(self, path: str, params: dict[str, Any] | None = None) -> str:
        if not path.startswith("/"):
            path = "/" + path
        url = self.info.base_url + path
        if params:
            clean = {k: v for k, v in params.items() if v is not None}
            if clean:
                url += "?" + urllib.parse.urlencode(clean)
        return url

    def _open(self, req: urllib.request.Request):
        try:
            return urllib.request.urlopen(req, timeout=self.timeout)
        except urllib.error.HTTPError as exc:  # 4xx/5xx：服务在线，只是拒绝
            body = exc.read().decode("utf-8", "replace")
            try:
                payload = json.loads(body)
            except ValueError:
                raise ServiceError(
                    f"HTTP {exc.code}: {body[:200]}", http_status=exc.code) from exc
            message = str(payload.get("message") or f"HTTP {exc.code}")
            code = int(payload.get("code") or exc.code)
            raise ServiceError(message, code=code, http_status=exc.code) from exc
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as exc:
            reason = getattr(exc, "reason", exc)
            raise ServiceUnavailable(
                f"无法连接服务 {self.info.base_url}（{reason}）") from exc

    # -- 公开 ---------------------------------------------------------------

    def request(self, method: str, path: str, *, params: dict[str, Any] | None = None,
                body: dict[str, Any] | None = None,
                timeout: float | None = None) -> Any:
        """发请求并返回信封里的 data；业务失败抛 ServiceError。"""
        url = self._build_url(path, params)
        data = None
        headers = {"Accept": "application/json"}
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        if self.token:
            headers["X-Auth-Token"] = self.token
        req = urllib.request.Request(url, data=data, headers=headers, method=method.upper())
        if timeout is not None:
            old, self.timeout = self.timeout, timeout
            try:
                resp = self._open(req)
            finally:
                self.timeout = old
        else:
            resp = self._open(req)

        with resp:
            raw = resp.read().decode("utf-8", "replace")
        if not raw.strip():
            return None
        try:
            payload = json.loads(raw)
        except ValueError as exc:
            raise ServiceError(f"服务返回了非 JSON 内容：{raw[:200]}") from exc
        if not isinstance(payload, dict):
            return payload
        code = payload.get("code")
        if isinstance(code, int) and code != 0:
            raise ServiceError(str(payload.get("message") or f"业务错误 code={code}"),
                               code=code)
        return payload.get("data")

    def get(self, path: str, **kw) -> Any:
        return self.request("GET", path, **kw)

    def post(self, path: str, body: dict[str, Any] | None = None, **kw) -> Any:
        return self.request("POST", path, body=body or {}, **kw)

    def health(self, timeout: float = 5.0) -> dict[str, Any]:
        """探活：拿系统状态当健康信号（该端点无需登录）。"""
        data = self.get("/api/system/status", timeout=timeout)
        return data if isinstance(data, dict) else {"raw": data}
