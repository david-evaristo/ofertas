"""Batch semantic normalization of products for cross-supermarket comparison."""

import asyncio
import hashlib
import json
import logging
import random
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal, Protocol

from pydantic import BaseModel, Field

from app.domain.exceptions import CollectorError
from app.processing.flyer_extractor import _is_transient_error
from app.processing.measures import BaseUnit, extract_measure, normalize_measure_pair
from app.processing.normalizer import _normalize_key_part, clean_html

logger = logging.getLogger(__name__)

CANONICAL_CATEGORIES = (
    "Acougue",
    "Aves e Peixes",
    "Frios e Laticinios",
    "Mercearia",
    "Bebidas",
    "Bebidas Alcoolicas",
    "Hortifruti",
    "Padaria",
    "Congelados",
    "Doces e Biscoitos",
    "Limpeza",
    "Higiene e Beleza",
    "Bebes",
    "Pet",
    "Bazar",
    "Sazonais",
)

_PACKAGING_WORDS = frozenset(
    {
        "bandeja",
        "caixa",
        "cartucho",
        "embalagem",
        "fardo",
        "frasco",
        "garrafa",
        "lata",
        "latinha",
        "pacote",
        "pct",
        "peca",
        "pet",
        "pote",
        "refil",
        "sache",
        "tp",
        "un",
        "unid",
        "unidade",
        "unidades",
        "vidro",
        "vp",
    }
)
_MEASURE_TOKEN_RE = re.compile(
    r"\b\d+(?:[.,]\d+)?\s*(?:kg|g|mg|ml|lt|l|litros?|un|unid|unidades?|rolos?|capsulas?)\b",
    re.IGNORECASE,
)
_MULTIPACK_TOKEN_RE = re.compile(
    r"\b\d+\s*[xX]\s*\d+(?:[.,]\d+)?\s*(?:kg|g|mg|ml|lt|l|litros?)\b",
    re.IGNORECASE,
)
_COMPLEX_MEASURE_HINT_RE = re.compile(
    r"\b(?:ou|combo|kit)\b|\d+(?:[.,]\d+)?\s*(?:kg|g|mg|ml|lt|l)\s*/\s*\d+",
    re.IGNORECASE,
)

_NORMALIZATION_PROMPT = """
You are normalizing Brazilian supermarket product titles for cross-supermarket price comparison.
For each input item (with `product_id`, `name`, `brand`, `unit`, `category_name`), return a
structured normalization entry preserving `product_id`:

1. `canonical_item`: generic product type as a lowercase ASCII hyphenated slug WITHOUT brand,
   without packaging words (pacote, lata, vidro, sache, caixa, bandeja), and without weight/volume.
   Use consistent canonical terms across synonyms:
   - "Detergente em po Omo" and "Lava Roupas em Po Brilhante" -> "lava-roupas-em-po"
   - "Arroz Solito Tipo 1 5kg" and "Arroz Broto Legal 5kg" -> "arroz-branco-tipo-1"
   - "Azeite de Oliva Extra Virgem Andorinha 250ml" -> "azeite-oliva-extra-virgem"
   - "Contra File Bovino Frigon kg" -> "contra-file-bovino"
   - "Cerveja Brahma Malzbier 350ml" -> "cerveja-malzbier"
   - "Cerveja Heineken 473ml" -> "cerveja-puro-malte"
   - "Amaciante de Roupas Concentrado Comfort 500ml" -> "amaciante-concentrado"
   - "Amaciante Urca 2L" and "Amaciante Ype 2L" -> "amaciante-roupas"
   Be specific enough NEVER to merge distinct products (e.g. never merge chicken with bacon,
   or tender with sausage, or whole milk with condensed milk).
2. `canonical_label`: clean, human-readable Portuguese label for the generic product
   (e.g. "Arroz Branco Tipo 1", "Lava Roupas em Pó", "Contra Filé Bovino").
3. `canonical_brand`: standardized brand name (title case, e.g. "Seara", "Omo", "Nescau"),
   or null for unbranded/bulk items.
4. `canonical_variant`: relevant flavor/type/cut differentiator if needed to distinguish SKUs
   within the same `canonical_item` (e.g. "tradicional", "zero", "integral"), or null.
5. `canonical_category`: choose one from: Acougue, Aves e Peixes, Frios e Laticinios, Mercearia,
   Bebidas, Bebidas Alcoolicas, Hortifruti, Padaria, Congelados, Doces e Biscoitos, Limpeza,
   Higiene e Beleza, Bebes, Pet, Bazar, Sazonais.
6. `base_unit` and `base_quantity`: normalized total quantity in "kg", "l", or "un"
   (e.g. 500g -> base_unit="kg", base_quantity=0.5; 350ml -> base_unit="l", base_quantity=0.35;
   12x350ml -> base_unit="l", base_quantity=4.2; c/8 un -> base_unit="un", base_quantity=8).
   Leave null if ambiguous or unknown.
7. `confidence`: 0.0 to 1.0 reflecting how unambiguous the generic product identification is.
""".strip()


@dataclass(frozen=True)
class ProductToNormalize:
    """Minimal product metadata sent to the normalization pipeline."""

    product_id: int
    name: str
    brand: str | None
    unit: str
    category_name: str | None


class NormalizedProductItem(BaseModel):
    """Structured semantic normalization output for one product."""

    product_id: int
    canonical_item: str = Field(min_length=1)
    canonical_label: str = Field(min_length=1)
    canonical_brand: str | None = None
    canonical_variant: str | None = None
    canonical_category: str | None = None
    base_unit: BaseUnit | None = None
    base_quantity: float | None = None
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)


class NormalizedProductBatch(BaseModel):
    """Structured output returned by the LLM for a batch of products."""

    items: list[NormalizedProductItem] = Field(default_factory=list)


class ProductNormalizerProtocol(Protocol):
    """Protocol implemented by batch product normalizers."""

    model_name: str
    prompt_version: str

    async def normalize_batch(
        self,
        products: Sequence[ProductToNormalize],
    ) -> list[NormalizedProductItem]:
        """Normalize a batch of products into canonical representations."""


def compute_source_hash(product: ProductToNormalize) -> str:
    """Compute a stable SHA-256 hash of the product attributes used for normalization."""
    payload = "|".join(
        (
            product.name.strip(),
            (product.brand or "").strip(),
            product.unit.strip(),
            (product.category_name or "").strip(),
        )
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _reconcile_item(
    product: ProductToNormalize,
    item: NormalizedProductItem,
) -> NormalizedProductItem:
    """Apply deterministic guards on top of an LLM or rule-based normalization."""
    det_measure = extract_measure(product.name, product.unit)
    llm_measure = normalize_measure_pair(item.base_unit, item.base_quantity)
    combined_text = f"{product.name} {product.unit}".strip()
    is_generic_un_fallback = (
        det_measure is not None
        and det_measure.base_unit == "un"
        and det_measure.base_quantity == 1
    )
    has_complex_hint = _COMPLEX_MEASURE_HINT_RE.search(combined_text) is not None
    if llm_measure is not None and (
        det_measure is None or is_generic_un_fallback or has_complex_hint
    ):
        base_unit: BaseUnit | None = llm_measure.base_unit
        base_quantity: float | None = float(llm_measure.base_quantity)
    elif det_measure is not None:
        base_unit = det_measure.base_unit
        base_quantity = float(det_measure.base_quantity)
    else:
        base_unit = None
        base_quantity = None

    canonical_item = _normalize_key_part(item.canonical_item) or _normalize_key_part(product.name)
    canonical_label = clean_html(item.canonical_label) or product.name
    canonical_brand = clean_html(item.canonical_brand) or clean_html(product.brand)
    canonical_variant = _normalize_key_part(item.canonical_variant) or None
    canonical_category = (
        item.canonical_category if item.canonical_category in CANONICAL_CATEGORIES else None
    )

    return NormalizedProductItem(
        product_id=product.product_id,
        canonical_item=canonical_item or f"product-{product.product_id}",
        canonical_label=canonical_label,
        canonical_brand=canonical_brand,
        canonical_variant=canonical_variant,
        canonical_category=canonical_category,
        base_unit=base_unit,
        base_quantity=base_quantity,
        confidence=item.confidence,
    )


def normalize_product_deterministic(product: ProductToNormalize) -> NormalizedProductItem:
    """Build a deterministic canonical normalization without calling an LLM."""
    stripped = _MULTIPACK_TOKEN_RE.sub(" ", product.name)
    stripped = _MEASURE_TOKEN_RE.sub(" ", stripped)
    brand_slug = _normalize_key_part(product.brand)
    brand_tokens = set(brand_slug.split("-")) if brand_slug else set()

    raw_slug = _normalize_key_part(stripped)
    kept_tokens = [
        token
        for token in raw_slug.split("-")
        if token and token not in _PACKAGING_WORDS and token not in brand_tokens
    ]
    canonical_item = "-".join(kept_tokens) or _normalize_key_part(product.name)
    label_words = [word.capitalize() for word in kept_tokens] if kept_tokens else [product.name]
    canonical_label = " ".join(label_words)

    measure = extract_measure(product.name, product.unit)
    confidence = 0.85 if (product.brand and measure is not None) else 0.70

    return _reconcile_item(
        product,
        NormalizedProductItem(
            product_id=product.product_id,
            canonical_item=canonical_item or f"product-{product.product_id}",
            canonical_label=canonical_label,
            canonical_brand=product.brand,
            canonical_variant=None,
            canonical_category=None,
            base_unit=measure.base_unit if measure is not None else None,
            base_quantity=float(measure.base_quantity) if measure is not None else None,
            confidence=confidence,
        ),
    )


class GeminiProductNormalizer:
    """Text-only Gemini Structured Output normalizer for batches of products."""

    def __init__(
        self,
        *,
        api_key: str | None,
        model_name: str = "gemini-2.5-flash",
        prompt_version: str = "match-v1",
        timeout_seconds: float = 45.0,
        max_retries: int = 3,
        thinking_level: Literal["minimal", "low", "medium", "high"] | None = "minimal",
    ) -> None:
        """Configure the Gemini client and retry policy."""
        self.api_key = api_key
        self.model_name = model_name
        self.prompt_version = prompt_version
        self._timeout_seconds = timeout_seconds
        self._max_retries = max(0, max_retries)
        self._thinking_level = thinking_level
        self._client: object | None = None

    def _get_client(self) -> object:
        """Lazily create the `google.genai.Client` after validating the API key."""
        if self._client is not None:
            return self._client
        if not self.api_key:
            raise CollectorError("FLYER_LLM_API_KEY is required for Gemini product normalization")
        from google import genai

        self._client = genai.Client(api_key=self.api_key)
        return self._client

    async def normalize_batch(
        self,
        products: Sequence[ProductToNormalize],
    ) -> list[NormalizedProductItem]:
        """Normalize a batch of products in one Gemini Structured Output call."""
        if not products:
            return []

        from google.genai import types

        client = self._get_client()
        payload = [
            {
                "product_id": p.product_id,
                "name": p.name,
                "brand": p.brand,
                "unit": p.unit,
                "category_name": p.category_name,
            }
            for p in products
        ]
        payload_json = json.dumps(payload, ensure_ascii=False)
        prompt = f"{_NORMALIZATION_PROMPT}\n\nProducts JSON:\n{payload_json}"

        last_error: Exception | None = None
        for attempt in range(self._max_retries + 1):
            try:
                response = await asyncio.wait_for(
                    client.aio.models.generate_content(  # type: ignore[attr-defined]
                        model=self.model_name,
                        contents=[prompt],
                        config=types.GenerateContentConfig(
                            response_mime_type="application/json",
                            response_schema=NormalizedProductBatch,
                            temperature=0.1,
                            thinking_config=(
                                types.ThinkingConfig(thinking_level=self._thinking_level)
                                if self._thinking_level is not None
                                else None
                            ),
                        ),
                    ),
                    timeout=self._timeout_seconds,
                )
                parsed = getattr(response, "parsed", None)
                if not isinstance(parsed, NormalizedProductBatch):
                    text = getattr(response, "text", None) or "{}"
                    parsed = NormalizedProductBatch.model_validate_json(text)

                by_id = {p.product_id: p for p in products}
                reconciled: dict[int, NormalizedProductItem] = {}
                for item in parsed.items:
                    product = by_id.get(item.product_id)
                    if product is not None:
                        reconciled[item.product_id] = _reconcile_item(product, item)

                return [
                    reconciled.get(p.product_id) or normalize_product_deterministic(p)
                    for p in products
                ]
            except Exception as exc:  # noqa: BLE001
                last_error = exc
                if attempt >= self._max_retries or not _is_transient_error(exc):
                    break
                delay = min(16.0, float(2**attempt)) + random.uniform(0.0, 0.5)
                logger.warning(
                    "Retrying Gemini product normalization attempt %d/%d in %.2fs: %s",
                    attempt + 1,
                    self._max_retries + 1,
                    delay,
                    exc,
                )
                await asyncio.sleep(delay)

        raise CollectorError(f"Gemini product normalization failed: {last_error}") from last_error
