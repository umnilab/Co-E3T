"""Materialize the bundled full Birmingham network in the simulator data mount."""
from __future__ import annotations

import gzip
import hashlib
import json
from pathlib import Path
from demo import HPC_ROOT
import tempfile

HERE = Path(__file__).resolve().parent
DEFAULT_NETWORK_PATH = HPC_ROOT / "data/Birmingham/facility/road/birmingham_transit_connected.net.xml"
MANIFEST_PATH = HERE / "baseline_data/network_manifest.json"


def prepare_bundled_network(network_file):
    """Leave custom paths alone; verify/extract the managed default asset.

    The compressed source travels with the demo. Its expanded copy stays under
    ``data`` so the existing METS-R Docker mount can use it without external paths.
    """
    target = Path(network_file).resolve()
    if target != DEFAULT_NETWORK_PATH.resolve():
        return target
    manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    expected = manifest["sha256"]
    if target.is_file() and target.stat().st_size == manifest["uncompressed_bytes"]:
        with target.open("rb") as source:
            digest = hashlib.sha256()
            for block in iter(lambda: source.read(1024 * 1024), b""):
                digest.update(block)
        if digest.hexdigest() == expected:
            return target
    archive_name = manifest["archive"]
    if Path(archive_name).name != archive_name:
        raise ValueError("Bundled network archive must be a filename")
    archive = MANIFEST_PATH.parent / archive_name
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=target.parent, prefix="transit-network-", suffix=".tmp", delete=False) as output:
            temporary = Path(output.name)
            digest, size = hashlib.sha256(), 0
            with gzip.open(archive, "rb") as source:
                for block in iter(lambda: source.read(1024 * 1024), b""):
                    digest.update(block)
                    size += len(block)
                    output.write(block)
        if digest.hexdigest() != expected or size != manifest["uncompressed_bytes"]:
            raise ValueError("Bundled Birmingham network failed its checksum; restore the data archive")
        temporary.replace(target)
    finally:
        if temporary is not None and temporary.exists():
            temporary.unlink()
    return target
