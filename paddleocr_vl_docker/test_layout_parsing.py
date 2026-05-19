#!/usr/bin/env python3
from __future__ import annotations

import argparse
import base64
import json
from pathlib import Path

import requests


def infer_file_type(path: Path) -> int:
    if path.suffix.lower() == ".pdf":
        return 0
    return 1


def decode_image_value(value: object) -> bytes | None:
    if isinstance(value, dict):
        for key in ("data", "base64", "image"):
            nested = value.get(key)
            if isinstance(nested, str):
                value = nested
                break
    if not isinstance(value, str) or not value.strip():
        return None
    raw = value.strip()
    if raw.lower().startswith("data:") and "," in raw:
        raw = raw.split(",", 1)[1]
    try:
        return base64.b64decode(raw)
    except Exception:
        return None


def save_markdown_images(result: dict, output_dir: Path) -> int:
    pages = result.get("layoutParsingResults")
    if not isinstance(pages, list):
        return 0
    image_dir = output_dir / "imgs"
    saved = 0
    for page_index, page in enumerate(pages, start=1):
        if not isinstance(page, dict):
            continue
        markdown = page.get("markdown")
        if not isinstance(markdown, dict):
            continue
        images = markdown.get("images")
        if not isinstance(images, dict):
            continue
        for name, value in images.items():
            data = decode_image_value(value)
            if data is None:
                continue
            image_dir.mkdir(parents=True, exist_ok=True)
            target = image_dir / f"p{page_index:03d}_{Path(str(name)).name}"
            target.write_bytes(data)
            saved += 1
    return saved


def main() -> int:
    parser = argparse.ArgumentParser(description="Test a running PaddleOCR-VL Docker service.")
    parser.add_argument("input", help="PDF or image file to parse")
    parser.add_argument("--url", default="http://localhost:8080/layout-parsing", help="PaddleOCR-VL layout parsing endpoint")
    parser.add_argument("--output-dir", default="import_test/paddleocr_vl_service_probe", help="Directory for response files")
    parser.add_argument("--timeout", type=int, default=600, help="Request timeout seconds")
    args = parser.parse_args()

    input_path = Path(args.input).resolve()
    if not input_path.exists():
        raise SystemExit(f"Input not found: {input_path}")

    output_dir = Path(args.output_dir).resolve()
    output_dir.mkdir(parents=True, exist_ok=True)

    encoded = base64.b64encode(input_path.read_bytes()).decode("ascii")
    payload = {
        "file": encoded,
        "fileType": infer_file_type(input_path),
        "prettifyMarkdown": True,
        "visualize": False,
        "restructurePages": False,
        "outputFormats": [],
    }
    response = requests.post(args.url, json=payload, timeout=args.timeout)
    response.raise_for_status()
    data = response.json()

    json_path = output_dir / f"{input_path.stem}_response.json"
    json_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

    markdown_text = ""
    result = data.get("result") if isinstance(data, dict) else None
    if isinstance(result, dict):
        image_count = save_markdown_images(result, output_dir)
        for key in ("markdown", "md", "markdownText", "documentMarkdown"):
            value = result.get(key)
            if isinstance(value, str):
                markdown_text = value
                break
        if not markdown_text:
            pages = result.get("pages")
            if isinstance(pages, list):
                parts = []
                for page in pages:
                    if isinstance(page, dict):
                        value = page.get("markdown") or page.get("md") or page.get("markdownText")
                        if isinstance(value, str):
                            parts.append(value)
                markdown_text = "\n\n".join(parts)
        if not markdown_text:
            pages = result.get("layoutParsingResults")
            if isinstance(pages, list):
                parts = []
                for page in pages:
                    if not isinstance(page, dict):
                        continue
                    markdown = page.get("markdown")
                    if isinstance(markdown, dict) and isinstance(markdown.get("text"), str):
                        parts.append(markdown["text"])
                markdown_text = "\n\n".join(parts)

    if markdown_text:
        md_path = output_dir / f"{input_path.stem}.md"
        md_path.write_text(markdown_text, encoding="utf-8")
        print(f"Markdown: {md_path}")
    if isinstance(result, dict) and image_count:
        print(f"Images: {output_dir / 'imgs'} ({image_count})")
    print(f"JSON: {json_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
