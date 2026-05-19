# PaddleOCR-VL Docker Service

This folder contains a Docker Compose wrapper for the official PaddleOCR-VL service.

Official documentation:
https://www.paddleocr.ai/latest/version3.x/pipeline_usage/PaddleOCR-VL.html

## Requirements

- Docker Desktop
- NVIDIA GPU driver and NVIDIA Container Toolkit support
- Enough VRAM/shared memory for PaddleOCR-VL

## Start

Copy the example environment file first:

```powershell
Copy-Item .env.example .env
```

Then start the service:

```powershell
powershell -ExecutionPolicy Bypass -File .\start_service.ps1 -Detached
```

The service listens on:

```text
http://localhost:8080
```

Health check:

```powershell
Invoke-RestMethod http://localhost:8080/health
```

## Test

From this folder:

```powershell
python .\test_layout_parsing.py "D:\path\to\paper.pdf" --output-dir ..\output\probe
```

