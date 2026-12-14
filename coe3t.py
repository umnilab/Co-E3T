"""Expose the local METS-R_HPC checkout to the project."""
from pathlib import Path
import shutil
import sys

HPC_ROOT = Path(__file__).resolve().parent / "METS-R_HPC"
if not (HPC_ROOT / "configs/metsr_config/run_interactive_Template.json").is_file():
    raise FileNotFoundError(f"Clone or update umnilab/METS-R_HPC at {HPC_ROOT}")
if str(HPC_ROOT) not in sys.path:
    sys.path.insert(1, str(HPC_ROOT))


def stage_inputs():
    """Merge project-specific notebook inputs into the simulator data tree."""
    shutil.copytree(HPC_ROOT.parent / "data", HPC_ROOT / "data", dirs_exist_ok=True)
