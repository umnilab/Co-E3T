"""Execute the delivered notebook with this Python, without global kernel setup.

Run from the repository root: python -m demo.transit_dashboard.notebooks.execute
"""
import json
import os
from pathlib import Path
import sys
import tempfile
import argparse


def main():
    import nbformat
    from nbclient import NotebookClient
    root = Path(__file__).resolve().parents[3]
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--notebook", type=Path, default=Path(__file__).with_name("reneging_calibration.ipynb"))
    args = parser.parse_args()
    path = args.notebook.resolve()
    notebook = nbformat.read(path, as_version=4)
    names = ("JUPYTER_PATH", "JUPYTER_RUNTIME_DIR", "IPYTHONDIR")
    previous = {name: os.environ.get(name) for name in names}
    (root / "output").mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="transit-notebook-", dir=root / "output") as directory:
        kernel = Path(directory) / "kernels" / "transit-observations"
        kernel.mkdir(parents=True)
        (kernel / "kernel.json").write_text(json.dumps({
            "argv": [sys.executable, "-m", "ipykernel_launcher", "-f", "{connection_file}"],
            "display_name": "Transit observations", "language": "python"}), encoding="utf-8")
        os.environ["JUPYTER_PATH"] = directory + (os.pathsep + previous["JUPYTER_PATH"] if previous["JUPYTER_PATH"] else "")
        os.environ["JUPYTER_RUNTIME_DIR"] = str(Path(directory) / "runtime")
        os.environ["IPYTHONDIR"] = str(Path(directory) / "ipython")
        try:
            NotebookClient(notebook, timeout=600, kernel_name="transit-observations",
                           resources={"metadata": {"path": str(root)}}).execute()
            nbformat.validate(notebook)
            nbformat.write(notebook, path)
        finally:
            for name, value in previous.items():
                if value is None:
                    os.environ.pop(name, None)
                else:
                    os.environ[name] = value
    print(f"Executed and validated {path}")


if __name__ == "__main__":
    main()
