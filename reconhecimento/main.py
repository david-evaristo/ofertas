"""main module."""

# scripts/recon.py  ->  pip install playwright && playwright install chromium
import asyncio
import sys
import urllib.request

from playwright.async_api import async_playwright

BASE = "https://www.savegnago.com.br"  # ajuste para a URL de ofertas/e-commerce
URL = sys.argv[1] if len(sys.argv) > 1 else BASE


async def main():
    try:
        print(urllib.request.urlopen(f"{BASE}/robots.txt", timeout=10).read().decode()[:3000])
    except Exception as e:
        print("robots.txt indisponível:", e)
    async with async_playwright() as p:
        browser = await p.chromium.launch()
        page = await browser.new_page()

        async def on_response(r):
            ct = r.headers.get("content-type", "")
            if "json" in ct:
                print("JSON:", r.status, r.url)

        page.on("response", on_response)
        await page.goto(URL, wait_until="networkidle")
        await page.screenshot(path="recon.png", full_page=True)
        open("recon.html", "w").write(await page.content())
        await browser.close()


asyncio.run(main())
