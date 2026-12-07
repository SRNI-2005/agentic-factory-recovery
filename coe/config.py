from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime configuration loaded from environment / .env (spec §8)."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "postgresql+psycopg://coe:coe@localhost:5432/coe"
    mqtt_host: str = "localhost"
    mqtt_port: int = 1883
    default_seed: int = 42
    telemetry_chunk_interval_minutes: int = 10080
    solver_time_limit_seconds: int = 60
    solver_alpha_weight: float = 1.0
    solver_beta_weight: float = 1.0
    solver_normalize_objectives: bool = True
    solver_random_seed: int = 42
    solver_num_search_workers: int = 8

    simulate_default_speed: int = 30
    simulate_clone: bool = True
    simulate_max_horizon_days: int = 7

    # --- Phase 3 (spec §9) ---
    google_api_key: str | None = None     # read from .env; injected into os.environ for langchain-google-genai
    llm_provider: str | None = None       # no default: fail fast if unset
    llm_model: str | None = None          # no default: fail fast if unset
    llm_temperature: float = 0.0          # reproducibility
    strategy_max_rounds: int = 3
    llm_max_retries: int = 2
    benchmark_translation_accuracy: float = 0.90
    recovery_lock_wait_seconds: int = 600
    recovery_resource_aliases: dict[str, dict[str, tuple[str, str]]] = Field(default_factory=dict)
    e2e_repeats: int = Field(default=10, gt=0)
    publish_output_dir: str = "publication/"

    # --- Phase 4 local quantum research benchmark ---
    quantum_max_p: int = Field(default=3, gt=0)
    quantum_shots: int = Field(default=1024, gt=0)
    quantum_seed: int = Field(default=42, ge=0)
    quantum_time_limit_seconds: float = Field(default=300, gt=0)
    quantum_optimizer_max_iter: int = Field(default=1000, gt=0)
    quantum_var_ceiling: int = Field(default=24, gt=0)


@lru_cache
def get_settings() -> Settings:
    return Settings()
