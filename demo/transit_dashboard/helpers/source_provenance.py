"""Verify recorded source bytes for completed, offline analyses.

An explicit archive is evidence about the original source, never an alternate
runtime or a way to resume an experiment with changed code. Data artifacts and
native cache identities must be verified by their existing strict checks.
"""
from __future__ import annotations

import hashlib
from pathlib import Path
import re


def _sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def verify_recorded_source(repo_root, original_path, expected_sha256, *, source_archive=None):
    """Verify one original Python source path against its exact recorded SHA-256.

    Current bytes must match unless ``source_archive`` is explicitly supplied.
    Only repository source paths are accepted; no data/native evidence fallback
    or import rewriting is performed. The return value distinguishes current
    source from an archived historical copy and identifies the verified bytes.
    """
    root = Path(repo_root).resolve()
    relative = Path(original_path)
    # New audits record the nested checkout. Older archives use its original paths.
    if relative.parts[:2] in (("METS-R_HPC", "models"), ("METS-R_HPC", "utils")):
        relative = relative.relative_to("METS-R_HPC")
    allowed = (Path("utils"), Path("models"), Path("demo/transit_dashboard"))
    if (relative.is_absolute() or ".." in relative.parts or relative.suffix != ".py"
            or not any(relative.is_relative_to(prefix) for prefix in allowed)):
        raise ValueError("Expected an original repository Python source path")
    if not isinstance(expected_sha256, str) or not re.fullmatch(r"[0-9a-f]{64}", expected_sha256):
        raise ValueError("Expected a recorded lowercase SHA-256 digest")

    if relative.parts[0] in ("models", "utils") and (root / "METS-R_HPC").is_dir():
        root = (root / "METS-R_HPC").resolve()
    locations = [("current", root)]
    if source_archive is not None:
        archive = Path(source_archive).resolve()
        if not archive.is_dir():
            raise ValueError("Source archive directory is unavailable: " + str(archive))
        locations.append(("archive", archive))
    for location, base in locations:
        path = (base / relative).resolve()
        if not path.is_relative_to(base):
            raise ValueError("Source path escapes its source root: " + str(relative))
        if path.is_file() and _sha256(path) == expected_sha256:
            return {"original_path": relative.as_posix(), "verified_path": str(path),
                    "sha256": expected_sha256, "source_location": location}
    raise ValueError("Recorded source bytes do not match: " + relative.as_posix())
