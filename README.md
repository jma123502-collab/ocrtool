# ocrtool

`ocrtool` is a small desktop workflow for turning math-heavy PDF/image documents into Markdown and website-ready question ZIP packages.

It is designed around PaddleOCR-VL:

1. Start the PaddleOCR-VL Docker service.
2. Select a PDF or page image in the GUI.
3. OCR the document into Markdown and extracted images.
4. Convert the Markdown into a question import package containing `questions.json` and `media/`.
5. Optionally call a local or online OpenAI-compatible text LLM to clean each question and add tags.

No API keys are committed. Put keys in environment variables or enter them in the GUI only when needed.

## Project Layout

```text
ocrtool/
  ocrtool_gui.py                    # Tkinter GUI for OCR and packaging
  markdown_to_package.py            # CLI converter from PaddleOCR Markdown to question ZIP
  start_ocrtool_gui.bat             # Windows launcher
  requirements.txt                  # Python GUI/client dependencies
  .env.example                      # Optional AI settings template
  paddleocr_vl_docker/
    compose.yaml                    # PaddleOCR-VL service
    start_service.ps1               # Docker Compose helper
    test_layout_parsing.py          # CLI service smoke test
    .env.example
```

## Requirements

- Windows 10/11 is the primary tested environment.
- Python 3.10+.
- Docker Desktop.
- NVIDIA GPU support if you use the official GPU PaddleOCR-VL Docker images.
- A running PaddleOCR-VL API at `http://localhost:8080/layout-parsing`.

Install Python dependencies:

```powershell
python -m pip install -r requirements.txt
```

## Start PaddleOCR-VL

```powershell
cd paddleocr_vl_docker
Copy-Item .env.example .env
powershell -ExecutionPolicy Bypass -File .\start_service.ps1 -Detached
```

Check the service:

```powershell
Invoke-RestMethod http://localhost:8080/health
```

If Docker is already running the service elsewhere, you can skip this step and point the GUI to that endpoint.

## Use the GUI

```powershell
python ocrtool_gui.py
```

On Windows, you can also double-click:

```text
start_ocrtool_gui.bat
```

Recommended workflow:

1. Choose a PDF or image.
2. Choose an output folder.
3. Confirm the PaddleOCR-VL endpoint, usually `http://localhost:8080/layout-parsing`.
4. Click the parse button.
5. Review the generated Markdown preview and extracted images.
6. Fill source name, unit, grade, tags, and status.
7. Click the packaging button to create `upload_package/` and `upload_package.zip`.

The ZIP package contains:

- `questions.json`: upload-ready question array.
- `questions.raw.json`: intermediate parsed question data.
- `questions.site.json`: same upload-ready question array for inspection.
- `import_payload.json`: API import payload if your server supports JSON import.
- `summary.json`: counts and manual-review hints.
- `image_manifest.json`: copied image mapping.
- `media/`: extracted images referenced by Markdown.

## CLI: OCR Service Smoke Test

```powershell
python paddleocr_vl_docker\test_layout_parsing.py "D:\path\to\paper.pdf" --output-dir output\probe
```

This writes the raw JSON response, Markdown, and extracted images into the output folder.

## CLI: Convert Markdown To Upload Package

```powershell
python markdown_to_package.py output\probe\paper.md `
  --package-dir output\paper_package `
  --zip-output output\paper_package.zip `
  --source-name "2024 高考数学" `
  --subject math `
  --grade 高中 `
  --unit "集合与常用逻辑用语" `
  --tags "高中数学,高考真题" `
  --status published `
  --clean
```

## Optional AI Cleanup

`markdown_to_package.py` can call an OpenAI-compatible chat completion endpoint to clean each question and add tags.

PowerShell example:

```powershell
$env:OCRTOOL_AI_API_BASE = "http://localhost:9888"
$env:OCRTOOL_AI_MODEL = "qwen/qwen3.5-9b"
$env:OCRTOOL_AI_API_KEY = "your-local-or-remote-key"

python markdown_to_package.py output\probe\paper.md `
  --package-dir output\paper_package `
  --zip-output output\paper_package.zip `
  --use-ai `
  --clean
```

Never commit real API keys. `.env` files and `output/` are ignored by Git.

## Notes

- PaddleOCR-VL is best used as the first OCR step for complex math documents because it preserves formulas, tables, and embedded images better than line-by-line OCR.
- The converter is rule-based first, then optionally AI-assisted. Always spot-check the generated package before uploading to production.
- If a document has unusual numbering or mixed sections, split it into smaller PDFs/images before OCR for better results.

