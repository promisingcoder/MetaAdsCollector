"""Package metadata, dependency-floor and source-archive regressions."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tarfile
from importlib.metadata import requires
from pathlib import Path

import pytest
from packaging.requirements import Requirement
from packaging.version import Version

try:
    import tomllib
except ImportError:  # Python 3.9 and 3.10
    import tomli as tomllib


def _floor(requirement):
    return next(spec.version for spec in requirement.specifier if spec.operator == ">=")


def test_build_and_dev_setuptools_floors_support_spdx_licenses():
    """The isolated and no-isolation builds must both accept the MIT expression."""
    source = Path(__file__).resolve().parents[1] / "pyproject.toml"
    config = tomllib.loads(source.read_text(encoding="utf-8"))
    for requirements in (config["build-system"]["requires"], config["project"]["optional-dependencies"]["dev"]):
        backend, = [req for req in map(Requirement, requirements) if req.name == "setuptools"]
        assert Version(_floor(backend)) >= Version("77.0.3")


def test_documented_core_dependency_matches_the_installable_package():
    source = Path(__file__).resolve().parents[1] / "docs" / "contributing.md"
    if source.is_file():
        documentation = source.read_text(encoding="utf-8")
    else:
        with tarfile.open(os.environ["METAADS_AUDIT_SDIST"]) as archive:
            member = next(item for item in archive.getmembers() if item.name.endswith("/docs/contributing.md"))
            documentation = archive.extractfile(member).read().decode("utf-8")
    dependencies = [Requirement(value) for value in requires("meta-ads-collector") or []]
    floors = [_floor(item) for item in dependencies if item.name.replace("_", "-") == "curl-cffi"]
    assert floors, "No curl-cffi requirement declared"
    assert sorted(re.findall(r"curl_cffi>=([0-9.]+)", documentation)) == sorted(floors)


def test_published_package_imports_with_its_declared_minimum_dependency():
    """A resolver-valid installation must at least import before contacting Meta.

    Set METAADS_AUDIT_MIN_PYTHON to the interpreter of a clean environment
    containing the candidate build and its exact declared curl-cffi minimum.
    The distribution CI job prepares this without using the checkout package.
    """
    dependencies = [Requirement(value) for value in requires("meta-ads-collector") or []]
    curl_requirements = [item for item in dependencies if item.name.replace("_", "-") == "curl-cffi"]
    assert curl_requirements, "No curl-cffi requirement declared"
    for item in curl_requirements:
        assert "0.7.0" not in item.specifier, "curl-cffi 0.7.0 cannot import RequestException"
    # The probed interpreter is the one scripts/check_distribution.py installs the pinned
    # minimum into, and it is the interpreter running this suite there, so marker.evaluate()
    # (which reads the running interpreter) selects the same requirement that was pinned.
    applicable = [item for item in curl_requirements if item.marker is None or item.marker.evaluate()]
    assert len(applicable) == 1, "Exactly one curl-cffi requirement must apply to this interpreter"
    floor = _floor(applicable[0])
    interpreter = os.environ.get("METAADS_AUDIT_MIN_PYTHON")
    if not interpreter:
        pytest.skip("Exact-floor installation is checked by the distribution CI job")
    assert Path(interpreter).is_file()
    probe = subprocess.run(
        [interpreter, "-I", "-c", "import importlib.metadata as m; "
         f"assert m.version('curl-cffi') == {floor!r}; "
         "from meta_ads_collector import MetaAdsCollector; "
         "print('Package import succeeded')"],
        capture_output=True, text=True, timeout=30, check=False,
    )
    assert probe.returncode == 0, probe.stderr


def test_published_sdist_includes_support_for_the_tests_it_ships(tmp_path):
    """Bundled tests must include their imported helpers and required fixtures."""
    artifact = os.environ.get("METAADS_AUDIT_SDIST")
    if not artifact:
        artifact = str(_build_isolated_sdist(tmp_path))
    with tarfile.open(artifact) as archive:
        names = {"/".join(name.split("/")[1:]) for name in archive.getnames()}
    required = {
        "tests/__init__.py", "tests/utils.py", "tests/conftest.py", "tests/audit_meta_samples.py",
        "tests/meta_full_sample.py", "tests/meta_forward_proxy.py", "tests/ci_network.py",
        "tests/meta_transport_diagnostics.py",
        "tests/test_all_meta_fields.py",
        "tests/test_live_proxy_transport.py", "scripts/check_distribution.py",
        "tests/README.md", ".github/workflows/ci.yml", ".github/workflows/publish.yml",
    }
    required.update(f"tests/{path.name}" for path in Path(__file__).parent.glob("test_*.py"))
    assert required <= names, f"Bundled tests are missing support files: {sorted(required - names)}"
    assert not any(
        "_local_audit/" in name or "metaads_audit_report" in name or "docs_decision_checklist" in name
        for name in names
    )


def _build_isolated_sdist(directory, root=None):
    """Build from a private snapshot so concurrent builds cannot share staging files."""
    root = root or Path(__file__).resolve().parents[1]
    source = directory / "source"
    source.mkdir(parents=True)
    ignored = shutil.ignore_patterns("__pycache__", "runtime", "test-results", ".private", "artifacts")
    for name in (
        "pyproject.toml", "MANIFEST.in", "README.md", "LICENSE", "CHANGELOG.md",
        "meta_ads_collector", "mcp", "tests", "scripts", "docs", ".github",
    ):
        original = root / name
        if original.is_dir():
            shutil.copytree(original, source / name, ignore=ignored)
        else:
            shutil.copy2(original, source / name)
    output = directory / "dist"
    built = subprocess.run(
        [os.sys.executable, "-m", "build", "--sdist", "--no-isolation", "--outdir", str(output)],
        cwd=source, capture_output=True, text=True, timeout=120, check=False,
    )
    assert built.returncode == 0, built.stdout + built.stderr
    return next(output.glob("*.tar.gz"))


def test_sdist_build_uses_private_staging_instead_of_mutating_checkout(tmp_path, monkeypatch):
    """Reproduce shared Windows staging conflicts by guarding the build's actual cwd."""
    root = Path(__file__).resolve().parents[1]
    if os.environ.get("METAADS_AUDIT_SDIST"):
        # The installed-wheel suite omits collector source. Reconstruct the actual
        # shipped input safely, then exercise the same real build and cwd guard.
        root = tmp_path / "archived-source"
        root.mkdir()
        with tarfile.open(os.environ["METAADS_AUDIT_SDIST"]) as archive:
            for item in archive.getmembers():
                if not item.isfile():
                    continue
                relative = Path(*Path(item.name).parts[1:])
                destination = (root / relative).resolve()
                assert root.resolve() in destination.parents, "Unsafe source archive member"
                destination.parent.mkdir(parents=True, exist_ok=True)
                destination.write_bytes(archive.extractfile(item).read())
    actual_run = subprocess.run
    working_directories = []

    def record_build(*args, **kwargs):
        working_directories.append(Path(kwargs["cwd"]).resolve())
        return actual_run(*args, **kwargs)

    monkeypatch.setattr(subprocess, "run", record_build)
    artifact = _build_isolated_sdist(tmp_path / "isolated-build", root)
    assert artifact.is_file()
    assert working_directories == [(tmp_path / "isolated-build/source").resolve()]
    assert root not in working_directories
    with tarfile.open(artifact) as archive:
        assert any(item.name.endswith("/.github/workflows/ci.yml") for item in archive.getmembers())
