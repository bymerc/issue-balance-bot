"""Render 3 exact 1080x1350 PNG slides using Playwright + finalized card_renderer.html."""
from __future__ import annotations

import base64
from pathlib import Path
from typing import Any

from playwright.sync_api import sync_playwright


def render_three_slides(
    payload: dict[str, Any],
    renderer_html: Path,
    output_dir: Path,
    theme: str = "light",
    ratio: str = "4:5",
) -> dict[str, Any]:
    output_dir.mkdir(parents=True, exist_ok=True)
    file_url = renderer_html.resolve().as_uri()

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page(viewport={"width": 1280, "height": 1500})
        page.goto(file_url, wait_until="networkidle")
        page.evaluate("() => document.fonts ? document.fonts.ready : Promise.resolve()")
        result = page.evaluate(
            "([data, th, rt]) => window.renderVsNews(data, th, rt)",
            [payload, theme, ratio],
        )
        browser.close()

    layout_metrics = result.get("layoutMetrics") or []
    if any(m.get("overflow") for m in layout_metrics if isinstance(m, dict)):
        raise ValueError(f"Card text overflowed canvas even at minimum scale: {layout_metrics}")

    base_name = result["baseFilename"]
    png_paths: list[Path] = []
    for idx, data_url in enumerate(result["slides"], start=1):
        b64_part = data_url.split(",", 1)[1]
        out_file = output_dir / f"{base_name}_{idx:02d}.png"
        out_file.write_bytes(base64.b64decode(b64_part))
        png_paths.append(out_file)

    return {
        "base_filename": base_name,
        "caption": result["caption"],
        "layout_metrics": layout_metrics,
        "png_paths": png_paths,
    }
