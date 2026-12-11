"""Capture Savegnago GraphQL payloads and the storage state for a given CEP."""

import asyncio
import base64
import json
import re
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from playwright.async_api import ConsoleMessage, Request, Response, async_playwright

BASE = "https://www.savegnago.com.br"
OUT = Path("recon_out")
OUT.mkdir(exist_ok=True)


def decode_vars(url: str) -> dict[str, Any] | None:
    """Decode the base64-encoded GraphQL variables from a request URL."""
    try:
        ext = json.loads(parse_qs(urlparse(url).query).get("extensions", ["{}"])[0])
        v = ext.get("variables")
        return json.loads(base64.b64decode(v)) if v else None
    except Exception:
        return None


async def main() -> None:
    """Browse the site and save GraphQL responses, page snapshots, and session state."""
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=False)
        ctx = await browser.new_context(
            locale="pt-BR",
            viewport={"width": 1366, "height": 900},
        )
        page = await ctx.new_page()

        def on_request_failed(r: Request) -> None:
            """Log failed requests other than expected aborts."""
            if "ERR_ABORTED" not in str(r.failure):
                print("FAILED:", r.failure, r.url[:140])

        def on_console(m: ConsoleMessage) -> None:
            """Log browser console errors."""
            if m.type == "error":
                print("CONSOLE:", m.text[:160])

        page.on("requestfailed", on_request_failed)
        page.on("console", on_console)

        current: dict[str, str] = {"label": "home"}
        n = 0

        async def on_response(r: Response) -> None:
            """Save product-related GraphQL responses as JSON files."""
            nonlocal n
            u = r.url
            if "savegnago.com.br" in u and any(
                k in u
                for k in (
                    "operationName=Products",
                    "operationName=getProduct",
                    "product_search",
                )
            ):
                try:
                    body = await r.json()
                except Exception:
                    return
                n += 1
                filename = f"{current['label']}_{n:02d}.json"
                (OUT / filename).write_text(
                    json.dumps(
                        {"url": u, "variables": decode_vars(u), "body": body},
                        ensure_ascii=False,
                        indent=2,
                    ),
                    encoding="utf-8",
                )
                print(f"Saved {filename}", decode_vars(u))

        page.on("response", on_response)

        await page.goto(BASE, wait_until="networkidle")
        input("Enter CEP 13563-150 on the site, confirm the store, and press Enter... ")
        await ctx.storage_state(path=str(OUT / "state.json"))

        links: list[list[str]] = await page.eval_on_selector_all(
            "a[href]", "els => els.map(e => [e.innerText.trim(), e.href])"
        )
        seen: set[str] = set()
        for text, href in links:
            if (
                re.search(r"oferta|promo|encarte|colecao|desconto|jornal", href + text, re.I)
                and href not in seen
            ):
                seen.add(href)
                print("LINK:", text[:40], href)

        pages = [
            "promocoes",
            "ofertas-da-semana",
            "descontos-save-ganhe",
            "ofertas-exclusivas-online",
        ]

        for slug in pages:
            current["label"] = slug
            n = 0
            print(f"--- {slug}")
            await page.goto(f"{BASE}/{slug}", wait_until="networkidle")
            for _ in range(8):
                await page.mouse.wheel(0, 2500)
                await page.wait_for_timeout(1500)
            (OUT / f"{slug}.html").write_text(await page.content(), encoding="utf-8")
            await page.screenshot(path=str(OUT / f"{slug}.png"), full_page=True)
            await page.wait_for_timeout(3000)

        await browser.close()


if __name__ == "__main__":
    asyncio.run(main())
