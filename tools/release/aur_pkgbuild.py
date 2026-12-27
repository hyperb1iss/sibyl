from __future__ import annotations

import argparse
import re
import sys
import tomllib
from collections.abc import Iterable
from pathlib import Path

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from tools.release.homebrew_formula import (
    ROOT,
    PackageArtifact,
    fetch_package_artifact,
    pep440_version,
)

PACKAGES = ("sibyl-dev", "sibyl-core")
PYPROJECTS = (
    ROOT / "apps/cli/pyproject.toml",
    ROOT / "packages/python/sibyl-core/pyproject.toml",
)

#: What Arch calls each Python package the two projects need at runtime. Arch
#: follows no rule that always holds, so a new dependency is looked up on
#: archlinux.org and added here.
ARCH_PACKAGES = {
    "anyio": "python-anyio",
    "cryptography": "python-cryptography",
    "httpx": "python-httpx",
    "packaging": "python-packaging",
    "pydantic": "python-pydantic",
    "pydantic-settings": "python-pydantic-settings",
    "pyjwt": "python-pyjwt",
    "pyyaml": "python-yaml",
    "rich": "python-rich",
    "snowballstemmer": "python-snowballstemmer",
    "structlog": "python-structlog",
    "tomli-w": "python-tomli-w",
    "typer": "python-typer",
    "websockets": "python-websockets",
}
_REQUIREMENT_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")


def declared_requirements() -> list[str]:
    """Return the runtime requirements of the packages the PKGBUILD builds."""
    return [
        requirement
        for path in PYPROJECTS
        for requirement in tomllib.loads(path.read_text(encoding="utf-8"))["project"][
            "dependencies"
        ]
    ]


def arch_depends(requirements: Iterable[str]) -> list[str]:
    """Name the Arch package for each requirement, except the two built here."""
    names: set[str] = set()
    for requirement in requirements:
        match = _REQUIREMENT_NAME.match(requirement)
        if match is None:
            raise ValueError(f"cannot read a package name from {requirement!r}")
        names.add(re.sub(r"[-_.]+", "-", match.group()).lower())
    names.difference_update(PACKAGES)
    if unknown := sorted(names - ARCH_PACKAGES.keys()):
        raise ValueError(f"add the Arch package for {', '.join(unknown)} to ARCH_PACKAGES")
    return sorted(ARCH_PACKAGES[name] for name in names)


def render_pkgbuild(
    *,
    python_version: str,
    artifacts: dict[str, PackageArtifact],
) -> str:
    cli = artifacts["sibyl-dev"]
    core = artifacts["sibyl-core"]
    python_depends = "\n".join(f"    '{name}'" for name in arch_depends(declared_requirements()))

    return f"""# Maintainer: Stefanie Jane <stef@hyperbliss.tech>

pkgname=sibyl
pkgver={python_version}
pkgrel=1
pkgdesc="Cross-agent memory, tasks and messages for a whole team"
arch=('any')
url="https://github.com/hyperb1iss/sibyl"
license=('Apache-2.0')
provides=('sibyl-cli')
conflicts=('sibyl-cli')
depends=(
    'docker'
    'docker-compose'
    'python>=3.13'
{python_depends}
)
makedepends=(
    'python-build'
    'python-hatchling'
    'python-installer'
    'python-wheel'
)
source=(
    "sibyl-dev-${{pkgver}}.tar.gz::{cli.url}"
    "sibyl-core-${{pkgver}}.tar.gz::{core.url}"
)
sha256sums=(
    '{cli.sha256}'
    '{core.sha256}'
)

build() {{
    python -m build --wheel --no-isolation "sibyl_core-${{pkgver}}"
    python -m build --wheel --no-isolation "sibyl_dev-${{pkgver}}"
}}

package() {{
    python -m installer --destdir="${{pkgdir}}" "sibyl_core-${{pkgver}}"/dist/*.whl
    python -m installer --destdir="${{pkgdir}}" "sibyl_dev-${{pkgver}}"/dist/*.whl
    install -Dm644 "sibyl_dev-${{pkgver}}/README.md" "${{pkgdir}}/usr/share/doc/${{pkgname}}/README.md"
}}
"""


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Generate the AUR PKGBUILD for Sibyl.")
    parser.add_argument("--version", required=True, help="Release version, e.g. 1.0.0-rc.1")
    parser.add_argument("--output", required=True, type=Path, help="PKGBUILD path to write")
    args = parser.parse_args(argv)

    python_version = pep440_version(args.version)
    artifacts = {package: fetch_package_artifact(package, python_version) for package in PACKAGES}
    pkgbuild = render_pkgbuild(
        python_version=python_version,
        artifacts=artifacts,
    )

    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(pkgbuild, encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
