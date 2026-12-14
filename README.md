# Co-E3T simulation

Use Python 3.10 or newer and a local checkout of [METS-R_HPC](https://github.com/umnilab/METS-R_HPC). Live simulations need a running Docker engine. The two dashboard previews run without Docker.

Clone the asset beside this repository's notebooks (the `METS-R_HPC/` folder is intentionally gitignored), then install the combined dependencies:

```bash
git clone https://github.com/umnilab/METS-R_HPC.git METS-R_HPC
python -m pip install -r requirements.txt
```

If the asset already exists, update it before using a notebook:

```bash
git -C METS-R_HPC pull --ff-only
python -m pip install -r requirements.txt
```

## Transit demos

Run either command from the coE3T root. The demos load the local Python client and use `METS-R_HPC/data` for the simulator input mount. The Birmingham dashboard expands its bundled road network and charging files there on first use.

```bash
python -m demo.transit_dashboard --preview
python -m demo.transit_cosim --preview
```

For live runs, see the [Birmingham dashboard](demo/transit_dashboard/README.md) and [Town12 co-simulation](demo/transit_cosim/README.md) guides. Town12 live mode also requires Scenic and a matching CARLA server and Python package. Run the demo tests with `python -m unittest discover -s demo -t .`.

## Notebooks

Select the Python environment where you installed the requirements as the Jupyter kernel. Restart the kernel after updating METS-R_HPC.

Start with [`interactive_example.ipynb`](interactive_example.ipynb). [`transit_mapping_demo.ipynb`](transit_mapping_demo.ipynb) demonstrates the transit APIs. Both notebooks load the client and launch utilities from the local `METS-R_HPC` checkout and use the current native v2 API response schema (`messageType`, `status`, `data`, and camelCase fields).

The JSON files under [`configs/`](configs/) use the upstream `parent_config` inheritance pattern. Load them with `read_run_config` from the asset's `utils.util` module; the local templates inherit current defaults from the cloned asset, while the Birmingham and NEMA files contain only project-specific overrides.

The two examples use [coe3t.py](coe3t.py) to copy the project's [Birmingham and NEMA inputs](data/) into `METS-R_HPC/data/`, replacing matching files. The interactive template enables thin runs, so each simulation mounts the shared inputs read-only and writes its own properties under `METS-R_HPC/output/`.

Three [dashboard analysis notebooks](demo/transit_dashboard/notebooks/) require historical artifacts. They search `output/` here first and then `METS-R_HPC/output/`. The historical matching notebook needs `transit_dashboard_localization_20261207/original_sources`, weekday patience needs `transit_weekday_calibration_20261206`, and seed comparison needs `transit_weekday_native_seeds40_44_20261207`. These directories are outside version control.

The NEMA SUMO network includes reverse-return edges at the two one-way fringe roads that previously left METS-R's dead-end-origin propagation without an upstream junction. Existing road IDs and transit mappings are unchanged.
