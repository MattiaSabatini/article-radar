"""Prepare the launchers' virtual environment without running pip on every start."""
from __future__ import annotations

import hashlib
import importlib
import re
import subprocess
import sys
import sysconfig
from importlib.util import find_spec
from pathlib import Path

REQUIREMENTS = Path(__file__).with_name("requirements.txt")
STAMP = Path(sys.prefix) / ".article-radar-requirements"
CPU_INDEX = "https://download.pytorch.org/whl/cpu"

# Check known imports without loading torch, starting the tray or importing the app.
MODULES = {
    "flask": "flask", "arxiv": "arxiv", "numpy": "numpy",
    "scikit-learn": "sklearn", "torch": "torch", "sentence-transformers": "sentence_transformers",
    "huggingface-hub": "huggingface_hub", "pystray": "pystray",
}


def _direct_requirements(contents: bytes) -> dict[str, str]:
    """Pick out the app's plain package entries. pip handles the full file."""
    entries = {}
    for line in contents.decode("utf-8-sig").splitlines():
        spec = line.partition("#")[0].strip()
        name = re.split(r"[<>=!~\s]", spec, maxsplit=1)[0].lower().replace("_", "-")
        if name in MODULES and ";" not in spec:
            entries[name] = spec
    return entries


def _available(module: str) -> bool:
    spec = find_spec(module)
    return spec is not None and spec.origin is not None


def _signature(requirements: bytes) -> bytes:
    # Also notice an interpreter change or a package removed outside the launcher.
    site = Path(sysconfig.get_path("purelib"))
    packages = sorted(p.name for p in site.glob("*.dist-info"))
    digest = hashlib.sha256(requirements)
    digest.update(sys.implementation.cache_tag.encode())
    digest.update("\n".join(packages).encode())
    return digest.hexdigest().encode("ascii")


def _install(*args: str) -> None:
    subprocess.run([sys.executable, "-m", "pip", "install", *args], check=True)
    importlib.invalidate_caches()


def ensure_environment() -> None:
    if sys.prefix == sys.base_prefix:
        raise RuntimeError("Run Article Radar in its virtual environment using run.bat or run.sh.")
    requirements = REQUIREMENTS.read_bytes()
    try:
        previous = STAMP.read_bytes()
    except FileNotFoundError:
        previous = b""

    direct = _direct_requirements(requirements)
    missing = [package for package in direct if not _available(MODULES[package])]
    pip_ready = _available("pip")
    if pip_ready and not missing and previous == _signature(requirements):
        return

    # Never treat a failed or interrupted installation as complete.
    STAMP.unlink(missing_ok=True)
    if not pip_ready:
        subprocess.run([sys.executable, "-m", "ensurepip", "--upgrade"], check=True)
        importlib.invalidate_caches()

    print("Checking Article Radar dependencies...", flush=True)
    if sys.platform == "linux" and "torch" in direct:
        _install(direct["torch"], "--index-url", CPU_INDEX)
    _install("-r", str(REQUIREMENTS))

    # pip can report "already satisfied" when metadata survived a damaged package.
    for package in missing:
        if not _available(MODULES[package]):
            from importlib.metadata import version

            index = ["--index-url", CPU_INDEX] if sys.platform == "linux" and package == "torch" else []
            _install("--force-reinstall", "--no-deps", f"{package}=={version(package)}", *index)
    for package in direct:
        if not _available(MODULES[package]):
            raise RuntimeError(f"Could not load {package} after installation.")
    STAMP.write_bytes(_signature(requirements))


if __name__ == "__main__":
    try:
        ensure_environment()
    except (OSError, RuntimeError, subprocess.CalledProcessError, ImportError) as error:
        sys.exit(f"Environment setup failed. {error}")
