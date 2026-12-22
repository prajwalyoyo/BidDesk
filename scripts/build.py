"""Build the AWS Lambda and AgentCore CodeZip artifacts without Docker.

Usage:
    python scripts/build.py            # build dist/agent-runtime.zip and dist/backend.zip
    python scripts/build.py agent      # only the AgentCore package
    python scripts/build.py backend    # only the Lambda package

Dependencies are downloaded for Linux ARM64 (aarch64-manylinux) because both
AgentCore CodeZip runtimes and the CDK Lambdas in this project use ARM64.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DIST = ROOT / "dist"
IGNORE = shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo", ".DS_Store", "*.log")
PLATFORM = "aarch64-manylinux2014"
PYTHON_VERSION = "3.12"
MAX_ZIPPED = 250 * 1024 * 1024
MAX_UNZIPPED = 750 * 1024 * 1024


def _run(cmd: list[str], cwd: Path = ROOT) -> None:
    print("$", " ".join(cmd))
    subprocess.run(cmd, cwd=str(cwd), check=True)


def _uv() -> str:
    exe = shutil.which("uv")
    if not exe:
        raise SystemExit(
            "uv is required to build Linux ARM64 ZIP artifacts. Install it from https://docs.astral.sh/uv/ and retry."
        )
    return exe


def _install(target: Path, requirements: Path) -> None:
    _run(
        [
            _uv(),
            "pip",
            "install",
            "--python-platform",
            PLATFORM,
            "--python-version",
            PYTHON_VERSION,
            "--target",
            str(target),
            "--only-binary=:all:",
            "--quiet",
            "-r",
            str(requirements),
        ]
    )


def _copy(src: Path, dst: Path) -> None:
    if src.is_dir():
        shutil.copytree(src, dst, ignore=IGNORE, dirs_exist_ok=True)
    else:
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)


def _write_zip(source_dir: Path, target: Path) -> dict:
    """Create a ZIP with Unix permissions expected by the AgentCore Runtime."""
    target.parent.mkdir(parents=True, exist_ok=True)
    count = 0
    uncompressed = 0
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        for current, dirs, files in os.walk(source_dir):
            dirs[:] = sorted(d for d in dirs if d != "__pycache__")
            current_path = Path(current)
            rel_dir = current_path.relative_to(source_dir)
            if rel_dir != Path("."):
                info = zipfile.ZipInfo(rel_dir.as_posix().rstrip("/") + "/")
                info.create_system = 3
                info.external_attr = (0o40755 << 16) | 0x10
                archive.writestr(info, b"")
            for name in sorted(files):
                if name.endswith((".pyc", ".pyo")):
                    continue
                path = current_path / name
                arcname = (rel_dir / name).as_posix() if rel_dir != Path(".") else name
                data = path.read_bytes()
                info = zipfile.ZipInfo(arcname)
                info.create_system = 3
                info.compress_type = zipfile.ZIP_DEFLATED
                mode = 0o755 if (".so" in name or name.endswith(".sh")) else 0o644
                info.external_attr = (0o100000 | mode) << 16
                archive.writestr(info, data, compress_type=zipfile.ZIP_DEFLATED, compresslevel=6)
                count += 1
                uncompressed += len(data)
    zipped = target.stat().st_size
    if zipped > MAX_ZIPPED:
        raise SystemExit(f"{target.name} is {zipped / 1e6:.1f} MB zipped; limit is 250 MB. Trim dependencies.")
    return {
        "file": target.name,
        "sha256": hashlib.sha256(target.read_bytes()).hexdigest(),
        "bytesZipped": zipped,
        "bytesUnzipped": uncompressed,
        "files": count,
        "builtAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "platform": PLATFORM,
        "python": PYTHON_VERSION,
    }


def build_agent() -> dict:
    DIST.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="biddesk-agent-") as td:
        staging = Path(td) / "pkg"
        staging.mkdir()
        _install(staging, ROOT / "agents" / "requirements.txt")
        _copy(ROOT / "agents" / "main.py", staging / "main.py")
        _copy(ROOT / "agents" / "biddesk_agents", staging / "biddesk_agents")
        _copy(ROOT / "biddesk_core", staging / "biddesk_core")
        for forbidden in ("Dockerfile", ".dockerignore"):
            if (staging / forbidden).exists():
                (staging / forbidden).unlink()
        manifest = _write_zip(staging, DIST / "agent-runtime.zip")
    manifest["entryPoint"] = ["main.py"]
    manifest["runtime"] = "PYTHON_3_12"
    (DIST / "agent-runtime.manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    print(f"AgentCore CodeZip: dist/agent-runtime.zip ({manifest['bytesZipped'] / 1e6:.1f} MB, {manifest['files']} files)")
    return manifest


def build_backend() -> dict:
    DIST.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="biddesk-backend-") as td:
        staging = Path(td) / "pkg"
        staging.mkdir()
        _install(staging, ROOT / "backend" / "requirements-lambda.txt")
        backend_dst = staging / "backend"
        backend_dst.mkdir()
        for item in (ROOT / "backend").iterdir():
            if item.name in ("__pycache__", "local.py") or item.suffix == ".pyc":
                continue
            if item.is_file():
                _copy(item, backend_dst / item.name)
        _copy(ROOT / "biddesk_core", staging / "biddesk_core")
        manifest = _write_zip(staging, DIST / "backend.zip")
    manifest["handlers"] = [
        "backend.api.handler",
        "backend.stream.handler",
        "backend.workers.plan",
        "backend.workers.prepare_round",
        "backend.workers.invoke_buyer",
        "backend.workers.check_buyer",
        "backend.workers.invoke_supplier",
        "backend.workers.check_supplier",
        "backend.workers.summarize",
        "backend.workers.fail_run",
    ]
    (DIST / "backend.manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    print(f"Lambda ZIP: dist/backend.zip ({manifest['bytesZipped'] / 1e6:.1f} MB, {manifest['files']} files)")
    return manifest


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("target", nargs="?", default="all", choices=["all", "agent", "backend"])
    args = parser.parse_args()
    if args.target in ("all", "agent"):
        build_agent()
    if args.target in ("all", "backend"):
        build_backend()


if __name__ == "__main__":
    try:
        main()
    except subprocess.CalledProcessError as exc:
        print(f"Build command failed with exit code {exc.returncode}", file=sys.stderr)
        sys.exit(exc.returncode)
