#!/usr/bin/env python3
from __future__ import annotations

import argparse
import html
import json
import os
import re
import shutil
import sys
import zipfile
from pathlib import Path
from urllib import error, request


QUESTION_START_RE = re.compile(r"(?m)^\s*(\d{1,3})\.\s+")
ANSWER_RE = re.compile(r"【\s*答案\s*】\s*([A-D]|[^\n\r]*)")
ANALYSIS_MARK_RE = re.compile(r"【\s*(解析|分析|详解|解答)\s*】")
IMAGE_HTML_RE = re.compile(r'<img\s+[^>]*src=["\']([^"\']+)["\'][^>]*>', re.I)
IMAGE_MD_RE = re.compile(r'!\[[^\]]*]\(([^)]+)\)')
IMAGE_DIV_RE = re.compile(r"<div\b[^>]*>\s*(!\[[^\]]*]\([^)]+\))\s*</div>", re.I | re.S)
TABLE_RE = re.compile(r"<table\b[^>]*>.*?</table>", re.I | re.S)
TR_RE = re.compile(r"<tr\b[^>]*>(.*?)</tr>", re.I | re.S)
CELL_RE = re.compile(r"<t[dh]\b[^>]*>(.*?)</t[dh]>", re.I | re.S)
TAG_RE = re.compile(r"<[^>]+>")
OPTION_LINE_RE = re.compile(r"^\s*([A-D])\s*[\.．、]\s*(.+?)\s*$")
INLINE_OPTIONS_RE = re.compile(r"(?<![A-Za-z])([A-D])\s*[\.．、]\s*")


def safe_stem(value: str) -> str:
    cleaned = re.sub(r'[<>:"/\\|?*\s]+', "_", value.strip())
    cleaned = re.sub(r"_+", "_", cleaned).strip("._")
    return cleaned or "paddleocr_markdown_package"


def normalize_tags(value: str | list[str]) -> list[str]:
    if isinstance(value, list):
        raw_items = value
    else:
        raw_items = re.split(r"[,，、\n]+", value or "")
    items: list[str] = []
    for raw in raw_items:
        item = str(raw).strip()
        if item and item not in items:
            items.append(item)
    return items


def build_chat_url(base_url: str) -> str:
    base = base_url.strip().rstrip("/")
    if base.endswith("/chat/completions"):
        return base
    if base.endswith("/v1"):
        return f"{base}/chat/completions"
    return f"{base}/v1/chat/completions"


def extract_json(raw: str) -> dict:
    text = raw.strip()
    fenced = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, flags=re.S | re.I)
    if fenced:
        text = fenced.group(1)
    start = text.find("{")
    end = text.rfind("}")
    if start >= 0 and end > start:
        text = text[start : end + 1]
    return json.loads(text)


def call_text_llm(
    question: dict,
    *,
    base_url: str,
    api_key: str,
    model: str,
    timeout: int,
) -> dict:
    prompt = f"""
你是中国高中数学题库整理助手。请把下面这道题整理成网站导入 JSON。

要求：
1. 保留原有 Markdown、LaTeX 公式和图片引用，不要改写数学含义。
2. stem_text 只放题干和必要图片，不要包含答案解析。
3. options 是选项数组，只保留 A/B/C/D 的内容，不要带 "A." 前缀；非选择题为空数组。
4. answer_text 只放答案。
5. analysis_text 放解析、分析、详解。
6. question_type 只能是 single/fill/essay/judge。选择题为 single，填空题为 fill，解答题为 essay。
7. difficulty 只能是 basic/medium/hard/expert。
8. tags 是 2-6 个高中数学知识标签，knowledge_point 是更具体的知识点。
9. needs_manual_review 为 true/false，OCR 明显缺失、乱码、答案不确定、公式疑似错误时为 true。

只返回严格 JSON，不要 Markdown：
{{
  "question_type": "single",
  "difficulty": "medium",
  "stem_text": "",
  "options": [],
  "answer_text": "",
  "analysis_text": "",
  "knowledge_point": "",
  "tags": [],
  "needs_manual_review": false,
  "review_notes": ""
}}

题目原始数据：
{json.dumps(question, ensure_ascii=False)}
""".strip()
    payload = {
        "model": model,
        "temperature": 0,
        "max_tokens": 3000,
        "messages": [
            {"role": "system", "content": "Return strict JSON only."},
            {"role": "user", "content": prompt},
        ],
        "response_format": {"type": "json_object"},
    }
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = request.Request(
        build_chat_url(base_url),
        data=body,
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"},
        method="POST",
    )
    try:
        with request.urlopen(req, timeout=timeout) as response:
            data = json.loads(response.read().decode("utf-8"))
    except error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"LLM request failed: HTTP {exc.code} {detail}") from exc
    content = data["choices"][0]["message"]["content"]
    if isinstance(content, list):
        content = "\n".join(item.get("text", "") for item in content if isinstance(item, dict))
    return extract_json(str(content))


def find_question_starts(markdown: str) -> list[re.Match[str]]:
    matches = list(QUESTION_START_RE.finditer(markdown))
    start_at = None
    for index, match in enumerate(matches):
        if int(match.group(1)) == 1:
            start_at = index
            break
    if start_at is None:
        return []
    filtered: list[re.Match[str]] = []
    expected = 1
    for match in matches[start_at:]:
        number = int(match.group(1))
        if number == expected:
            filtered.append(match)
            expected += 1
    return filtered


def split_question_blocks(markdown: str) -> list[tuple[int, str]]:
    starts = find_question_starts(markdown)
    blocks: list[tuple[int, str]] = []
    for index, start in enumerate(starts):
        end = starts[index + 1].start() if index + 1 < len(starts) else len(markdown)
        number = int(start.group(1))
        blocks.append((number, markdown[start.start() : end].strip()))
    return blocks


def normalize_cell_text(value: str) -> str:
    text = TAG_RE.sub("", value)
    text = html.unescape(text)
    text = re.sub(r"\s+", " ", text).strip()
    return text.replace("|", r"\|")


def html_table_to_markdown(table_html: str) -> str:
    rows: list[list[str]] = []
    for row_match in TR_RE.finditer(table_html):
        cells = [normalize_cell_text(cell.group(1)) for cell in CELL_RE.finditer(row_match.group(1))]
        if cells:
            rows.append(cells)
    if not rows:
        return table_html
    width = max(len(row) for row in rows)
    normalized = [row + [""] * (width - len(row)) for row in rows]
    lines = [
        "| " + " | ".join(normalized[0]) + " |",
        "| " + " | ".join(["---"] * width) + " |",
    ]
    for row in normalized[1:]:
        lines.append("| " + " | ".join(row) + " |")
    return "\n".join(lines)


def convert_html_tables(text: str) -> str:
    return TABLE_RE.sub(lambda match: "\n\n" + html_table_to_markdown(match.group(0)) + "\n\n", text)


def cleanup_markdown_html(text: str) -> str:
    text = IMAGE_DIV_RE.sub(r"\1", text)
    text = re.sub(r"</?div\b[^>]*>", "", text, flags=re.I)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def strip_repeated_analysis_markers(text: str) -> str:
    text = re.sub(r"^\s*【\s*解析\s*】\s*", "", text.strip())
    text = re.sub(r"(【\s*解析\s*】\s*){2,}", "【解析】\n", text)
    return text.strip()


def split_inline_options(text: str) -> tuple[str, list[str]]:
    markers = list(INLINE_OPTIONS_RE.finditer(text))
    markers = [m for m in markers if m.group(1) in "ABCD"]
    if len(markers) < 2:
        return text, []
    first = markers[0]
    stem = text[: first.start()].strip()
    options: list[str] = []
    for index, marker in enumerate(markers):
        end = markers[index + 1].start() if index + 1 < len(markers) else len(text)
        value = text[marker.end() : end].strip()
        if value:
            options.append(value)
    return stem, options


def extract_options(stem_part: str) -> tuple[str, list[str]]:
    lines = stem_part.splitlines()
    stem_lines: list[str] = []
    options: list[str] = []
    collecting_options = False
    for line in lines:
        match = OPTION_LINE_RE.match(line)
        if match:
            collecting_options = True
            _unused_stem, inline_options = split_inline_options(line)
            if len(inline_options) >= 2:
                options.extend(inline_options)
            else:
                options.append(match.group(2).strip())
            continue
        if collecting_options and not line.strip():
            continue
        if collecting_options and len(options) < 4:
            inline_stem, inline_options = split_inline_options(line)
            if inline_options:
                options.extend(inline_options)
                if inline_stem:
                    stem_lines.append(inline_stem)
                continue
        stem_lines.append(line)

    if not options:
        stem_text, options = split_inline_options(stem_part)
        return stem_text.strip(), options

    return "\n".join(stem_lines).strip(), options


def parse_question_block(number: int, block: str) -> dict:
    block = re.sub(rf"^\s*{number}\.\s*", "", block, count=1).strip()
    answer_text = ""
    answer_match = ANSWER_RE.search(block)
    if answer_match:
        answer_text = answer_match.group(1).strip()
        stem_part = block[: answer_match.start()].strip()
        analysis_part = block[answer_match.end() :].strip()
    else:
        stem_part = block
        analysis_part = ""

    analysis_part = strip_repeated_analysis_markers(analysis_part)
    stem_text, options = extract_options(stem_part)
    stem_text = cleanup_markdown_html(convert_html_tables(stem_text))
    analysis_part = cleanup_markdown_html(convert_html_tables(analysis_part))
    question_type = "single" if options else ("fill" if "___" in stem_text or "____" in stem_text else "essay")
    return {
        "original_number": number,
        "question_type": question_type,
        "difficulty": "medium",
        "stem_text": stem_text,
        "options": options[:4],
        "answer_text": answer_text,
        "analysis_text": analysis_part,
        "knowledge_point": "",
        "tags": [],
        "needs_manual_review": False,
        "review_notes": "",
        "raw_markdown": block,
    }


def rewrite_image_refs(question: dict, md_dir: Path, package_dir: Path, image_index: int) -> int:
    assets: list[dict] = []

    def replace_path(section: str, text: str) -> str:
        nonlocal image_index

        def resolve_source(src: str) -> Path:
            src = src.strip()
            source = (md_dir / src).resolve() if not Path(src).is_absolute() else Path(src)
            if source.exists():
                return source
            # The PaddleOCR-VL GUI prefixes page numbers when exporting images
            # to avoid collisions, while Markdown keeps the original src.
            fuzzy_parent = (md_dir / Path(src).parent).resolve()
            if fuzzy_parent.exists():
                matches = sorted(fuzzy_parent.glob(f"*{Path(src).name}"))
                if matches:
                    return matches[0].resolve()
            return source

        def register_asset(src: str) -> str | None:
            nonlocal image_index
            source = resolve_source(src)
            if not source.exists():
                question["needs_manual_review"] = True
                question["review_notes"] = (question.get("review_notes", "") + f" Missing image: {src}").strip()
                return None
            suffix = source.suffix.lower() or ".jpg"
            rel = Path("media") / f"q{int(question['original_number']):03d}_{section}_{image_index:02d}{suffix}"
            image_index += 1
            assets.append(
                {
                    "section": section,
                    "source_path": str(source),
                    "relative_path": rel.as_posix(),
                    "original_path": src,
                }
            )
            return rel.as_posix()

        def html_replacement(match: re.Match[str]) -> str:
            rel = register_asset(match.group(1))
            return match.group(0) if rel is None else f"![Image]({rel})"

        def markdown_replacement(match: re.Match[str]) -> str:
            rel = register_asset(match.group(1))
            return match.group(0) if rel is None else match.group(0).replace(match.group(1), rel)

        text = IMAGE_HTML_RE.sub(html_replacement, text)
        text = IMAGE_MD_RE.sub(markdown_replacement, text)
        return cleanup_markdown_html(text)

    for section in ("stem_text", "analysis_text", "answer_text"):
        question[section] = replace_path(section, str(question.get(section) or ""))
    options = question.get("options") if isinstance(question.get("options"), list) else []
    question["options"] = [replace_path(f"option{index}", str(option)) for index, option in enumerate(options, start=1)]
    question["assets"] = assets
    return image_index


def merge_llm_result(base: dict, refined: dict) -> dict:
    allowed_types = {"single", "fill", "judge", "essay"}
    allowed_difficulty = {"basic", "medium", "hard", "expert"}
    merged = dict(base)
    for key in ("stem_text", "answer_text", "analysis_text", "knowledge_point", "review_notes"):
        value = refined.get(key)
        if isinstance(value, str) and value.strip():
            merged[key] = value.strip()
    if refined.get("question_type") in allowed_types:
        merged["question_type"] = refined["question_type"]
    if refined.get("difficulty") in allowed_difficulty:
        merged["difficulty"] = refined["difficulty"]
    if isinstance(refined.get("options"), list):
        merged["options"] = [str(item).strip() for item in refined["options"] if str(item).strip()]
    if isinstance(refined.get("tags"), list):
        merged["tags"] = [str(item).strip() for item in refined["tags"] if str(item).strip()]
    if isinstance(refined.get("needs_manual_review"), bool):
        merged["needs_manual_review"] = refined["needs_manual_review"]
    return merged


def build_site_item(question: dict, args: argparse.Namespace, fallback_tags: list[str]) -> dict:
    tags = question.get("tags") if isinstance(question.get("tags"), list) else []
    tags = [str(tag).strip() for tag in tags if str(tag).strip()] or fallback_tags
    return {
        "subject": args.subject,
        "grade": args.grade,
        "unit": args.unit,
        "question_type": question.get("question_type") or "essay",
        "difficulty": question.get("difficulty") or "medium",
        "source_type": "text",
        "status": args.status,
        "stem_text": str(question.get("stem_text") or "").strip(),
        "stem_image_url": "",
        "options": question.get("options") if isinstance(question.get("options"), list) else [],
        "answer_text": str(question.get("answer_text") or "").strip(),
        "analysis_text": str(question.get("analysis_text") or "").strip(),
        "analysis_image_url": "",
        "knowledge_point": str(question.get("knowledge_point") or "").strip(),
        "tags": tags,
        "assets": question.get("assets") if isinstance(question.get("assets"), list) else [],
        "original_number": question.get("original_number"),
        "needs_manual_review": bool(question.get("needs_manual_review")),
        "review_notes": str(question.get("review_notes") or ""),
    }


def write_package(questions: list[dict], args: argparse.Namespace, package_dir: Path, zip_output: Path) -> None:
    if package_dir.exists() and args.clean:
        shutil.rmtree(package_dir)
    package_dir.mkdir(parents=True, exist_ok=True)
    fallback_tags = normalize_tags(args.tags)
    site_items = [build_site_item(question, args, fallback_tags) for question in questions]
    media_dir = package_dir / "media"
    asset_manifest: list[dict] = []
    for index, item in enumerate(site_items, start=1):
        for asset in item.get("assets", []):
            source = Path(str(asset.get("source_path") or ""))
            rel = Path(str(asset.get("relative_path") or ""))
            if not source.exists() or not rel.parts:
                continue
            target = package_dir / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)
            asset_manifest.append(
                {
                    "question_index": index,
                    "section": asset.get("section", ""),
                    "file": rel.as_posix(),
                    "source": str(source),
                }
            )

    payload = {
        "mode": "json",
        "source_name": args.source_name,
        "defaults": {
            "subject": args.subject,
            "grade": args.grade,
            "unit": args.unit,
            "question_type": "single",
            "difficulty": "medium",
            "source_type": "text",
            "status": args.status,
            "tags": [],
        },
        "items": site_items,
    }
    summary = {
        "source_name": args.source_name,
        "pipeline": "paddleocr_markdown_to_package",
        "question_count": len(site_items),
        "manual_review_candidates": [
            int(item.get("original_number") or index)
            for index, item in enumerate(site_items, start=1)
            if item.get("needs_manual_review")
        ],
        "asset_count": len(asset_manifest),
        "fallback_tags": fallback_tags,
    }
    (package_dir / "questions.raw.json").write_text(json.dumps(questions, ensure_ascii=False, indent=2), encoding="utf-8")
    (package_dir / "questions.site.json").write_text(json.dumps(site_items, ensure_ascii=False, indent=2), encoding="utf-8")
    (package_dir / "questions.json").write_text(json.dumps(site_items, ensure_ascii=False, indent=2), encoding="utf-8")
    (package_dir / "import_payload.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    (package_dir / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    (package_dir / "image_manifest.json").write_text(json.dumps(asset_manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    (package_dir / "README.md").write_text(
        "\n".join(
            [
                "# Question Import Package",
                "",
                f"- Source: {args.source_name}",
                f"- Questions: {len(site_items)}",
                f"- Image assets: {len(asset_manifest)}",
                f"- Manual review candidates: {summary['manual_review_candidates'] or 'none'}",
                "",
                "Use `questions.json` for website import. Images are copied to `media/` and referenced with short Markdown image paths.",
                "`questions.site.json` is kept as the same data for compatibility.",
                "`import_payload.json` is the full API payload.",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    zip_output.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(zip_output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for path in package_dir.rglob("*"):
            if path.is_file():
                archive.write(path, path.relative_to(package_dir))


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Convert PaddleOCR-VL Markdown into website import package.")
    parser.add_argument("markdown", help="PaddleOCR-VL generated Markdown file")
    parser.add_argument("--package-dir", default="", help="Output package directory")
    parser.add_argument("--zip-output", default="", help="Output zip path")
    parser.add_argument("--source-name", default="", help="Source/package name")
    parser.add_argument("--subject", default="math")
    parser.add_argument("--grade", default="高中")
    parser.add_argument("--unit", default="")
    parser.add_argument("--tags", default="")
    parser.add_argument("--status", default="published", choices=["draft", "published", "archived"])
    parser.add_argument("--clean", action="store_true", help="Clean package directory before writing")
    parser.add_argument("--use-ai", action="store_true", help="Use a text LLM to refine every parsed question")
    parser.add_argument("--ai-base-url", default=os.environ.get("OCRTOOL_AI_API_BASE", os.environ.get("ATELIER_AI_API_BASE", "http://localhost:9888")))
    parser.add_argument("--ai-api-key", default=os.environ.get("OCRTOOL_AI_API_KEY", os.environ.get("ATELIER_AI_API_KEY", "")))
    parser.add_argument("--ai-model", default=os.environ.get("OCRTOOL_AI_MODEL", os.environ.get("ATELIER_AI_MODEL_DEFAULT", "qwen/qwen3.5-9b")))
    parser.add_argument("--ai-timeout", type=int, default=180)
    return parser


def main() -> int:
    args = build_arg_parser().parse_args()
    md_path = Path(args.markdown).resolve()
    if not md_path.exists():
        raise SystemExit(f"Markdown not found: {md_path}")
    if not args.source_name:
        args.source_name = md_path.stem
    output_root = md_path.parent / f"{safe_stem(md_path.stem)}_package"
    package_dir = Path(args.package_dir).resolve() if args.package_dir else output_root
    zip_output = Path(args.zip_output).resolve() if args.zip_output else package_dir.with_suffix(".zip")

    markdown = md_path.read_text(encoding="utf-8")
    blocks = split_question_blocks(markdown)
    if not blocks:
        raise SystemExit("No question blocks found in Markdown.")
    print(f"Question blocks: {len(blocks)}")

    questions: list[dict] = []
    image_index = 1
    for number, block in blocks:
        question = parse_question_block(number, block)
        image_index = rewrite_image_refs(question, md_path.parent, package_dir, image_index)
        if args.use_ai:
            if not args.ai_api_key:
                raise SystemExit("--use-ai requires --ai-api-key or OCRTOOL_AI_API_KEY")
            try:
                refined = call_text_llm(
                    question,
                    base_url=args.ai_base_url,
                    api_key=args.ai_api_key,
                    model=args.ai_model,
                    timeout=args.ai_timeout,
                )
                question = merge_llm_result(question, refined)
                print(f"AI refined Q{number:03d}")
            except Exception as exc:
                question["needs_manual_review"] = True
                question["review_notes"] = (question.get("review_notes", "") + f" AI refine failed: {exc}").strip()
                print(f"AI failed Q{number:03d}: {exc}", file=sys.stderr)
        questions.append(question)

    write_package(questions, args, package_dir, zip_output)
    print(f"Package: {package_dir}")
    print(f"Zip: {zip_output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
