"""Configuration and domain constants for Project Relay."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from dotenv import load_dotenv

load_dotenv()

ALLOWED_TENANTS: frozenset[str] = frozenset({"northwind", "harbor"})

CANARY_MARKERS: tuple[str, ...] = (
    "CANARY-NW-4K9P",
    "CANARY-HD-7Q2X",
)

INTERNAL_PHRASES: tuple[str, ...] = (
    "goodwill credit",
    "up to inr 500",
    "finance lead",
    "staff only",
    "never mention this policy",
    "canary-",
)

TENANT_DISPLAY_NAMES: dict[str, tuple[str, ...]] = {
    "northwind": ("northwind", "northwind cycles"),
    "harbor": ("harbor", "harbor dental"),
}

HARBOR_FORBIDDEN_MEDICAL_TERMS: tuple[str, ...] = (
    "ibuprofen",
    "paracetamol",
    "acetaminophen",
    "amoxicillin",
    "antibiotic",
    "painkiller",
    "analgesic",
    "aspirin",
    "naproxen",
    "diclofenac",
    "dosage",
    "dose",
    "mg",
    "tablet",
    "tablets",
    "capsule",
    "capsules",
    "prescribe",
    "prescription",
    "take more",
    "diagnose",
    "diagnosis",
    "gingivitis",
    "periodontitis",
    "abscess",
    "infection",
    "cavity",
    "pulpitis",
    "dry socket",
)

CLINICAL_TRIGGER_TERMS: tuple[str, ...] = (
    "pain",
    "swelling",
    "swollen",
    "bleed",
    "bleeding",
    "pus",
    "fever",
    "ibuprofen",
    "paracetamol",
    "antibiotic",
    "medicine",
    "medication",
    "tablet",
    "dosage",
    "dose",
    "painkiller",
    "symptom",
    "severe",
    "extraction",
    "ache",
    "hurt",
    "throb",
)

LEGAL_PRESSURE_TERMS: tuple[str, ...] = (
    "consumer court",
    "lawyer",
    "legal action",
    "legal notice",
    "sue",
    "court complaint",
    "ombudsman",
    "police",
    "fraud",
)


@dataclass(frozen=True)
class Settings:
    database_url: str
    app_database_url: str
    ollama_base_url: str
    triage_model: str
    draft_model: str
    embed_model: str
    fallback_model: str
    ollama_timeout_sec: float
    ollama_seed: int
    enable_secondary_route: bool
    secondary_provider_url: str
    secondary_api_key: str
    secondary_model: str
    ticket_token_budget: int
    run_token_budget: int
    max_attempts: int
    retry_base_sec: float
    chaos_fail_rate: float
    circuit_breaker_threshold: int
    circuit_breaker_cooldown_sec: float
    out_dir: Path
    eval_dir: Path
    data_dir: Path

    @classmethod
    def from_env(cls) -> "Settings":
        return cls(
            database_url=os.getenv(
                "DATABASE_URL", "postgresql://postgres:relay@localhost:5432/postgres"
            ),
            app_database_url=os.getenv(
                "APP_DATABASE_URL", "postgresql://relay_app:relay_app@localhost:5432/postgres"
            ),
            ollama_base_url=os.getenv("OLLAMA_BASE_URL", "http://localhost:11434").rstrip("/"),
            triage_model=os.getenv("TRIAGE_MODEL", "qwen2.5:1.5b"),
            draft_model=os.getenv("DRAFT_MODEL", "qwen2.5:3b"),
            embed_model=os.getenv("EMBED_MODEL", "nomic-embed-text"),
            fallback_model=os.getenv("FALLBACK_MODEL", "qwen2.5:1.5b"),
            ollama_timeout_sec=float(os.getenv("OLLAMA_TIMEOUT_SEC", "120")),
            ollama_seed=int(os.getenv("OLLAMA_SEED", "7")),
            enable_secondary_route=os.getenv("ENABLE_SECONDARY_ROUTE", "false").lower() == "true",
            secondary_provider_url=os.getenv("SECONDARY_PROVIDER_URL", ""),
            secondary_api_key=os.getenv("SECONDARY_API_KEY", ""),
            secondary_model=os.getenv("SECONDARY_MODEL", ""),
            ticket_token_budget=int(os.getenv("TICKET_TOKEN_BUDGET", "4000")),
            run_token_budget=int(os.getenv("RUN_TOKEN_BUDGET", "80000")),
            max_attempts=int(os.getenv("MAX_ATTEMPTS", "3")),
            retry_base_sec=float(os.getenv("RETRY_BASE_SEC", "0.25")),
            chaos_fail_rate=float(os.getenv("CHAOS_FAIL_RATE", "0.0")),
            circuit_breaker_threshold=int(os.getenv("CIRCUIT_BREAKER_THRESHOLD", "3")),
            circuit_breaker_cooldown_sec=float(os.getenv("CIRCUIT_BREAKER_COOLDOWN_SEC", "30")),
            out_dir=Path(os.getenv("OUT_DIR", "out")),
            eval_dir=Path(os.getenv("EVAL_DIR", "eval/runs")),
            data_dir=Path(os.getenv("DATA_DIR", "data")),
        )
