#!/usr/bin/env python3
"""Install rebinder's tools into tools/ (~2.7 GB). Works on Windows, Linux and macOS.

  python install.py               Python environment, GLM-OCR + layout models, llama.cpp
  python install.py --epubcheck   also epubcheck (optional EPUB validator, needs Java)

Safe to re-run: finished steps are skipped.
"""
import argparse
import ctypes.util
import os
import platform
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
TOOLS = ROOT / "tools"
VENV = TOOLS / "venv"
PY = VENV / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
LLAMA_BUILD = "b12966"
EPUBCHECK = "5.2.1"


def step(msg):
    print(f"\n== {msg}", flush=True)


def run(*cmd):
    shown = cmd[:cmd.index("-c")] if "-c" in cmd else cmd          # don't echo inline scripts
    print("  $", " ".join(str(c) for c in shown), flush=True)
    if subprocess.call([str(c) for c in cmd]) != 0:
        sys.exit(f"Failed: {cmd[0]}")


def download(url: str, dest: Path):
    print(f"  {url}", flush=True)
    with urllib.request.urlopen(url) as r, open(dest, "wb") as f:
        total, done = int(r.headers.get("Content-Length") or 0), 0
        while chunk := r.read(1 << 20):
            f.write(chunk)
            done += len(chunk)
            if total:
                print(f"\r  {done >> 20} / {total >> 20} MB", end="", flush=True)
    print()


def unpack(archive: Path, dest: Path):
    if archive.suffix == ".zip":
        with zipfile.ZipFile(archive) as z:
            z.extractall(dest)
    else:
        with tarfile.open(archive) as t:
            t.extractall(dest, filter="tar" if sys.version_info >= (3, 12) else None)


def python_env():
    step("Python environment (torch CPU, glmocr, pymupdf)")
    uv = shutil.which("uv")
    if not PY.exists():
        if uv:
            run(uv, "venv", VENV, "--python", "3.12")
        else:
            if not (3, 10) <= sys.version_info[:2] <= (3, 13):
                print(f"  warning: Python {platform.python_version()} may lack torch wheels; 3.12 is tested. "
                      "Installing uv (https://docs.astral.sh/uv/) avoids this.")
            run(sys.executable, "-m", "venv", VENV)
    pip = [uv, "pip", "install", "--python", PY] if uv else [PY, "-m", "pip", "install"]
    if platform.system() != "Darwin":     # CPU-only torch; the default Linux wheel pulls in ~2.5 GB of CUDA
        run(*pip, "torch", "--index-url", "https://download.pytorch.org/whl/cpu")
    run(*pip, "glmocr[selfhosted]", "pymupdf")


def models():
    step("Models: GLM-OCR (1.4 GB) and PP-DocLayoutV3 (130 MB)")
    code = (
        "from huggingface_hub import hf_hub_download, snapshot_download\n"
        f"for f in ('GLM-OCR-Q8_0.gguf', 'mmproj-GLM-OCR-Q8_0.gguf'):\n"
        f"    hf_hub_download('ggml-org/GLM-OCR-GGUF', f, local_dir={str(TOOLS / 'models' / 'glm-ocr')!r})\n"
        f"snapshot_download('PaddlePaddle/PP-DocLayoutV3_safetensors', local_dir={str(TOOLS / 'models' / 'pp-doclayoutv3')!r})\n")
    run(PY, "-c", code)


def llama_cpp():
    step(f"llama.cpp {LLAMA_BUILD} (runs GLM-OCR on the GPU)")
    dest = TOOLS / "llama.cpp"
    exe = "llama-server.exe" if os.name == "nt" else "llama-server"
    if (dest / exe).exists():
        print("  already installed")
        return
    arch = "arm64" if platform.machine().lower() in ("arm64", "aarch64") else "x64"
    name = {"Windows": f"win-vulkan-{arch}.zip",          # Vulkan: AMD, NVIDIA and Intel GPUs
            "Linux": f"ubuntu-vulkan-{arch}.tar.gz",
            "Darwin": f"macos-{arch}.tar.gz"}.get(platform.system())  # Metal
    if not name:
        sys.exit(f"No llama.cpp build for {platform.system()}; build llama-server yourself into {dest}")
    url = f"https://github.com/ggml-org/llama.cpp/releases/download/{LLAMA_BUILD}/llama-{LLAMA_BUILD}-bin-{name}"
    with tempfile.TemporaryDirectory() as tmp:
        archive = Path(tmp) / name
        download(url, archive)
        unpack(archive, Path(tmp) / "x")
        found = next((Path(tmp) / "x").rglob(exe))            # archives differ in their top folder
        shutil.rmtree(dest, ignore_errors=True)
        shutil.copytree(found.parent, dest, symlinks=True)
    if platform.system() == "Linux" and not ctypes.util.find_library("vulkan"):
        print("  warning: no Vulkan loader found; install your GPU's Vulkan driver (e.g. mesa-vulkan-drivers)")


def epubcheck():
    step(f"epubcheck {EPUBCHECK} (optional EPUB validator)")
    if (TOOLS / f"epubcheck-{EPUBCHECK}" / "epubcheck.jar").exists():
        print("  already installed")
    else:
        with tempfile.TemporaryDirectory() as tmp:
            archive = Path(tmp) / "epubcheck.zip"
            download(f"https://github.com/w3c/epubcheck/releases/download/v{EPUBCHECK}/epubcheck-{EPUBCHECK}.zip",
                     archive)
            unpack(archive, TOOLS)
    if not shutil.which("java"):
        print("  note: epubcheck needs Java, which was not found")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--epubcheck", action="store_true", help="also install epubcheck (needs Java)")
    args = ap.parse_args()
    TOOLS.mkdir(exist_ok=True)
    python_env()
    models()
    llama_cpp()
    if args.epubcheck:
        epubcheck()
    print("\nReady. Try:  python rebinder.py book.pdf")


if __name__ == "__main__":
    main()
