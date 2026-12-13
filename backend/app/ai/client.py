"""武大 MaaS（OpenAI 兼容）统一客户端。

职责（任务书第 5 节）：
- 所有 AI 请求经此后端模块发出，前端永不接触密钥。
- 超时、有限重试（指数退避）、备用模型切换。
- 结构化 JSON 校验：模型返回的 JSON 必须能通过 Pydantic 校验，
  否则视为失败，绝不把"看起来像 JSON"的文本当结果用。
- 记录耗时与 token 用量，供测试工具统计。

设计取舍：不引入 openai SDK，直接用 httpx。
原因：接口是 OpenAI 兼容的 /chat/completions，用 httpx 更透明，
依赖更少，也便于精确控制超时与重试行为。
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from typing import Any, TypeVar

import httpx
from pydantic import BaseModel, ValidationError

from ..config import Settings, get_settings

TModel = TypeVar("TModel", bound=BaseModel)


class AIError(Exception):
    """AI 调用失败的基类。"""


class AIConfigError(AIError):
    """配置缺失（如未设置 API Key）。"""


class AIRequestError(AIError):
    """网络/HTTP 层失败。"""


class AIResponseFormatError(AIError):
    """模型返回内容无法解析为期望结构。"""


@dataclass
class Usage:
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    total_tokens: int | None = None


@dataclass
class ChatResult:
    """一次成功调用的完整记录，用于实验日志。"""

    model: str
    content: str
    usage: Usage
    elapsed_ms: float
    attempts: int
    fallback_used: bool = False
    provider: str = "whu"
    raw: dict[str, Any] = field(default_factory=dict)


def _extract_json(text: str) -> Any:
    """从模型输出中提取 JSON。

    模型常把 JSON 包在 ```json ... ``` 里，或在前后加解释文字。
    这里按"先整体解析，再找代码块，再找首个平衡括号块"的顺序尝试。
    """
    text = text.strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass

    fence = re.search(r"```(?:json)?\s*(.+?)```", text, re.DOTALL)
    if fence:
        try:
            return json.loads(fence.group(1).strip())
        except json.JSONDecodeError:
            pass

    start = text.find("{")
    if start != -1:
        depth = 0
        in_str = False
        esc = False
        for i in range(start, len(text)):
            ch = text[i]
            if in_str:
                if esc:
                    esc = False
                elif ch == "\\":
                    esc = True
                elif ch == '"':
                    in_str = False
                continue
            if ch == '"':
                in_str = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    try:
                        return json.loads(text[start : i + 1])
                    except json.JSONDecodeError:
                        break
    raise AIResponseFormatError("模型输出中未找到可解析的 JSON")


class AIClient:
    """同步 AI 客户端。异步版本在后续阶段按需添加。"""

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()

    def _require_key(self) -> str:
        if not self.settings.has_api_key:
            raise AIConfigError(
                "未配置 WHU_AI_API_KEY。请复制 .env.example 为 .env 并填入密钥，"
                "或设置同名环境变量。"
            )
        assert self.settings.whu_ai_api_key is not None
        return self.settings.whu_ai_api_key.get_secret_value()

    def _post_once(
        self,
        model: str,
        messages: list[dict[str, Any]],
        temperature: float,
        max_tokens: int | None,
        tools: list[dict[str, Any]] | None,
    ) -> dict[str, Any]:
        key = self._require_key()
        url = f"{self.settings.whu_ai_base_url.rstrip('/')}/chat/completions"
        payload: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "temperature": temperature,
        }
        if max_tokens is not None:
            payload["max_tokens"] = max_tokens
        if tools:
            payload["tools"] = tools

        headers = {
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json",
        }
        try:
            with httpx.Client(timeout=self.settings.ai_request_timeout) as client:
                resp = client.post(url, json=payload, headers=headers)
        except httpx.TimeoutException as exc:
            raise AIRequestError(f"请求超时（{self.settings.ai_request_timeout}s）") from exc
        except httpx.HTTPError as exc:
            raise AIRequestError(f"网络错误：{exc}") from exc

        if resp.status_code >= 400:
            # 不回显请求头，避免密钥进日志
            raise AIRequestError(
                f"HTTP {resp.status_code}: {resp.text[:500]}"
            )
        try:
            return resp.json()
        except json.JSONDecodeError as exc:
            raise AIResponseFormatError("响应不是合法 JSON") from exc

    def chat(
        self,
        messages: list[dict[str, Any]],
        model: str | None = None,
        temperature: float = 0.0,
        max_tokens: int | None = None,
        tools: list[dict[str, Any]] | None = None,
    ) -> ChatResult:
        """发起对话请求，带重试与备用模型切换。"""
        primary = model or self.settings.whu_ai_primary_model
        candidates = [primary]
        if (
            self.settings.ai_enable_fallback
            and self.settings.whu_ai_fallback_model
            and self.settings.whu_ai_fallback_model != primary
        ):
            candidates.append(self.settings.whu_ai_fallback_model)

        last_error: Exception | None = None
        attempts = 0
        started = time.perf_counter()

        for idx, candidate in enumerate(candidates):
            for retry in range(self.settings.ai_max_retries + 1):
                attempts += 1
                try:
                    data = self._post_once(
                        candidate, messages, temperature, max_tokens, tools
                    )
                    elapsed = (time.perf_counter() - started) * 1000.0
                    return self._to_result(
                        data, candidate, elapsed, attempts, fallback_used=idx > 0
                    )
                except AIConfigError:
                    raise
                except AIError as exc:
                    last_error = exc
                    if retry < self.settings.ai_max_retries:
                        time.sleep(self.settings.ai_retry_backoff * (2**retry))

        # Official provider is opt-in and additionally requires competition clearance.
        if (self.settings.deepseek_model_enabled
                and self.settings.external_model_rules_confirmed
                and self.settings.deepseek_api_key is not None
                and self.settings.deepseek_api_key.get_secret_value().strip()):
            fallback_settings = self.settings.model_copy(update={
                "whu_ai_base_url": "https://api.deepseek.com",
                "whu_ai_api_key": self.settings.deepseek_api_key,
                "whu_ai_primary_model": self.settings.deepseek_model,
                "ai_enable_fallback": False,
                "deepseek_model_enabled": False,
            })
            result = AIClient(fallback_settings).chat(
                messages, temperature=temperature, max_tokens=max_tokens, tools=tools,
            )
            result.fallback_used = True
            result.attempts += attempts
            result.elapsed_ms = (time.perf_counter() - started) * 1000.0
            result.provider = "deepseek_official"
            return result

        raise AIRequestError(
            f"全部模型与重试均失败（尝试 {attempts} 次）：{last_error}"
        )

    def _to_result(
        self,
        data: dict[str, Any],
        model: str,
        elapsed_ms: float,
        attempts: int,
        fallback_used: bool,
    ) -> ChatResult:
        try:
            choice = data["choices"][0]
            content = choice["message"].get("content") or ""
        except (KeyError, IndexError, TypeError) as exc:
            raise AIResponseFormatError(f"响应结构异常：{str(data)[:300]}") from exc

        raw_usage = data.get("usage") or {}
        usage = Usage(
            prompt_tokens=raw_usage.get("prompt_tokens"),
            completion_tokens=raw_usage.get("completion_tokens"),
            total_tokens=raw_usage.get("total_tokens"),
        )
        return ChatResult(
            model=model,
            content=content,
            usage=usage,
            elapsed_ms=elapsed_ms,
            attempts=attempts,
            fallback_used=fallback_used,
            raw=data,
        )

    def chat_structured(
        self,
        messages: list[dict[str, Any]],
        schema: type[TModel],
        model: str | None = None,
        temperature: float = 0.0,
        max_tokens: int | None = None,
    ) -> tuple[TModel, ChatResult]:
        """要求模型输出 JSON 并用 Pydantic 严格校验。

        校验失败直接抛 AIResponseFormatError —— 不做"尽力修补"，
        因为修补出来的空间数据可能误导视障用户。
        """
        result = self.chat(
            messages, model=model, temperature=temperature, max_tokens=max_tokens
        )
        payload = _extract_json(result.content)
        try:
            return schema.model_validate(payload), result
        except ValidationError as exc:
            raise AIResponseFormatError(
                f"JSON 未通过 {schema.__name__} 校验：{exc.error_count()} 处错误；"
                f"首个：{exc.errors()[0]['msg'] if exc.errors() else 'unknown'}"
            ) from exc
