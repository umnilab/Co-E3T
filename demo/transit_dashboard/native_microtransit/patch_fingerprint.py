"""Fingerprint every Python source that contributes to the native extension."""
import hashlib
import json
from pathlib import Path


def patch_source_sha256(directory):
    paths = sorted(Path(directory).glob("*.py"))
    if len(paths) == 1 and paths[0].name == "patch_runtime.py":
        return hashlib.sha256(paths[0].read_bytes()).hexdigest()
    sources = {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in paths}
    if "patch_runtime.py" not in sources:
        raise FileNotFoundError("Native patch_runtime.py is missing")
    return hashlib.sha256(json.dumps(sources, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
