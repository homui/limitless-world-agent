from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Dict, List

CONFIG_FILE = Path(__file__).resolve().parent.parent / "config" / "models.json"


class ModelConfigService:
    def __init__(self) -> None:
        self._config = self._load()
        self._runtime_active_provider: str | None = None
        self._runtime_active_model: str | None = None

    def _load(self) -> Dict[str, Any]:
        raw = CONFIG_FILE.read_text(encoding="utf-8-sig")
        return json.loads(raw)

    def reload(self) -> None:
        self._config = self._load()

    @property
    def config(self) -> Dict[str, Any]:
        return self._config

    def active_provider_name(self) -> str:
        return self._runtime_active_provider or self._config["active_provider"]

    def active_provider(self) -> Dict[str, Any]:
        return self._config["providers"][self.active_provider_name()]

    def active_model(self) -> str:
        if self._runtime_active_model:
            return self._runtime_active_model
        explicit = self._config.get("active_model")
        if explicit:
            return explicit
        return self.active_provider().get("model", "")

    def set_runtime_active(self, provider: str, model: str | None = None) -> None:
        if provider not in self._config.get("providers", {}):
            raise ValueError(f"Unsupported provider: {provider}")
        if not self.has_key(provider):
            raise ValueError(
                "Selected provider has no API key. Set api_key in config or configure required env var first."
            )
        self._runtime_active_provider = provider
        self._runtime_active_model = model or self._config["providers"][provider].get("model", "")

    def clear_runtime_active(self) -> None:
        self._runtime_active_provider = None
        self._runtime_active_model = None

    def timeout_seconds(self) -> int:
        return int(self._config.get("timeout_seconds", 30))

    def summary_timeout_seconds(self, provider_name: str | None = None) -> int:
        name = provider_name or self.active_provider_name()
        provider = self.provider(name)
        provider_value = provider.get("summary_timeout_seconds")
        default_value = self._config.get("default_summary_timeout_seconds", 180)
        try:
            value = int(provider_value or default_value)
        except (TypeError, ValueError):
            value = 180
        return max(self.timeout_seconds(), value)

    def temperature(self) -> float:
        return float(self._config.get("temperature", 0.7))

    def max_output_tokens(self, provider_name: str | None = None) -> int:
        name = provider_name or self.active_provider_name()
        provider = self.provider(name)
        provider_value = provider.get("max_output_tokens")
        default_value = self._config.get("default_max_output_tokens", 1200)
        try:
            value = int(provider_value or default_value)
        except (TypeError, ValueError):
            value = 1200
        return max(256, value)

    def max_context_tokens(self, provider_name: str | None = None) -> int:
        name = provider_name or self.active_provider_name()
        provider = self.provider(name)
        provider_value = provider.get("max_context_tokens")
        default_value = self._config.get("default_max_context_tokens", 8192)
        try:
            value = int(provider_value or default_value)
        except (TypeError, ValueError):
            value = 8192
        return max(2048, value)

    def summary_prompt_overhead_tokens(self, provider_name: str | None = None) -> int:
        name = provider_name or self.active_provider_name()
        provider = self.provider(name)
        provider_value = provider.get("summary_prompt_overhead_tokens")
        default_value = self._config.get("default_summary_prompt_overhead_tokens", 1800)
        try:
            value = int(provider_value or default_value)
        except (TypeError, ValueError):
            value = 1800
        return max(300, value)

    def max_input_chars_for_summary(self, provider_name: str | None = None) -> int:
        name = provider_name or self.active_provider_name()
        provider = self.provider(name)
        provider_value = provider.get("summary_max_input_chars")
        default_value = self._config.get("default_summary_max_input_chars", 16000)
        try:
            value = int(provider_value or default_value)
        except (TypeError, ValueError):
            value = 16000
        return max(4000, value)

    def summary_char_budget(self, provider_name: str | None = None, reserve_ratio: float = 0.25) -> int:
        output_tokens = self.max_output_tokens(provider_name)
        usable_tokens = max(200, int(output_tokens * (1 - reserve_ratio)))
        # Chinese narrative text is roughly 1.3-1.8 chars/token in practice.
        return max(240, int(usable_tokens * 1.4))

    def summary_safe_input_chars(self, provider_name: str | None = None) -> int:
        name = provider_name or self.active_provider_name()
        max_chars = self.max_input_chars_for_summary(name)
        context_tokens = self.max_context_tokens(name)
        output_tokens = self.max_output_tokens(name)
        overhead_tokens = self.summary_prompt_overhead_tokens(name)
        usable_input_tokens = max(500, context_tokens - output_tokens - overhead_tokens)
        # Use a conservative conversion because Chinese prose + JSON instructions
        # can consume tokens faster than plain char counts suggest.
        derived_chars = int(usable_input_tokens * 1.2)
        return max(3000, min(max_chars, derived_chars))

    def min_request_interval_seconds(self, provider_name: str | None = None) -> float:
        name = provider_name or self.active_provider_name()
        provider = self.provider(name)
        provider_value = provider.get("min_request_interval_seconds")
        try:
            value = float(provider_value or 0)
        except (TypeError, ValueError):
            value = 0.0
        return max(0.0, value)

    def rate_limit_backoff_seconds(self, provider_name: str | None = None) -> float:
        name = provider_name or self.active_provider_name()
        provider = self.provider(name)
        provider_value = provider.get("rate_limit_backoff_seconds")
        try:
            value = float(provider_value or 2.0)
        except (TypeError, ValueError):
            value = 2.0
        return max(0.5, value)

    def provider_names(self) -> list[str]:
        return list(self._config.get("providers", {}).keys())

    def provider(self, name: str) -> Dict[str, Any]:
        return self._config["providers"][name]

    def auth_mode(self, name: str) -> str:
        provider = self.provider(name)
        mode = str(provider.get("auth_mode", "api_key")).strip().lower()
        return mode or "api_key"

    def requires_api_key(self, name: str) -> bool:
        return self.auth_mode(name) != "none"

    def _env_candidates(self, provider: Dict[str, Any]) -> List[str]:
        candidates: List[str] = []
        primary = str(provider.get("api_key_env", "")).strip()
        if primary:
            candidates.append(primary)

        extra = provider.get("api_key_env_candidates", [])
        if isinstance(extra, list):
            for key in extra:
                k = str(key).strip()
                if k:
                    candidates.append(k)
        elif isinstance(extra, str):
            k = extra.strip()
            if k:
                candidates.append(k)

        # de-dup but keep order
        unique: List[str] = []
        for c in candidates:
            if c not in unique:
                unique.append(c)
        return unique

    def resolve_api_key(self, name: str) -> str:
        if not self.requires_api_key(name):
            return ""
        provider = self.provider(name)

        # 1) config file key
        config_key = str(provider.get("api_key", "")).strip()
        if config_key:
            return config_key

        # 2) env key(s)
        for env_name in self._env_candidates(provider):
            val = os.getenv(env_name, "").strip()
            if val:
                return val

        return ""

    def has_key(self, name: str) -> bool:
        if not self.requires_api_key(name):
            return True
        return bool(self.resolve_api_key(name))

    def require_active_key(self) -> None:
        provider_name = self.active_provider_name()
        if self.has_key(provider_name):
            return

        provider = self.provider(provider_name)
        envs = self._env_candidates(provider)
        env_hint = ", ".join(envs) if envs else "(none)"
        auth_mode = self.auth_mode(provider_name)
        if auth_mode == "none":
            return
        raise RuntimeError(
            "Missing LLM API key for active provider "
            f"'{provider_name}'. Set provider api_key in {CONFIG_FILE} "
            f"or set env var(s): {env_hint}."
        )

    def set_active(self, provider: str, model: str | None = None) -> None:
        if provider not in self._config.get("providers", {}):
            raise ValueError(f"Unsupported provider: {provider}")
        self._config["active_provider"] = provider
        self._config["active_model"] = model or self._config["providers"][provider].get("model", "")

        if not self.has_key(provider):
            raise ValueError(
                "Selected provider has no API key. Set api_key in config or configure required env var first."
            )

        CONFIG_FILE.write_text(json.dumps(self._config, ensure_ascii=False, indent=2), encoding="utf-8")


model_config_service = ModelConfigService()
