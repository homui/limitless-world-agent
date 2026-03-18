from __future__ import annotations

import asyncio
import json
import threading
import time
from datetime import datetime
from typing import Any, AsyncIterator, Dict

import httpx

from app.log_paths import LLM_LOG_FILE
from app.runtime_logs import log_runtime
from app.services.model_config import model_config_service


class LLMClient:
    """Unified async generation interface over mainstream model providers."""

    def __init__(self) -> None:
        self.config = model_config_service
        self._provider_lock = threading.Lock()
        self._provider_last_request_at: Dict[str, float] = {}

    def _api_key(self, provider_name: str) -> str:
        return self.config.resolve_api_key(provider_name)

    def _headers(self, provider_name: str, provider: Dict[str, Any]) -> Dict[str, str]:
        api_key = self._api_key(provider_name)
        protocol = provider.get("protocol", "openai_compatible")
        auth_mode = str(provider.get("auth_mode", "api_key")).strip().lower()
        if auth_mode == "none":
            return {"Content-Type": "application/json"}
        if protocol == "anthropic":
            return {
                "x-api-key": api_key,
                "anthropic-version": "2023-06-01",
                "Content-Type": "application/json",
            }
        if protocol == "gemini":
            return {"Content-Type": "application/json"}
        return {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        }

    def _log(self, kind: str, payload: Dict[str, Any]) -> None:
        record = {
            "ts": datetime.now().isoformat(timespec="seconds"),
            "kind": kind,
            **payload,
        }
        with LLM_LOG_FILE.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")

    def is_ready(self) -> bool:
        self.config.reload()
        provider_name = self.config.active_provider_name()
        return self.config.has_key(provider_name)

    def _output_budget(self, provider_name: str, override: int | None = None) -> int:
        if override is not None:
            return max(128, int(override))
        return self.config.max_output_tokens(provider_name)

    def _respect_provider_interval(self, provider_name: str) -> None:
        interval = self.config.min_request_interval_seconds(provider_name)
        if interval <= 0:
            return
        with self._provider_lock:
            now = time.monotonic()
            last = self._provider_last_request_at.get(provider_name, 0.0)
            wait_for = interval - (now - last)
            if wait_for > 0:
                time.sleep(wait_for)
                now = time.monotonic()
            self._provider_last_request_at[provider_name] = now

    async def _post_json(
        self,
        url: str,
        *,
        headers: Dict[str, str],
        payload: Dict[str, Any],
        provider_name: str,
        model: str,
        timeout_seconds: int | None = None,
        retries: int = 2,
    ) -> Dict[str, Any]:
        last_exc: Exception | None = None
        request_timeout = timeout_seconds or self.config.timeout_seconds()
        payload_keys = list(payload.keys())
        async with httpx.AsyncClient(timeout=request_timeout) as client:
            for attempt in range(retries + 1):
                try:
                    started_at = time.monotonic()
                    log_runtime(
                        "llm_request_start",
                        provider=provider_name,
                        model=model,
                        url=url,
                        timeout_seconds=request_timeout,
                        attempt=attempt + 1,
                        payload_keys=payload_keys,
                    )
                    self._respect_provider_interval(provider_name)
                    res = await client.post(url, headers=headers, json=payload)
                    res.raise_for_status()
                    log_runtime(
                        "llm_request_done",
                        provider=provider_name,
                        model=model,
                        url=url,
                        status_code=res.status_code,
                        elapsed_ms=int((time.monotonic() - started_at) * 1000),
                        attempt=attempt + 1,
                    )
                    return res.json()
                except asyncio.CancelledError:
                    self._log(
                        "request_cancelled",
                        {
                            "provider": provider_name,
                            "model": model,
                            "url": url,
                            "timeout_seconds": request_timeout,
                            "attempt": attempt + 1,
                        },
                    )
                    raise
                except httpx.HTTPStatusError as exc:
                    last_exc = exc
                    body = exc.response.text[:600]
                    log_runtime(
                        "llm_request_http_error",
                        provider=provider_name,
                        model=model,
                        url=url,
                        status_code=exc.response.status_code,
                        elapsed_ms=int((time.monotonic() - started_at) * 1000),
                        attempt=attempt + 1,
                    )
                    self._log(
                        "http_status_error",
                        {
                            "provider": provider_name,
                            "model": model,
                            "status_code": exc.response.status_code,
                            "url": url,
                            "timeout_seconds": request_timeout,
                            "response": body,
                            "attempt": attempt + 1,
                        },
                    )
                    if exc.response.status_code in {429, 500, 502, 503, 504} and attempt < retries:
                        wait_seconds = self.config.rate_limit_backoff_seconds(provider_name) * (attempt + 1)
                        await asyncio.sleep(wait_seconds)
                        continue
                    raise
                except Exception as exc:
                    last_exc = exc
                    log_runtime(
                        "llm_request_error",
                        provider=provider_name,
                        model=model,
                        url=url,
                        error_type=type(exc).__name__,
                        elapsed_ms=int((time.monotonic() - started_at) * 1000),
                        attempt=attempt + 1,
                    )
                    self._log(
                        "request_error",
                        {
                            "provider": provider_name,
                            "model": model,
                            "url": url,
                            "timeout_seconds": request_timeout,
                            "error_type": type(exc).__name__,
                            "error": str(exc)[:600],
                            "attempt": attempt + 1,
                        },
                    )
                    if attempt < retries:
                        await asyncio.sleep(1.0 * (attempt + 1))
                        continue
                    raise
        if last_exc:
            raise last_exc
        raise RuntimeError("request failed without explicit exception")

    async def _openai_compatible(
        self,
        provider_name: str,
        provider: Dict[str, Any],
        model: str,
        prompt: str,
        max_output_tokens: int | None = None,
        timeout_seconds: int | None = None,
        temperature: float | None = None,
        top_p: float | None = None,
    ) -> str:
        output_budget = self._output_budget(provider_name, max_output_tokens)
        payload: Dict[str, Any] = {
            "model": model,
            "messages": [{"role": "user", "content": prompt}],
            "temperature": self.config.temperature() if temperature is None else float(temperature),
            "max_tokens": output_budget,
        }
        if top_p is not None:
            payload["top_p"] = float(top_p)
        if provider.get("use_max_completion_tokens"):
            payload["max_completion_tokens"] = output_budget
        url = provider["base_url"].rstrip("/") + "/chat/completions"
        data = await self._post_json(
            url,
            headers=self._headers(provider_name, provider),
            payload=payload,
            provider_name=provider_name,
            model=model,
            timeout_seconds=timeout_seconds,
        )
        return data["choices"][0]["message"]["content"]

    async def _anthropic(
        self,
        provider_name: str,
        provider: Dict[str, Any],
        model: str,
        prompt: str,
        max_output_tokens: int | None = None,
        timeout_seconds: int | None = None,
        temperature: float | None = None,
        top_p: float | None = None,
    ) -> str:
        payload = {
            "model": model,
            "max_tokens": self._output_budget(provider_name, max_output_tokens),
            "messages": [{"role": "user", "content": prompt}],
        }
        if temperature is not None:
            payload["temperature"] = float(temperature)
        if top_p is not None:
            payload["top_p"] = float(top_p)
        url = provider["base_url"].rstrip("/") + "/messages"
        data = await self._post_json(
            url,
            headers=self._headers(provider_name, provider),
            payload=payload,
            provider_name=provider_name,
            model=model,
            timeout_seconds=timeout_seconds,
        )
        content = data.get("content", [])
        if content and isinstance(content, list):
            return content[0].get("text", "")
        return ""

    async def _gemini(
        self,
        provider_name: str,
        provider: Dict[str, Any],
        model: str,
        prompt: str,
        max_output_tokens: int | None = None,
        timeout_seconds: int | None = None,
        temperature: float | None = None,
        top_p: float | None = None,
    ) -> str:
        key = self._api_key(provider_name)
        endpoint = f"{provider['base_url'].rstrip('/')}/models/{model}:generateContent?key={key}"
        payload = {
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {
                "maxOutputTokens": self._output_budget(provider_name, max_output_tokens),
                "temperature": 0.2 if temperature is None else float(temperature),
                "responseMimeType": "application/json",
            },
        }
        if top_p is not None:
            payload["generationConfig"]["topP"] = float(top_p)
        data = await self._post_json(
            endpoint,
            headers=self._headers(provider_name, provider),
            payload=payload,
            provider_name=provider_name,
            model=model,
            timeout_seconds=timeout_seconds,
        )
        candidates = data.get("candidates", [])
        if not candidates:
            return ""
        parts = candidates[0].get("content", {}).get("parts", [])
        texts = [part.get("text", "") for part in parts if isinstance(part, dict) and part.get("text")]
        return "".join(texts)

    async def generate(
        self,
        prompt: str,
        fallback: str = "",
        max_output_tokens: int | None = None,
        timeout_seconds: int | None = None,
        temperature: float | None = None,
        top_p: float | None = None,
    ) -> str:
        self.config.reload()
        provider_name = self.config.active_provider_name()
        provider = self.config.active_provider()
        model = self.config.active_model()
        protocol = provider.get("protocol", "openai_compatible")
        started_at = time.monotonic()
        output_budget = self._output_budget(provider_name, max_output_tokens)

        if not self.config.has_key(provider_name):
            log_runtime("llm_missing_key", provider=provider_name, model=model)
            self._log("missing_key", {"provider": provider_name, "model": model})
            return fallback

        log_runtime(
            "llm_generate_start",
            provider=provider_name,
            model=model,
            protocol=protocol,
            prompt_chars=len(prompt or ""),
            output_budget=output_budget,
            timeout_seconds=timeout_seconds or self.config.timeout_seconds(),
        )
        try:
            if protocol == "openai_compatible":
                result = await self._openai_compatible(
                    provider_name,
                    provider,
                    model,
                    prompt,
                    max_output_tokens=max_output_tokens,
                    timeout_seconds=timeout_seconds,
                    temperature=temperature,
                    top_p=top_p,
                )
            elif protocol == "anthropic":
                result = await self._anthropic(
                    provider_name,
                    provider,
                    model,
                    prompt,
                    max_output_tokens=max_output_tokens,
                    timeout_seconds=timeout_seconds,
                    temperature=temperature,
                    top_p=top_p,
                )
            elif protocol == "gemini":
                result = await self._gemini(
                    provider_name,
                    provider,
                    model,
                    prompt,
                    max_output_tokens=max_output_tokens,
                    timeout_seconds=timeout_seconds,
                    temperature=temperature,
                    top_p=top_p,
                )
            else:
                self._log("unsupported_protocol", {"provider": provider_name, "model": model, "protocol": protocol})
                log_runtime("llm_unsupported_protocol", provider=provider_name, model=model, protocol=protocol)
                return fallback
            log_runtime(
                "llm_generate_done",
                provider=provider_name,
                model=model,
                protocol=protocol,
                elapsed_ms=int((time.monotonic() - started_at) * 1000),
                result_chars=len(result or ""),
            )
            return result
        except asyncio.CancelledError:
            log_runtime(
                "llm_generate_cancelled",
                provider=provider_name,
                model=model,
                protocol=protocol,
                elapsed_ms=int((time.monotonic() - started_at) * 1000),
            )
            self._log(
                "generate_cancelled",
                {
                    "provider": provider_name,
                    "model": model,
                    "protocol": protocol,
                },
            )
            raise
        except Exception as exc:
            log_runtime(
                "llm_generate_fallback",
                provider=provider_name,
                model=model,
                protocol=protocol,
                elapsed_ms=int((time.monotonic() - started_at) * 1000),
                error_type=type(exc).__name__,
                fallback_chars=len(fallback or ""),
            )
            self._log(
                "generate_failed",
                {
                    "provider": provider_name,
                    "model": model,
                    "protocol": protocol,
                    "timeout_seconds": timeout_seconds or self.config.timeout_seconds(),
                    "error_type": type(exc).__name__,
                    "error": str(exc)[:600],
                    "prompt_head": prompt[:400],
                },
            )
            return fallback

    async def stream_text(
        self,
        prompt: str,
        fallback: str = "",
        max_output_tokens: int | None = None,
        timeout_seconds: int | None = None,
    ) -> AsyncIterator[str]:
        text = await self.generate(
            prompt,
            fallback=fallback,
            max_output_tokens=max_output_tokens,
            timeout_seconds=timeout_seconds,
        )
        if not text:
            return
        for line in text.splitlines() or [text]:
            if line.strip():
                yield line.strip()

    async def stream_json_event(self, event: Dict[str, Any]) -> AsyncIterator[str]:
        yield json.dumps(event, ensure_ascii=False) + "\n"


llm_client = LLMClient()
