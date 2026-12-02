"""模型管理服务层：自定义 API/模型的增删改查与测试。

分层边界：只经 ``engine_adapter`` 触碰 scripts/，不直接 import llm_client。
（铁律：只有 gui/engine_adapter.py 可以 import scripts/）
"""
from __future__ import annotations

import os
import re
from typing import Any

from . import engine_adapter
from .services import ServiceError


def _model_has_key(secrets: dict[str, Any], model_id: str, model: dict[str, Any]) -> bool:
    """模型是否有可用密钥：secret store 有值，或 api_key_env 指向的环境变量真实存在。

    注意：只看 ``api_key_env`` 名称不看环境变量是否设置会误报（P1-B2）。
    """
    if secrets.get(model_id):
        return True
    env_name = model.get("api_key_env")
    return bool(isinstance(env_name, str) and env_name and os.environ.get(env_name))


def _validate_model_id(model_id: str) -> str:
    """校验模型 ID：非空、无路径分隔符。

    2026-11-02：允许点号。真实模型 ID 普遍带版本点（``deepseek-4.1-flash``、
    ``claude-opus-5-5``、``gpt-4.1``），原来的 ``[A-Za-z0-9_-]+`` 把它们
    一律判 400——配好的模型能正常调用，但 /api/models/{id}/test 这类
    按 ID 寻址的端点直接不可用，报错还说是"ID 非法"，指向错误的排查方向。

    安全边界不变：路径分隔符、``..``、空白、控制字符仍全部拒绝。
    点号本身不构成路径风险（``..`` 已在上一道检查里拦掉）。
    """
    if not isinstance(model_id, str) or not model_id.strip():
        raise ServiceError("模型 ID 不能为空", 400)
    mid = model_id.strip()
    if any(ch in mid for ch in ("/", "\\", "\x00", "\n", "\r", " ")):
        raise ServiceError(f"非法模型 ID: {model_id!r}", 400)
    if ".." in mid:
        raise ServiceError(f"非法模型 ID: {model_id!r}", 400)
    if not re.fullmatch(r"[A-Za-z0-9_\-.]+", mid):
        raise ServiceError(
            f"模型 ID 只允许字母/数字/下划线/连字符/点号: {model_id!r}", 400)
    return mid


def _validate_protocol(protocol: str) -> str:
    """校验协议类型。"""
    allowed = {"openai", "anthropic", "ollama"}
    if protocol not in allowed:
        raise ServiceError(f"协议必须为 {allowed} 之一，收到: {protocol!r}", 400)
    return protocol


def _validate_base_url(url: str) -> str:
    """校验 base_url。"""
    if not isinstance(url, str) or not url.strip():
        raise ServiceError("base_url 不能为空", 400)
    url = url.strip()
    if not url.startswith(("http://", "https://")):
        raise ServiceError("base_url 必须以 http:// 或 https:// 开头", 400)
    return url.rstrip("/")


def _validate_timeout(value):
    """校验超时秒数：1–3600 的整数（bool/非整数/越界一律 400）。"""
    if isinstance(value, bool):
        raise ServiceError("timeout 必须为 1–3600 的整数（秒）", 400)
    if isinstance(value, float):
        if not value.is_integer():
            raise ServiceError("timeout 必须为 1–3600 的整数（秒）", 400)
        value = int(value)
    if not isinstance(value, int) or not 1 <= value <= 3600:
        raise ServiceError("timeout 必须为 1–3600 的整数（秒）", 400)
    return value


def _validate_optional_api_key(value: Any) -> str:
    """校验可选 api_key：None 视为空串；非字符串抛 400（必须在写 models.json 之前拦截）。"""
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ServiceError("api_key 必须为字符串", 400)
    return value.strip()


def _validate_optional_str(value: Any, field: str) -> str:
    """校验可选文本字段：None 视为空串；非字符串抛 400。"""
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ServiceError(f"{field} 必须为字符串", 400)
    return value.strip()


def _validate_context_window(value: Any) -> int | None:
    """校验可选 context_window：None/空串清空；否则必须为正整数（拒绝 bool/负数/非整数）。"""
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        raise ServiceError("context_window 必须为正整数", 400)
    if isinstance(value, float):
        if not value.is_integer():
            raise ServiceError("context_window 必须为正整数", 400)
        value = int(value)
    if not isinstance(value, int) or not (1 <= value <= 10_000_000):
        raise ServiceError("context_window 必须为 1–10000000 的正整数", 400)
    return value


def _validate_extra_headers(value: Any) -> dict[str, str]:
    """校验自定义 HTTP 头：必须为 str->str 映射且禁止控制字符（防头注入）。"""
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ServiceError("extra_headers 必须为 JSON 对象", 400)
    cleaned: dict[str, str] = {}
    for raw_k, raw_v in value.items():
        if not isinstance(raw_k, str) or not raw_k.strip():
            raise ServiceError("extra_headers 的键必须为非空字符串", 400)
        if not isinstance(raw_v, str):
            raise ServiceError(f"extra_headers[{raw_k!r}] 的值必须为字符串", 400)
        if any(bad in raw_k for bad in ("\r", "\n", "\x00")) or any(
            bad in raw_v for bad in ("\r", "\n", "\x00")
        ):
            raise ServiceError(f"extra_headers[{raw_k!r}] 含非法控制字符", 400)
        cleaned[raw_k.strip()] = raw_v
    return cleaned


def list_models() -> dict[str, Any]:
    """列出已配置模型（脱敏展示）。"""
    cfg = engine_adapter.models_load()
    secrets = engine_adapter.secrets_load()

    models = []
    for mid, m in cfg.get("models", {}).items():
        has_key = _model_has_key(secrets, mid, m)
        models.append({
            "id": mid,
            "label": m.get("label", mid),
            "protocol": m.get("protocol", "openai"),
            "base_url": m.get("base_url", ""),
            "model_name": m.get("model_name", ""),
            "roles": m.get("roles", []),
            "has_key": has_key,
            "api_key_env": m.get("api_key_env", ""),
            "context_window": m.get("context_window"),
            "note": m.get("note", ""),
        })

    return {
        "models": models,
        "roles": cfg.get("roles", {}),
        "routes": cfg.get("routes", {}),
        "total": len(models),
    }


def get_model(model_id: str) -> dict[str, Any]:
    """获取单个模型详情（脱敏）。"""
    mid = _validate_model_id(model_id)
    cfg = engine_adapter.models_load()
    secrets = engine_adapter.secrets_load()

    m = cfg.get("models", {}).get(mid)
    if not m:
        raise ServiceError(f"模型不存在: {model_id}", 404)

    has_key = _model_has_key(secrets, mid, m)
    return {
        "id": mid,
        "label": m.get("label", mid),
        "protocol": m.get("protocol", "openai"),
        "base_url": m.get("base_url", ""),
        "model_name": m.get("model_name", ""),
        "roles": m.get("roles", []),
        "has_key": has_key,
        "api_key_env": m.get("api_key_env", ""),
        "context_window": m.get("context_window"),
        "json_mode": m.get("json_mode", False),
        "timeout": m.get("timeout", 180),
        "note": m.get("note", ""),
        "extra_headers": m.get("extra_headers", {}),
    }


def add_model(body: dict[str, Any]) -> dict[str, Any]:
    """添加新模型。"""
    if not body or not isinstance(body, dict):
        raise ServiceError("请求体必须为 JSON 对象", 400)

    mid = _validate_model_id(body.get("id", ""))
    protocol = _validate_protocol(body.get("protocol", "openai"))
    base_url = _validate_base_url(body.get("base_url", ""))
    model_name = body.get("model_name", "")
    if not isinstance(model_name, str) or not model_name.strip():
        raise ServiceError("model_name 不能为空", 400)
    model_name = model_name.strip()
    api_key = _validate_optional_api_key(body.get("api_key"))

    raw_label = body.get("label", mid)
    if raw_label is not None and not isinstance(raw_label, str):
        raise ServiceError("label 必须为字符串", 400)
    raw_roles = body.get("roles", [])
    if raw_roles is not None and (
        not isinstance(raw_roles, list) or not all(isinstance(r, str) for r in raw_roles)
    ):
        raise ServiceError("roles 必须为字符串数组", 400)
    extra_headers = _validate_extra_headers(body.get("extra_headers"))

    cfg = engine_adapter.models_load()

    if mid in cfg.get("models", {}):
        raise ServiceError(f"模型已存在: {mid}", 409)

    model_entry: dict[str, Any] = {
        "label": (raw_label or mid).strip(),
        "protocol": protocol,
        "base_url": base_url,
        "model_name": model_name,
        "roles": list(raw_roles or []),
        "json_mode": bool(body.get("json_mode", False)),
        "timeout": _validate_timeout(body.get("timeout", 180)),
    }

    # 可选字段
    for opt in ("api_key_env", "note", "anthropic_version"):
        if opt in body and body[opt] is not None:
            val = _validate_optional_str(body[opt], opt)
            if val:
                model_entry[opt] = val
    if "context_window" in body and body["context_window"] is not None:
        cw = _validate_context_window(body["context_window"])
        if cw is not None:
            model_entry["context_window"] = cw
    if extra_headers:
        model_entry["extra_headers"] = extra_headers

    cfg.setdefault("models", {})[mid] = model_entry
    engine_adapter.models_save(cfg)

    # 如果提供了 API key，同时保存到 secrets
    if api_key:
        secrets = engine_adapter.secrets_load()
        secrets[mid] = api_key
        engine_adapter.secrets_save(secrets)

    return get_model(mid)


def update_model(model_id: str, body: dict[str, Any]) -> dict[str, Any]:
    """更新模型配置。"""
    mid = _validate_model_id(model_id)
    if not body or not isinstance(body, dict):
        raise ServiceError("请求体必须为 JSON 对象", 400)

    api_key = _validate_optional_api_key(body.get("api_key"))

    cfg = engine_adapter.models_load()

    if mid not in cfg.get("models", {}):
        raise ServiceError(f"模型不存在: {model_id}", 404)

    m = cfg["models"][mid]

    # 可更新字段
    if "label" in body:
        if not isinstance(body["label"], str):
            raise ServiceError("label 必须为字符串", 400)
        m["label"] = body["label"].strip()
    if "protocol" in body:
        m["protocol"] = _validate_protocol(body["protocol"])
    if "base_url" in body:
        m["base_url"] = _validate_base_url(body["base_url"])
    if "model_name" in body:
        if not isinstance(body["model_name"], str) or not body["model_name"].strip():
            raise ServiceError("model_name 不能为空", 400)
        m["model_name"] = body["model_name"].strip()
    if "roles" in body:
        if body["roles"] is not None and (
            not isinstance(body["roles"], list) or not all(isinstance(r, str) for r in body["roles"])
        ):
            raise ServiceError("roles 必须为字符串数组", 400)
        m["roles"] = list(body["roles"] or [])
    if "json_mode" in body:
        m["json_mode"] = bool(body["json_mode"])
    if "timeout" in body:
        m["timeout"] = _validate_timeout(body["timeout"])
    for opt in ("api_key_env", "note", "anthropic_version"):
        if opt in body:
            val = _validate_optional_str(body[opt], opt)
            if val:
                m[opt] = val
            else:
                m.pop(opt, None)
    if "context_window" in body:
        cw = _validate_context_window(body["context_window"])
        if cw is not None:
            m["context_window"] = cw
        else:
            m.pop("context_window", None)
    if "extra_headers" in body:
        extra_headers = _validate_extra_headers(body["extra_headers"])
        if extra_headers:
            m["extra_headers"] = extra_headers
        else:
            m.pop("extra_headers", None)

    engine_adapter.models_save(cfg)

    # 更新 API key
    if api_key:
        secrets = engine_adapter.secrets_load()
        secrets[mid] = api_key
        engine_adapter.secrets_save(secrets)

    return get_model(mid)


def delete_model(model_id: str) -> dict[str, Any]:
    """删除模型。"""
    mid = _validate_model_id(model_id)
    cfg = engine_adapter.models_load()

    if mid not in cfg.get("models", {}):
        raise ServiceError(f"模型不存在: {model_id}", 404)

    del cfg["models"][mid]
    # 清除角色绑定
    for role, bound_id in list(cfg.get("roles", {}).items()):
        if bound_id == mid:
            del cfg["roles"][role]
    engine_adapter.models_save(cfg)

    # 清除密钥
    secrets = engine_adapter.secrets_load()
    if mid in secrets:
        del secrets[mid]
        engine_adapter.secrets_save(secrets)

    return {"deleted": mid}


def set_api_key(model_id: str, api_key: str) -> dict[str, Any]:
    """设置/更新 API Key。"""
    mid = _validate_model_id(model_id)
    if not isinstance(api_key, str) or not api_key.strip():
        raise ServiceError("api_key 必须为非空字符串", 400)

    cfg = engine_adapter.models_load()
    if mid not in cfg.get("models", {}):
        raise ServiceError(f"模型不存在: {model_id}", 404)

    secrets = engine_adapter.secrets_load()
    secrets[mid] = api_key.strip()
    engine_adapter.secrets_save(secrets)

    return {"id": mid, "has_key": True}


def test_model(model_id: str) -> dict[str, Any]:
    """测试模型连通性。"""
    mid = _validate_model_id(model_id)

    try:
        result = engine_adapter.model_test(mid)
        if isinstance(result, dict) and result.get("ok") is False:
            return {
                "id": mid,
                "success": False,
                "error": str(result.get("error") or "模型连通性测试失败"),
                "result": result,
            }
        return {"id": mid, "success": True, "result": result}
    except Exception as e:
        return {"id": mid, "success": False, "error": str(e)}


def get_presets() -> dict[str, Any]:
    """获取内置服务商预设。"""
    return engine_adapter.model_presets()
