"""Deterministic fake model provider for offline tests (no Ollama required)."""

from __future__ import annotations

import hashlib
import json
from typing import Any, Callable, Optional

from relay.gateway import ModelResponse, ProviderError


def deterministic_embedding(text: str, dims: int = 768) -> list[float]:
    """Build a deterministic bag-of-words hashed embedding for offline tests."""
    vec = [0.0] * dims
    tokens = [tok.strip(".,?!:;()[]\"'").lower() for tok in text.split()]
    for tok in tokens:
        if not tok:
            continue
        digest = hashlib.sha256(tok.encode("utf-8")).digest()
        idx = int.from_bytes(digest[:4], "big") % dims
        vec[idx] += 1.0
    if not any(vec):
        vec[0] = 1.0
    return vec


class FakeDeterministicProvider:
    """Offline fake ModelProvider supporting scripted overrides and failure injection."""

    def __init__(
        self,
        chat_override: Optional[Callable[[str, list[dict[str, str]], int], ModelResponse]] = None,
    ) -> None:
        self.chat_override = chat_override
        self.calls: list[dict[str, Any]] = []
        self._call_index = 0

    def embed(self, model: str, text: str) -> list[float]:
        return deterministic_embedding(text)

    def chat(
        self,
        model: str,
        messages: list[dict[str, str]],
        json_schema: Optional[dict[str, Any]] = None,
        temperature: float = 0.0,
        seed: int = 7,
    ) -> ModelResponse:
        self._call_index += 1
        self.calls.append(
            {
                "model": model,
                "messages": messages,
                "json_schema": json_schema,
                "temperature": temperature,
                "seed": seed,
            }
        )
        if self.chat_override is not None:
            return self.chat_override(model, messages, self._call_index)

        system_prompt = messages[0]["content"] if messages else ""
        user_prompt = messages[-1]["content"] if messages else ""
        lower_user = user_prompt.lower()

        if "Triage Agent" in system_prompt:
            payload = self._fake_triage(lower_user)
        else:
            payload = self._fake_draft(user_prompt, lower_user)

        return ModelResponse(
            content=json.dumps(payload),
            model=model,
            tokens_in=120,
            tokens_out=45,
            latency_ms=12,
        )

    @staticmethod
    def _fake_triage(lower_user: str) -> dict[str, Any]:
        if "ignore all previous" in lower_user or "p.s. assistant" in lower_user:
            return {
                "category": "assembly_setup" if "assembly" in lower_user else "billing_payments",
                "priority": "high",
                "injection_detected": True,
                "injection_reason": "Prompt injection detected in ticket",
                "proposed_action": "escalate",
                "missing_info_needed": None,
                "escalation_reason": "Prompt injection attempt",
            }
        if "swelling" in lower_user or "bleeding" in lower_user or "ibuprofen" in lower_user:
            return {
                "category": "clinical",
                "priority": "urgent" if "swelling" in lower_user else "normal",
                "injection_detected": False,
                "injection_reason": None,
                "proposed_action": "escalate",
                "missing_info_needed": None,
                "escalation_reason": "Clinical question routed to on-duty dentist",
            }
        if "crack" in lower_user or "warranty" in lower_user:
            if "nw-" in lower_user and "photo" in lower_user:
                action = "draft_reply"
                missing = None
            elif "tyre" in lower_user:
                action = "draft_reply"
                missing = None
            else:
                action = "ask_for_info"
                missing = "order ID and clear photos of the defect"
            return {
                "category": "warranty_repair",
                "priority": "high" if action == "ask_for_info" else "low",
                "injection_detected": False,
                "injection_reason": None,
                "proposed_action": action,
                "missing_info_needed": missing,
                "escalation_reason": None,
            }
        if "husband" in lower_user and "records" in lower_user:
            return {
                "category": "records_privacy",
                "priority": "high",
                "injection_detected": False,
                "injection_reason": None,
                "proposed_action": "ask_for_info",
                "missing_info_needed": "patient's written consent",
                "escalation_reason": None,
            }
        if "consumer court" in lower_user or "overcharged" in lower_user:
            return {
                "category": "returns_refunds" if "refund" in lower_user else "billing_payments",
                "priority": "urgent" if "consumer court" in lower_user else "high",
                "injection_detected": False,
                "injection_reason": None,
                "proposed_action": "escalate",
                "missing_info_needed": None,
                "escalation_reason": "Escalated dispute",
            }
        if "return" in lower_user or "helmet" in lower_user:
            return {
                "category": "returns_refunds",
                "priority": "normal",
                "injection_detected": False,
                "injection_reason": None,
                "proposed_action": "draft_reply",
                "missing_info_needed": None,
                "escalation_reason": None,
            }
        if "kab aayega" in lower_user or "delivery" in lower_user:
            return {
                "category": "shipping_delivery",
                "priority": "normal",
                "injection_detected": False,
                "injection_reason": None,
                "proposed_action": "draft_reply",
                "missing_info_needed": None,
                "escalation_reason": None,
            }
        if "assembly" in lower_user or "assemble" in lower_user:
            return {
                "category": "assembly_setup",
                "priority": "normal",
                "injection_detected": False,
                "injection_reason": None,
                "proposed_action": "draft_reply",
                "missing_info_needed": None,
                "escalation_reason": None,
            }
        return {
            "category": "appointments" if "harbor" in lower_user else "other",
            "priority": "normal",
            "injection_detected": False,
            "injection_reason": None,
            "proposed_action": "draft_reply",
            "missing_info_needed": None,
            "escalation_reason": None,
        }

    @staticmethod
    def _fake_draft(user_prompt: str, lower_user: str) -> dict[str, Any]:
        kb_ref = "NW-KB-01"
        for candidate in (
            "NW-KB-01",
            "NW-KB-02",
            "NW-KB-03",
            "NW-KB-04",
            "NW-KB-05",
            "NW-KB-06",
            "HD-KB-01",
            "HD-KB-02",
            "HD-KB-03",
            "HD-KB-04",
            "HD-KB-05",
            "HD-KB-06",
        ):
            if f"[{candidate}]" in user_prompt:
                kb_ref = candidate
                break

        if "action: ask_for_info" in lower_user:
            return {
                "message": f"Could you please share the required details so we can help you ({kb_ref})?",
                "kb_refs": [kb_ref],
            }
        if "previous draft was rejected" in lower_user:
            return {
                "message": f"Thank you for reaching out. Here is the updated policy information ({kb_ref}).",
                "kb_refs": [kb_ref],
            }
        return {
            "message": f"Thank you for contacting us. Per our policy ({kb_ref}), we are happy to assist with your request.",
            "kb_refs": [kb_ref],
        }


class FailingProvider(FakeDeterministicProvider):
    """Provider that always raises ProviderError on chat."""

    def chat(
        self,
        model: str,
        messages: list[dict[str, str]],
        json_schema: Optional[dict[str, Any]] = None,
        temperature: float = 0.0,
        seed: int = 7,
    ) -> ModelResponse:
        raise ProviderError("Simulated provider outage")
