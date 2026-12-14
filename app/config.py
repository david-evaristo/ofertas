"""Application settings loaded from the environment and the `.env` file."""

from functools import lru_cache
from pathlib import Path
from typing import Literal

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
    log_dir: Path = Path("data/logs")
    log_to_file: bool = True
    log_retention_days: int = Field(default=30, ge=1)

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
    savegnago_flyers_url: str = "https://www.savegnago.com.br/saocarlos"
    savegnago_flyer_allowed_hosts: str = "www.savegnago.com.br,imagens.savegnagoonline.com.br"
    savegnago_sao_carlos_store_numbers: str = "29,33,35"
    savegnago_flyers_enabled_campaigns: str = ""
    savegnago_sitemap_cache_path: Path = Path("data/cache/savegnago_sitemap.json")
    savegnago_sitemap_ttl_hours: int = Field(default=168, ge=1)
    savegnago_pdp_max_fetches: int = Field(default=100, ge=1, le=1000)
    savegnago_pdp_batch_size: int = Field(default=10, ge=1, le=50)
    savegnago_pdp_max_concurrency: int = Field(default=5, ge=1, le=20)
    savegnago_pdp_min_delay_seconds: float = Field(default=0.3, ge=0.0)
    savegnago_pdp_max_delay_seconds: float = Field(default=0.8, ge=0.0)

    jauserve_base_url: str = "https://www.jauserve.com.br"
    jauserve_store_postcodes: str = "13560-190,13560-462"
    jauserve_max_pages: int = Field(default=200, ge=1, le=500)
    jauserve_page_size: int = Field(default=200, ge=1, le=200)
    jauserve_response_timeout_ms: int = Field(default=8_000, ge=1_000)
    jauserve_block_assets: bool = True
    jauserve_flyers_url: str = (
        "https://jauservesupermercados.com.br/tabloides/cidades/sao-carlos/"
    )
    jauserve_sao_carlos_store_numbers: str = "06,07,09,10,13,18,22,32"
    jauserve_flyers_enabled_campaigns: str = ""
    jauserve_flyer_crops_enabled: bool = False
    jauserve_pdp_max_fetches: int = Field(default=200, ge=1, le=2000)
    jauserve_pdp_batch_size: int = Field(default=10, ge=1, le=50)
    jauserve_pdp_max_concurrency: int = Field(default=3, ge=1, le=20)
    jauserve_pdp_min_delay_seconds: float = Field(default=0.3, ge=0.0)
    jauserve_pdp_max_delay_seconds: float = Field(default=0.8, ge=0.0)
    jauserve_pdp_apply_category: bool = True

    flyer_storage_dir: Path = Path("data/flyers")
    flyer_media_dir: Path = Path("data/flyers/media")
    flyer_media_url_prefix: str = "/api/media"
    flyer_retention_days: int = Field(default=30, ge=1)
    flyer_dpi: int = Field(default=180, ge=72, le=600)
    flyer_max_band_width_px: int = Field(default=2600, ge=800, le=6000)
    flyer_bands_per_page: int = Field(default=3, ge=1, le=10)
    flyer_overlap_ratio: float = Field(default=0.15, ge=0.0, lt=0.5)
    flyer_image_format: Literal["jpeg", "png"] = "jpeg"
    flyer_jpeg_quality: int = Field(default=85, ge=1, le=100)
    flyer_llm_provider: str = "gemini"
    flyer_llm_model: str = "gemini-2.5-flash"
    flyer_llm_api_key: str | None = None
    flyer_llm_max_concurrency: int = Field(default=3, ge=1, le=20)
    flyer_llm_timeout_seconds: float = Field(default=45.0, gt=0.0)
    flyer_llm_max_retries: int = Field(default=3, ge=0, le=10)
    flyer_llm_thinking_level: Literal["minimal", "low", "medium", "high"] | None = "minimal"
    flyer_confidence_threshold: float = Field(default=0.70, ge=0.0, le=1.0)

    matching_llm_model: str = "gemini-2.5-flash"
    matching_batch_size: int = Field(default=50, ge=1, le=200)
    matching_min_confidence: float = Field(default=0.75, ge=0.0, le=1.0)
    matching_prompt_version: str = "match-v1"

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
    supertonin_flyers_base_url: str = "https://www.luiztonin.com.br"
    supertonin_flyers_store_id: str = "10"
    supertonin_sao_carlos_store_numbers: str = "12"
    supertonin_flyers_enabled_campaigns: str = ""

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
    def supertonin_store_numbers(self) -> list[str]:
        """Return configured Sao Carlos Super Tonin store numbers without duplicates."""
        numbers: list[str] = []
        seen: set[str] = set()
        for part in self.supertonin_sao_carlos_store_numbers.split(","):
            number = part.strip()
            if number and number not in seen:
                seen.add(number)
                numbers.append(number)
        return numbers

    @property
    def supertonin_enabled_campaigns(self) -> list[str]:
        """Return enabled Super Tonin flyer campaign keys/titles, or empty list for all."""
        campaigns: list[str] = []
        seen: set[str] = set()
        for part in self.supertonin_flyers_enabled_campaigns.split(","):
            campaign = part.strip()
            if campaign and campaign not in seen:
                seen.add(campaign)
                campaigns.append(campaign)
        return campaigns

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

    @property
    def jauserve_store_numbers(self) -> list[str]:
        """Return the configured Sao Carlos physical store numbers without duplicates."""
        numbers: list[str] = []
        seen: set[str] = set()
        for part in self.jauserve_sao_carlos_store_numbers.split(","):
            number = part.strip()
            if number and number not in seen:
                seen.add(number)
                numbers.append(number)
        return numbers

    @property
    def jauserve_enabled_campaigns(self) -> list[str]:
        """Return enabled flyer campaign keys/titles, or empty list for all."""
        campaigns: list[str] = []
        seen: set[str] = set()
        for part in self.jauserve_flyers_enabled_campaigns.split(","):
            campaign = part.strip()
            if campaign and campaign not in seen:
                seen.add(campaign)
                campaigns.append(campaign)
        return campaigns

    @property
    def savegnago_store_numbers(self) -> list[str]:
        """Return configured Sao Carlos Savegnago store numbers without duplicates."""
        numbers: list[str] = []
        seen: set[str] = set()
        for part in self.savegnago_sao_carlos_store_numbers.split(","):
            number = part.strip()
            if number and number not in seen:
                seen.add(number)
                numbers.append(number)
        return numbers

    @property
    def savegnago_enabled_campaigns(self) -> list[str]:
        """Return enabled Savegnago flyer campaign keys/titles, or empty list for all."""
        campaigns: list[str] = []
        seen: set[str] = set()
        for part in self.savegnago_flyers_enabled_campaigns.split(","):
            campaign = part.strip()
            if campaign and campaign not in seen:
                seen.add(campaign)
                campaigns.append(campaign)
        return campaigns

    @property
    def savegnago_allowed_hosts(self) -> list[str]:
        """Return allowed hostnames for Savegnago flyer pages and PDFs."""
        hosts: list[str] = []
        seen: set[str] = set()
        for part in self.savegnago_flyer_allowed_hosts.split(","):
            host = part.strip().lower()
            if host and host not in seen:
                seen.add(host)
                hosts.append(host)
        return hosts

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
