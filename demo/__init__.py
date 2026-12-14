"""Transit demos using the local METS-R_HPC checkout."""
from pathlib import Path

from coe3t import HPC_ROOT


def study_path(relative):
    """Prefer local results, then look for studies run before the demo moved."""
    local = HPC_ROOT.parent / relative
    original = HPC_ROOT / relative
    return original if not local.exists() and original.exists() else local


def read_run_config(filename):
    """Anchor relative input mounts before any co-simulation imports change cwd."""
    from utils.configuration import read_run_config as load

    config = load(filename)
    source = getattr(config, "thin_run_data_source", None)
    if source:
        config.thin_run_data_source = str((HPC_ROOT.parent / source).resolve())
    return config


def host_input(config, filename):
    """Resolve simulator data/... names against the selected host mount."""
    path = Path(filename)
    source = getattr(config, "thin_run_data_source", None)
    if source and path.is_relative_to("data"):
        return Path(source).resolve() / path.relative_to("data")
    return path
