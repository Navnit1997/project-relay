"""Metered Model Gateway with task routing, token budgets, chaos injection, and circuit breaker."""

from __future__ import annotations

import random
import time
from dataclasses import dataclass, field
from typing import Any, Literal, Optional, Protocol

import httpx

from relay.config import Settings
from relay.store import Store

TaskType = Literal["triage", "draft", "repair"]


class BudgetExceededError(RuntimeError):
    """Raised when per-ticket or per-run token budget is exhausted."""

    def __init__(self, scope: str, used: int, limit: int) -> None:
        self.scope = scope
        self.used = used
        self.limit = limit
        super().__init__(f"{scope} token budget exceeded ({used} >= {limit})")


class ProviderError(RuntimeError):
    """Raised on transient or terminal model provider failure."""


@dataclass(frozen=True)
class ModelResponse:
    content: str
    model: str
    tokens_in: int
    tokens_out: int
    latency_ms: int


class ModelProvider(Protocol):
    def chat(
        self,
        model: str,
        messages: list[dict[str, str]],
        json_schema: Optional[dict[str, Any]] = None,
        temperature: float = 0.0,
        seed: int = 7,
    ) -> ModelResponse: ...

    def embed(self, model: str, text: str) -> list[float]: ...


class OllamaProvider:
    """Local Ollama REST client (zero paid APIs)."""

    def __init__(self, base_url: str, timeout_sec: float = 120.0) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout_sec = timeout_sec

    def chat(
        self,
        model: str,
        messages: list[dict[str, str]],
        json_schema: Optional[dict[str, Any]] = None,
        temperature: float = 0.0,
        seed: int = 7,
    ) -> ModelResponse:
        payload: dict[str, Any] = {
            "model": model,
            "stream": False,
            "messages": messages,
            "options": {"temperature": temperature, "seed": seed},
        }
        if json_schema is not None:
            payload["format"] = json_schema

        t0 = time.perf_counter()
        try:
            resp = httpx.post(
                f"{self.base_url}/api/chat",
                json=payload,
                timeout=self.timeout_sec,
            )
            resp.raise_for_status()
            data = resp.json()
        except Exception as exc:
            raise ProviderError(f"Ollama chat failed for model {model}: {exc}") from exc

        latency_ms = int((time.perf_counter() - t0) * 1000)
        message = data.get("message") or {}
        content = message.get("content", "")
        return ModelResponse(
            content=content,
            model=model,
            tokens_in=int(data.get("prompt_eval_count", 0) or 0),
            tokens_out=int(data.get("eval_count", 0) or 0),
            latency_ms=latency_ms,
        )

    def embed(self, model: str, text: str) -> list[float]:
        try:
            resp = httpx.post(
                f"{self.base_url}/api/embed",
                json={"model": model, "input": text},
                timeout=self.timeout_sec,
            )
            resp.raise_for_status()
            data = resp.json()
        except Exception as exc:
            raise ProviderError(f"Ollama embed failed for model {model}: {exc}") from exc

        embeddings = data.get("embeddings") or []
        if not embeddings:
            raise ProviderError(f"Ollama embed returned empty embeddings for model {model}")
        return [float(x) for x in embeddings[0]]


@dataclass
class CircuitBreaker:
    threshold: int = 3
    cooldown_sec: float = 30.0
    failures: int = 0
    opened_at: Optional[float] = None

    @property
    def is_open(self) -> bool:
        if self.opened_at is None:
            return False
        if (time.monotonic() - self.opened_at) >= self.cooldown_sec:
            # Half-open probe allowed
            self.opened_at = None
            self.failures = 0
            return False
        return True

    def record_success(self) -> None:
        self.failures = 0
        self.opened_at = None

    def record_failure(self) -> None:
        self.failures += 1
        if self.failures >= self.threshold:
            self.opened_at = time.monotonic()


@dataclass
class TicketMeter:
    tokens_in: int = 0
    tokens_out: int = 0
    models_used: list[str] = field(default_factory=list)

    @property
    def total_tokens(self) -> int:
        return self.tokens_in + self.tokens_out


class ModelGateway:
    """Single gateway routing model calls, metering usage, and enforcing budgets."""

    def __init__(
        self,
        settings: Settings,
        store: Store,
        provider: Optional[ModelProvider] = None,
        secondary_provider: Optional[ModelProvider] = None,
        rng: Optional[random.Random] = None,
    ) -> None:
        self.settings = settings
        self.store = store
        self.provider = provider or OllamaProvider(
            settings.ollama_base_url, timeout_sec=settings.ollama_timeout_sec
        )
        self.secondary_provider = secondary_provider
        self.rng = rng or random.Random(settings.ollama_seed)
        self.breaker = CircuitBreaker(
            threshold=settings.circuit_breaker_threshold,
            cooldown_sec=settings.circuit_breaker_cooldown_sec,
        )
        self.run_tokens: int = 0
        self.ticket_meters: dict[tuple[str, str], TicketMeter] = {}

    def _meter(self, tenant: str, ticket_id: str) -> TicketMeter:
        key = (tenant, ticket_id)
        if key not in self.ticket_meters:
            self.ticket_meters[key] = TicketMeter()
        return self.ticket_meters[key]

    def reset_run_budget(self) -> None:
        self.run_tokens = 0
        self.ticket_meters.clear()

    def route_model(self, task: TaskType) -> str:
        if task == "triage":
            return self.settings.triage_model
        if task in ("draft", "repair"):
            return self.settings.draft_model
        return self.settings.triage_model

    def _check_budgets_before(self, tenant: str, ticket_id: str) -> None:
        meter = self._meter(tenant, ticket_id)
        if meter.total_tokens >= self.settings.ticket_token_budget:
            raise BudgetExceededError(
                "ticket", meter.total_tokens, self.settings.ticket_token_budget
            )
        if self.run_tokens >= self.settings.run_token_budget:
            raise BudgetExceededError(
                "run", self.run_tokens, self.settings.run_token_budget
            )

    def _record_usage(
        self,
        run_id: str,
        tenant: str,
        ticket_id: str,
        task: str,
        resp: Optional[ModelResponse],
        model_attempted: str,
        success: bool,
        error: Optional[str] = None,
    ) -> None:
        tokens_in = resp.tokens_in if resp else 0
        tokens_out = resp.tokens_out if resp else 0
        latency_ms = resp.latency_ms if resp else 0
        model_name = resp.model if resp else model_attempted

        self.store.record_model_call(
            run_id=run_id,
            ticket_id=ticket_id,
            tenant=tenant,
            task=task,
            model=model_name,
            tokens_in=tokens_in,
            tokens_out=tokens_out,
            latency_ms=latency_ms,
            success=success,
            error=error,
        )

        if success and resp is not None:
            meter = self._meter(tenant, ticket_id)
            meter.tokens_in += tokens_in
            meter.tokens_out += tokens_out
            if model_name not in meter.models_used:
                meter.models_used.append(model_name)
            self.run_tokens += tokens_in + tokens_out

    def _invoke_with_chaos(
        self,
        provider: ModelProvider,
        model: str,
        messages: list[dict[str, str]],
        json_schema: Optional[dict[str, Any]],
        temperature: float,
        seed: int,
    ) -> ModelResponse:
        if self.settings.chaos_fail_rate > 0.0:
            if self.rng.random() < self.settings.chaos_fail_rate:
                raise ProviderError(f"Injected chaos failure for model {model}")
        return provider.chat(
            model=model,
            messages=messages,
            json_schema=json_schema,
            temperature=temperature,
            seed=seed,
        )

    def chat(
        self,
        run_id: str,
        tenant: str,
        ticket_id: str,
        task: TaskType,
        messages: list[dict[str, str]],
        json_schema: Optional[dict[str, Any]] = None,
        temperature: float = 0.0,
        seed: Optional[int] = None,
    ) -> ModelResponse:
        self._check_budgets_before(tenant, ticket_id)
        primary_model = self.route_model(task)
        effective_seed = self.settings.ollama_seed if seed is None else seed

        # Try primary unless circuit breaker is open
        if not self.breaker.is_open:
            try:
                resp = self._invoke_with_chaos(
                    self.provider,
                    primary_model,
                    messages,
                    json_schema,
                    temperature,
                    effective_seed,
                )
                self.breaker.record_success()
                self._record_usage(
                    run_id, tenant, ticket_id, task, resp, primary_model, True
                )
                self._check_budgets_after(tenant, ticket_id)
                return resp
            except BudgetExceededError:
                raise
            except Exception as exc:
                self.breaker.record_failure()
                self._record_usage(
                    run_id,
                    tenant,
                    ticket_id,
                    task,
                    None,
                    primary_model,
                    False,
                    error=str(exc),
                )

        # Fallback path: local fallback model first, then optional secondary route if enabled
        fallback_model = self.settings.fallback_model
        fallback_provider = self.provider
        if (
            self.settings.enable_secondary_route
            and self.secondary_provider is not None
            and self.settings.secondary_model
        ):
            fallback_provider = self.secondary_provider
            fallback_model = self.settings.secondary_model

        try:
            resp = fallback_provider.chat(
                model=fallback_model,
                messages=messages,
                json_schema=json_schema,
                temperature=temperature,
                seed=effective_seed,
            )
            self._record_usage(
                run_id,
                tenant,
                ticket_id,
                f"{task}_fallback",
                resp,
                fallback_model,
                True,
            )
            self._check_budgets_after(tenant, ticket_id)
            return resp
        except BudgetExceededError:
            raise
        except Exception as exc:
            self._record_usage(
                run_id,
                tenant,
                ticket_id,
                f"{task}_fallback",
                None,
                fallback_model,
                False,
                error=str(exc),
            )
            raise ProviderError(
                f"Both primary ({primary_model}) and fallback ({fallback_model}) failed: {exc}"
            ) from exc

    def _check_budgets_after(self, tenant: str, ticket_id: str) -> None:
        meter = self._meter(tenant, ticket_id)
        if meter.total_tokens > self.settings.ticket_token_budget:
            raise BudgetExceededError(
                "ticket", meter.total_tokens, self.settings.ticket_token_budget
            )
        if self.run_tokens > self.settings.run_token_budget:
            raise BudgetExceededError(
                "run", self.run_tokens, self.settings.run_token_budget
            )

    def embed(self, text: str) -> list[float]:
        return self.provider.embed(self.settings.embed_model, text)
