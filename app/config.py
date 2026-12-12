"""Application settings loaded from the environment and the `.env` file."""

from functools import lru_cache
from pathlib import Path

from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Typed application configuration."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "Offers Platform - São Carlos/SP"
    app_env: str = "development"
    log_level: str = "INFO"

    database_path: Path = Path("data/offers.db")

    scraper_user_agent: str = "OffersSaoCarlosBot/0.1 (+contact@example.com)"
    scraper_min_delay_seconds: float = Field(default=2.5, ge=0.0)
    scraper_max_delay_seconds: float = Field(default=4.5, ge=0.0)
    scraper_timeout_ms: int = Field(default=30_000, ge=1_000)
    scraper_headless: bool = True

    savegnago_base_url: str = "https://www.savegnago.com.br"
    savegnago_cep: str = "13563-150"
    savegnago_storage_state: Path = Path("recon_out/state.json")
    savegnago_max_pages: int = Field(default=50, ge=1, le=200)
    savegnago_page_size: int = Field(default=24, ge=1, le=200)
    savegnago_response_timeout_ms: int = Field(default=8_000, ge=1_000)
    savegnago_block_assets: bool = True
    savegnago_visit_showcase: bool = False

    jauserve_base_url: str = "https://www.jauserve.com.br"
    jauserve_store_postcodes: str = "13560-190,13560-462"
    jauserve_max_pages: int = Field(default=200, ge=1, le=500)

    supertonin_base_url: str = "https://www.supertonin.com.br"
    supertonin_offers_path: str = "/ofertas"
    supertonin_api_base_url: str = "https://services.vipcommerce.com.br"
    supertonin_organization_id: int = Field(default=346, ge=1)
    supertonin_filial_id: int = Field(default=1, ge=1)
    supertonin_cd_ids_raw: str = Field(
        default="8",
        validation_alias=AliasChoices("SUPERTONIN_CD_IDS", "supertonin_cd_ids_raw"),
    )
    supertonin_max_pages: int = Field(default=100, ge=1, le=500)
    supertonin_page_size: int = Field(default=100, ge=1, le=100)

    @property
    def supertonin_cd_ids(self) -> list[str]:
        """Return the configured distribution-center ids without duplicates or spaces."""
        cd_ids: list[str] = []
        seen: set[str] = set()
        for part in self.supertonin_cd_ids_raw.split(","):
            cd_id = part.strip()
            if cd_id and cd_id not in seen:
                seen.add(cd_id)
                cd_ids.append(cd_id)
        return cd_ids

    @property
    def jauserve_postcodes(self) -> list[str]:
        """Return the configured store postcodes in order, without duplicates."""
        postcodes: list[str] = []
        seen: set[str] = set()
        for part in self.jauserve_store_postcodes.split(","):
            postcode = part.strip()
            if postcode and postcode not in seen:
                seen.add(postcode)
                postcodes.append(postcode)
        return postcodes

    api_default_limit: int = Field(default=20, ge=1, le=100)
    api_max_limit: int = Field(default=100, ge=1, le=500)
    api_cors_origins: str = "http://localhost:5173,http://127.0.0.1:5173"

    @property
    def cors_origins(self) -> list[str]:
        """Return configured CORS origins without empty entries or duplicates."""
        origins: list[str] = []
        seen: set[str] = set()
        for part in self.api_cors_origins.split(","):
            origin = part.strip()
            if origin and origin not in seen:
                seen.add(origin)
                origins.append(origin)
        return origins


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return the cached application settings instance."""
    return Settings()
