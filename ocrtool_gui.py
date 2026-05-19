#!/usr/bin/env python3
from __future__ import annotations

import argparse
import base64
import json
import os
import queue
import re
import subprocess
import sys
import threading
from pathlib import Path
from tkinter import BOTH, END, LEFT, filedialog, messagebox, scrolledtext
import tkinter as tk
from tkinter import ttk

import requests
from PIL import Image, ImageTk


APP_DIR = Path(__file__).resolve().parent
DOCKER_DIR = APP_DIR / "paddleocr_vl_docker"
DEFAULT_OUTPUT_ROOT = APP_DIR / "output" / "paddleocr_vl_gui"
DOCKER_BIN = Path(r"C:\Program Files\Docker\Docker\resources\bin")
IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff"}


def safe_stem(value: str) -> str:
    cleaned = re.sub(r'[<>:"/\\|?*\s]+', "_", value.strip())
    cleaned = re.sub(r"_+", "_", cleaned).strip("._")
    return cleaned or "paddleocr_vl_result"


def infer_file_type(path: Path) -> int:
    return 0 if path.suffix.lower() == ".pdf" else 1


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


def extract_markdown(result: dict) -> str:
    for key in ("markdown", "md", "markdownText", "documentMarkdown"):
        value = result.get(key)
        if isinstance(value, str):
            return value

    pages = result.get("layoutParsingResults")
    if isinstance(pages, list):
        parts: list[str] = []
        for page in pages:
            if not isinstance(page, dict):
                continue
            markdown = page.get("markdown")
            if isinstance(markdown, dict) and isinstance(markdown.get("text"), str):
                parts.append(markdown["text"])
        if parts:
            return "\n\n".join(parts)

    pages = result.get("pages")
    if isinstance(pages, list):
        parts = []
        for page in pages:
            if isinstance(page, dict):
                value = page.get("markdown") or page.get("md") or page.get("markdownText")
                if isinstance(value, str):
                    parts.append(value)
        return "\n\n".join(parts)
    return ""


def save_markdown_images(result: dict, output_dir: Path) -> list[Path]:
    pages = result.get("layoutParsingResults")
    if not isinstance(pages, list):
        return []
    image_dir = output_dir / "imgs"
    saved: list[Path] = []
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
            saved.append(target)
    return saved


def open_path(path: Path) -> None:
    if not path.exists():
        return
    if os.name == "nt":
        os.startfile(str(path))  # type: ignore[attr-defined]
    elif sys.platform == "darwin":
        subprocess.Popen(["open", str(path)])
    else:
        subprocess.Popen(["xdg-open", str(path)])


class PaddleOCRVLGui:
    def __init__(self, root: tk.Tk, args: argparse.Namespace) -> None:
        self.root = root
        self.args = args
        self.input_path = tk.StringVar(value=args.input or "")
        self.output_dir = tk.StringVar(value=args.output_dir or str(DEFAULT_OUTPUT_ROOT))
        self.endpoint = tk.StringVar(value=args.url or "http://localhost:8080/layout-parsing")
        self.timeout = tk.IntVar(value=args.timeout)
        self.prettify_markdown = tk.BooleanVar(value=True)
        self.visualize = tk.BooleanVar(value=False)
        self.restructure_pages = tk.BooleanVar(value=False)
        self.source_name = tk.StringVar(value="")
        self.unit = tk.StringVar(value="")
        self.tags = tk.StringVar(value="高中数学,高考真题")
        self.subject = tk.StringVar(value="math")
        self.grade = tk.StringVar(value="高中")
        self.status = tk.StringVar(value="published")
        self.use_lmstudio = tk.BooleanVar(value=False)
        self.ai_base_url = tk.StringVar(value=os.environ.get("OCRTOOL_AI_API_BASE", os.environ.get("ATELIER_AI_API_BASE", "http://localhost:9888")))
        self.ai_model = tk.StringVar(value=os.environ.get("OCRTOOL_AI_MODEL", os.environ.get("ATELIER_AI_MODEL_DEFAULT", "qwen/qwen3.5-9b")))
        self.ai_api_key = tk.StringVar(value=os.environ.get("OCRTOOL_AI_API_KEY", os.environ.get("ATELIER_AI_API_KEY", "")))
        self.status_text = tk.StringVar(value="请选择 PDF 或图片，然后点击“开始解析”。")

        self.log_queue: queue.Queue[tuple[str, str]] = queue.Queue()
        self.worker: threading.Thread | None = None
        self.image_paths: list[Path] = []
        self.preview_photo: ImageTk.PhotoImage | None = None
        self.last_json_path: Path | None = None
        self.last_md_path: Path | None = None

        self.root.title("PaddleOCR-VL 文档解析")
        self.root.geometry("1180x780")
        self.root.minsize(980, 680)
        self.build_ui()
        self.root.after(120, self.drain_log_queue)
        self.input_path.trace_add("write", lambda *_args: self.autofill_output_dir())

    def build_ui(self) -> None:
        wrapper = ttk.Frame(self.root, padding=12)
        wrapper.pack(fill=BOTH, expand=True)
        wrapper.grid_columnconfigure(0, weight=1)
        wrapper.grid_rowconfigure(2, weight=1)

        header = ttk.Frame(wrapper)
        header.grid(row=0, column=0, sticky="ew")
        ttk.Label(header, text="PaddleOCR-VL 高质量文档 OCR", font=("", 16, "bold")).pack(side=LEFT)
        ttk.Label(header, textvariable=self.status_text).pack(side=LEFT, padx=(18, 0))

        form = ttk.LabelFrame(wrapper, text="1. 文件、输出和服务", padding=10)
        form.grid(row=1, column=0, sticky="ew", pady=(10, 8))
        form.grid_columnconfigure(1, weight=1)
        form.grid_columnconfigure(3, weight=1)

        ttk.Label(form, text="输入文件").grid(row=0, column=0, sticky="w", padx=(0, 8), pady=4)
        ttk.Entry(form, textvariable=self.input_path).grid(row=0, column=1, columnspan=3, sticky="ew", pady=4)
        ttk.Button(form, text="选择 PDF/图片...", command=self.choose_input).grid(row=0, column=4, sticky="ew", padx=(8, 0), pady=4)

        ttk.Label(form, text="输出目录").grid(row=1, column=0, sticky="w", padx=(0, 8), pady=4)
        ttk.Entry(form, textvariable=self.output_dir).grid(row=1, column=1, columnspan=3, sticky="ew", pady=4)
        ttk.Button(form, text="选择目录...", command=self.choose_output_dir).grid(row=1, column=4, sticky="ew", padx=(8, 0), pady=4)

        ttk.Label(form, text="服务地址").grid(row=2, column=0, sticky="w", padx=(0, 8), pady=4)
        ttk.Entry(form, textvariable=self.endpoint).grid(row=2, column=1, sticky="ew", pady=4)
        ttk.Label(form, text="超时秒数").grid(row=2, column=2, sticky="w", padx=(12, 8), pady=4)
        ttk.Entry(form, textvariable=self.timeout, width=10).grid(row=2, column=3, sticky="w", pady=4)

        checks = ttk.Frame(form)
        checks.grid(row=3, column=1, columnspan=4, sticky="w", pady=(4, 0))
        ttk.Checkbutton(checks, text="美化 Markdown", variable=self.prettify_markdown).pack(side=LEFT)
        ttk.Checkbutton(checks, text="返回可视化结果", variable=self.visualize).pack(side=LEFT, padx=(16, 0))
        ttk.Checkbutton(checks, text="重排页面", variable=self.restructure_pages).pack(side=LEFT, padx=(16, 0))

        package = ttk.LabelFrame(form, text="2. 上传包设置", padding=8)
        package.grid(row=4, column=0, columnspan=5, sticky="ew", pady=(10, 0))
        package.grid_columnconfigure(1, weight=1)
        package.grid_columnconfigure(3, weight=1)
        ttk.Label(package, text="资料名").grid(row=0, column=0, sticky="w", padx=(0, 8), pady=3)
        ttk.Entry(package, textvariable=self.source_name).grid(row=0, column=1, sticky="ew", pady=3)
        ttk.Label(package, text="单元").grid(row=0, column=2, sticky="w", padx=(12, 8), pady=3)
        ttk.Entry(package, textvariable=self.unit).grid(row=0, column=3, sticky="ew", pady=3)
        ttk.Label(package, text="标签").grid(row=1, column=0, sticky="w", padx=(0, 8), pady=3)
        ttk.Entry(package, textvariable=self.tags).grid(row=1, column=1, sticky="ew", pady=3)
        ttk.Label(package, text="年级").grid(row=1, column=2, sticky="w", padx=(12, 8), pady=3)
        ttk.Entry(package, textvariable=self.grade, width=12).grid(row=1, column=3, sticky="w", pady=3)
        ai_row = ttk.Frame(package)
        ai_row.grid(row=2, column=0, columnspan=4, sticky="ew", pady=(5, 0))
        ttk.Checkbutton(ai_row, text="勾选后：点击下方按钮时用 LM Studio/Qwen9B 逐题整理和打标签", variable=self.use_lmstudio).pack(side=LEFT)
        ttk.Label(ai_row, text="Base URL").pack(side=LEFT, padx=(14, 5))
        ttk.Entry(ai_row, textvariable=self.ai_base_url, width=24).pack(side=LEFT)
        ttk.Label(ai_row, text="Model").pack(side=LEFT, padx=(10, 5))
        ttk.Entry(ai_row, textvariable=self.ai_model, width=22).pack(side=LEFT)
        ttk.Label(ai_row, text="Key").pack(side=LEFT, padx=(10, 5))
        ttk.Entry(ai_row, textvariable=self.ai_api_key, show="*", width=22).pack(side=LEFT)

        actions = ttk.Frame(form)
        actions.grid(row=5, column=0, columnspan=5, sticky="ew", pady=(10, 0))
        self.health_button = ttk.Button(actions, text="检查服务", command=self.check_health)
        self.health_button.pack(side=LEFT)
        self.start_service_button = ttk.Button(actions, text="启动 Docker 服务", command=self.start_service)
        self.start_service_button.pack(side=LEFT, padx=(8, 0))
        self.stop_service_button = ttk.Button(actions, text="停止 Docker 服务", command=self.stop_service)
        self.stop_service_button.pack(side=LEFT, padx=(8, 0))
        self.parse_button = ttk.Button(actions, text="开始解析", command=self.start_parse)
        self.parse_button.pack(side=LEFT, padx=(18, 0))
        self.package_button = ttk.Button(actions, text="整理/打标签并生成上传ZIP", command=self.start_package)
        self.package_button.pack(side=LEFT, padx=(8, 0))
        ttk.Button(actions, text="打开输出目录", command=self.open_output_dir).pack(side=LEFT, padx=(8, 0))
        ttk.Button(actions, text="打开 Markdown", command=self.open_markdown).pack(side=LEFT, padx=(8, 0))

        main = ttk.PanedWindow(wrapper, orient="horizontal")
        main.grid(row=2, column=0, sticky="nsew")

        left = ttk.Frame(main, padding=(0, 0, 8, 0))
        left.grid_rowconfigure(1, weight=1)
        left.grid_columnconfigure(0, weight=1)
        main.add(left, weight=3)
        ttk.Label(left, text="Markdown 预览").grid(row=0, column=0, sticky="w")
        self.markdown_text = scrolledtext.ScrolledText(left, wrap="word", state="disabled")
        self.markdown_text.grid(row=1, column=0, sticky="nsew", pady=(6, 0))

        right = ttk.Frame(main, padding=(8, 0, 0, 0))
        right.grid_rowconfigure(1, weight=1)
        right.grid_rowconfigure(3, weight=2)
        right.grid_columnconfigure(0, weight=1)
        main.add(right, weight=2)
        ttk.Label(right, text="导出图片").grid(row=0, column=0, sticky="w")
        self.image_list = tk.Listbox(right, height=10)
        self.image_list.grid(row=1, column=0, sticky="nsew", pady=(6, 8))
        self.image_list.bind("<<ListboxSelect>>", self.on_select_image)
        image_actions = ttk.Frame(right)
        image_actions.grid(row=2, column=0, sticky="ew")
        ttk.Button(image_actions, text="打开图片", command=self.open_selected_image).pack(side=LEFT)
        ttk.Button(image_actions, text="打开图片文件夹", command=self.open_images_dir).pack(side=LEFT, padx=(8, 0))
        self.preview_canvas = tk.Canvas(right, background="#f8fafc", height=260)
        self.preview_canvas.grid(row=3, column=0, sticky="nsew", pady=(8, 0))

        log_box = ttk.LabelFrame(wrapper, text="运行日志", padding=8)
        log_box.grid(row=3, column=0, sticky="ew", pady=(8, 0))
        log_box.grid_columnconfigure(0, weight=1)
        self.log_text = scrolledtext.ScrolledText(log_box, height=7, wrap="word", state="disabled")
        self.log_text.grid(row=0, column=0, sticky="ew")

    def choose_input(self) -> None:
        selected = filedialog.askopenfilename(
            title="选择 PDF 或图片",
            initialdir="D:/BaiduNetdiskDownload",
            filetypes=[
                ("PDF/图片", "*.pdf *.png *.jpg *.jpeg *.webp *.bmp *.tif *.tiff"),
                ("所有文件", "*.*"),
            ],
        )
        if selected:
            self.input_path.set(selected)

    def choose_output_dir(self) -> None:
        selected = filedialog.askdirectory(title="选择输出目录", initialdir=str(DEFAULT_OUTPUT_ROOT.parent))
        if selected:
            self.output_dir.set(selected)

    def autofill_output_dir(self) -> None:
        if not self.input_path.get():
            return
        if not self.source_name.get():
            self.source_name.set(Path(self.input_path.get()).stem)
        current = Path(self.output_dir.get() or "")
        if current != DEFAULT_OUTPUT_ROOT and current.exists():
            return
        stem = safe_stem(Path(self.input_path.get()).stem)
        self.output_dir.set(str(DEFAULT_OUTPUT_ROOT / stem))

    def set_running(self, running: bool) -> None:
        state = "disabled" if running else "normal"
        self.parse_button.configure(state=state)
        self.package_button.configure(state=state)
        self.health_button.configure(state=state)
        self.start_service_button.configure(state=state)
        self.stop_service_button.configure(state=state)

    def docker_env(self) -> dict[str, str]:
        env = os.environ.copy()
        if DOCKER_BIN.exists():
            env["PATH"] = f"{DOCKER_BIN};{env.get('PATH', '')}"
        env["DOCKER_CONFIG"] = str(DOCKER_DIR / ".docker-config")
        Path(env["DOCKER_CONFIG"]).mkdir(parents=True, exist_ok=True)
        return env

    def run_subprocess_task(self, title: str, command: list[str], cwd: Path) -> None:
        if self.worker and self.worker.is_alive():
            messagebox.showinfo("正在运行", "当前已有任务在运行，请稍等。")
            return
        self.set_running(True)
        self.status_text.set(title)
        self.worker = threading.Thread(target=self.subprocess_worker, args=(command, cwd), daemon=True)
        self.worker.start()

    def subprocess_worker(self, command: list[str], cwd: Path) -> None:
        try:
            self.log("RUN", " ".join(command))
            process = subprocess.Popen(
                command,
                cwd=str(cwd),
                env=self.docker_env(),
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            assert process.stdout is not None
            for line in process.stdout:
                self.log("DOCKER", line.rstrip())
            code = process.wait()
            if code:
                self.log("ERROR", f"命令失败，退出码 {code}")
                self.root.after(0, lambda: self.status_text.set("Docker 命令失败，请看日志。"))
            else:
                self.log("OK", "命令完成")
                self.root.after(0, lambda: self.status_text.set("Docker 命令完成。"))
        except Exception as exc:
            self.log("ERROR", str(exc))
            self.root.after(0, lambda: self.status_text.set("任务失败，请看日志。"))
        finally:
            self.root.after(0, lambda: self.set_running(False))

    def check_health(self) -> None:
        if self.worker and self.worker.is_alive():
            return
        self.set_running(True)
        self.worker = threading.Thread(target=self.health_worker, daemon=True)
        self.worker.start()

    def health_worker(self) -> None:
        try:
            health_url = self.endpoint.get().replace("/layout-parsing", "/health")
            response = requests.get(health_url, timeout=8)
            response.raise_for_status()
            self.log("HEALTH", response.text)
            self.root.after(0, lambda: self.status_text.set("服务健康，可以解析。"))
        except Exception as exc:
            self.log("ERROR", f"服务不可用：{exc}")
            self.root.after(0, lambda: self.status_text.set("服务不可用，请先启动 Docker 服务。"))
        finally:
            self.root.after(0, lambda: self.set_running(False))

    def start_service(self) -> None:
        self.run_subprocess_task("正在启动 Docker 服务...", ["docker", "compose", "up", "-d"], DOCKER_DIR)

    def stop_service(self) -> None:
        self.run_subprocess_task("正在停止 Docker 服务...", ["docker", "compose", "down"], DOCKER_DIR)

    def start_parse(self) -> None:
        if self.worker and self.worker.is_alive():
            return
        input_path = Path(self.input_path.get()).expanduser()
        if not input_path.exists():
            messagebox.showerror("缺少输入", "请先选择存在的 PDF 或图片文件。")
            return
        if input_path.suffix.lower() not in IMAGE_SUFFIXES | {".pdf"}:
            messagebox.showerror("文件类型不支持", "请选择 PDF 或常见图片文件。")
            return
        self.set_running(True)
        self.clear_outputs()
        self.status_text.set("正在解析，PDF 页数较多时请耐心等待...")
        self.worker = threading.Thread(target=self.parse_worker, args=(input_path,), daemon=True)
        self.worker.start()

    def find_markdown_for_package(self) -> Path | None:
        if self.last_md_path and self.last_md_path.exists():
            return self.last_md_path
        output_dir = Path(self.output_dir.get())
        candidates = sorted(output_dir.glob("*.md"), key=lambda path: path.stat().st_mtime, reverse=True)
        return candidates[0] if candidates else None

    def start_package(self) -> None:
        if self.worker and self.worker.is_alive():
            return
        md_path = self.find_markdown_for_package()
        if not md_path:
            messagebox.showerror("缺少 Markdown", "请先完成 OCR 解析，或确认输出目录里已有 .md 文件。")
            return
        if self.use_lmstudio.get() and not self.ai_api_key.get().strip():
            messagebox.showerror("缺少 API Key", "启用 LM Studio/Qwen9B 整理时需要填写 API Key。")
            return
        self.set_running(True)
        if self.use_lmstudio.get():
            self.status_text.set("正在调用 Qwen9B 整理/打标签并生成上传 ZIP...")
        else:
            self.status_text.set("正在按规则整理并生成上传 ZIP...")
        self.worker = threading.Thread(target=self.package_worker, args=(md_path,), daemon=True)
        self.worker.start()

    def package_worker(self, md_path: Path) -> None:
        try:
            base_dir = Path(self.output_dir.get()).resolve()
            package_dir = base_dir / "upload_package"
            zip_output = base_dir / "upload_package.zip"
            command = [
                sys.executable,
                str(APP_DIR / "markdown_to_package.py"),
                str(md_path),
                "--package-dir",
                str(package_dir),
                "--zip-output",
                str(zip_output),
                "--source-name",
                self.source_name.get().strip() or md_path.stem,
                "--unit",
                self.unit.get().strip(),
                "--tags",
                self.tags.get().strip(),
                "--subject",
                self.subject.get().strip() or "math",
                "--grade",
                self.grade.get().strip() or "高中",
                "--status",
                self.status.get().strip() or "published",
                "--clean",
            ]
            env = os.environ.copy()
            if self.use_lmstudio.get():
                command.extend([
                    "--use-ai",
                    "--ai-base-url",
                    self.ai_base_url.get().strip(),
                    "--ai-model",
                    self.ai_model.get().strip(),
                ])
                env["OCRTOOL_AI_API_KEY"] = self.ai_api_key.get().strip()

            self.log("RUN", " ".join(part if "sk-" not in part else "***" for part in command))
            process = subprocess.Popen(
                command,
                cwd=str(APP_DIR),
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            assert process.stdout is not None
            for line in process.stdout:
                self.log("PACKAGE", line.rstrip())
            code = process.wait()
            if code:
                raise RuntimeError(f"生成上传包失败，退出码 {code}")
            self.log("OK", f"上传包：{package_dir}")
            self.log("OK", f"压缩包：{zip_output}")
            self.root.after(0, lambda: self.status_text.set("上传压缩包已生成。"))
            self.root.after(0, lambda: messagebox.showinfo("完成", f"上传压缩包已生成：\n{zip_output}"))
        except Exception as exc:
            self.log("ERROR", str(exc))
            self.root.after(0, lambda: self.status_text.set("生成上传包失败，请看日志。"))
            self.root.after(0, lambda: messagebox.showerror("生成失败", str(exc)))
        finally:
            self.root.after(0, lambda: self.set_running(False))

    def parse_worker(self, input_path: Path) -> None:
        try:
            output_dir = Path(self.output_dir.get()).resolve()
            output_dir.mkdir(parents=True, exist_ok=True)
            self.log("OCR", f"读取文件：{input_path}")
            encoded = base64.b64encode(input_path.read_bytes()).decode("ascii")
            payload = {
                "file": encoded,
                "fileType": infer_file_type(input_path),
                "prettifyMarkdown": bool(self.prettify_markdown.get()),
                "visualize": bool(self.visualize.get()),
                "restructurePages": bool(self.restructure_pages.get()),
                "outputFormats": [],
            }
            response = requests.post(self.endpoint.get(), json=payload, timeout=int(self.timeout.get()))
            response.raise_for_status()
            data = response.json()
            if data.get("errorCode") not in (0, None):
                raise RuntimeError(f"{data.get('errorCode')}: {data.get('errorMsg')}")

            json_path = output_dir / f"{input_path.stem}_response.json"
            json_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            self.last_json_path = json_path

            result = data.get("result") if isinstance(data, dict) else None
            markdown_text = extract_markdown(result) if isinstance(result, dict) else ""
            md_path = output_dir / f"{input_path.stem}.md"
            if markdown_text:
                md_path.write_text(markdown_text, encoding="utf-8")
                self.last_md_path = md_path
            image_paths = save_markdown_images(result, output_dir) if isinstance(result, dict) else []
            self.log("OK", f"JSON：{json_path}")
            if markdown_text:
                self.log("OK", f"Markdown：{md_path}")
            self.log("OK", f"图片：{len(image_paths)} 张")
            self.root.after(0, lambda: self.show_result(markdown_text, image_paths))
            self.root.after(0, lambda: self.status_text.set(f"解析完成：图片 {len(image_paths)} 张。"))
        except Exception as exc:
            self.log("ERROR", str(exc))
            self.root.after(0, lambda: self.status_text.set("解析失败，请看日志。"))
            self.root.after(0, lambda: messagebox.showerror("解析失败", str(exc)))
        finally:
            self.root.after(0, lambda: self.set_running(False))

    def clear_outputs(self) -> None:
        self.markdown_text.configure(state="normal")
        self.markdown_text.delete("1.0", END)
        self.markdown_text.configure(state="disabled")
        self.image_list.delete(0, END)
        self.preview_canvas.delete("all")
        self.image_paths = []
        self.preview_photo = None

    def show_result(self, markdown_text: str, image_paths: list[Path]) -> None:
        self.markdown_text.configure(state="normal")
        self.markdown_text.delete("1.0", END)
        self.markdown_text.insert("1.0", markdown_text or "没有解析出 Markdown 文本，请查看 JSON。")
        self.markdown_text.configure(state="disabled")

        self.image_paths = image_paths
        self.image_list.delete(0, END)
        for path in image_paths:
            self.image_list.insert(END, path.name)
        if image_paths:
            self.image_list.selection_set(0)
            self.show_image_preview(image_paths[0])

    def on_select_image(self, _event=None) -> None:
        selection = self.image_list.curselection()
        if not selection:
            return
        index = int(selection[0])
        if 0 <= index < len(self.image_paths):
            self.show_image_preview(self.image_paths[index])

    def show_image_preview(self, path: Path) -> None:
        self.preview_canvas.delete("all")
        try:
            image = Image.open(path).convert("RGB")
            canvas_w = max(260, self.preview_canvas.winfo_width() or 360)
            canvas_h = max(220, self.preview_canvas.winfo_height() or 280)
            scale = min(canvas_w / image.width, canvas_h / image.height, 1.0)
            preview = image.resize((max(1, int(image.width * scale)), max(1, int(image.height * scale))))
            self.preview_photo = ImageTk.PhotoImage(preview)
            self.preview_canvas.create_image(8, 8, anchor="nw", image=self.preview_photo)
            self.preview_canvas.create_text(8, preview.height + 18, anchor="nw", text=path.name, fill="#334155")
        except Exception as exc:
            self.preview_canvas.create_text(10, 10, anchor="nw", text=f"无法预览：{exc}", fill="#ef4444")

    def open_output_dir(self) -> None:
        open_path(Path(self.output_dir.get()))

    def open_images_dir(self) -> None:
        open_path(Path(self.output_dir.get()) / "imgs")

    def open_markdown(self) -> None:
        if self.last_md_path and self.last_md_path.exists():
            open_path(self.last_md_path)
            return
        candidates = sorted(Path(self.output_dir.get()).glob("*.md"))
        if candidates:
            open_path(candidates[0])

    def open_selected_image(self) -> None:
        selection = self.image_list.curselection()
        if not selection:
            return
        index = int(selection[0])
        if 0 <= index < len(self.image_paths):
            open_path(self.image_paths[index])

    def log(self, tag: str, text: str) -> None:
        self.log_queue.put((tag, text))

    def drain_log_queue(self) -> None:
        try:
            while True:
                tag, text = self.log_queue.get_nowait()
                self.log_text.configure(state="normal")
                self.log_text.insert(END, f"[{tag}] {text}\n")
                self.log_text.see(END)
                self.log_text.configure(state="disabled")
        except queue.Empty:
            pass
        self.root.after(120, self.drain_log_queue)


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="PaddleOCR-VL Docker GUI")
    parser.add_argument("--input", default="", help="Initial PDF/image path")
    parser.add_argument("--output-dir", default="", help="Initial output directory")
    parser.add_argument("--url", default="http://localhost:8080/layout-parsing", help="PaddleOCR-VL API endpoint")
    parser.add_argument("--timeout", type=int, default=1800, help="Request timeout seconds")
    return parser


def main() -> int:
    args = build_arg_parser().parse_args()
    root = tk.Tk()
    PaddleOCRVLGui(root, args)
    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
