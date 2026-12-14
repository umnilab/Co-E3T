"""Build an isolated native capacity extension from the selected simulator image.

The original image and running simulations are untouched. Compiled classes are
cached by immutable image ID and patch hash, then mounted read-only in new demo
containers. Ordinary taxis retain four seats; these demos request six explicitly.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
import zipfile

from utils.configuration import _launcher_value
from utils.simulation_commands import DEFAULT_METSR_SIM_IMAGE, _shell_args
from demo.transit_dashboard.native_microtransit.patch_fingerprint import patch_source_sha256

ROOT = Path(__file__).resolve().parents[2]
PATCH_DIR = Path(__file__).with_name("native_microtransit")
CACHE_ROOT = ROOT / "output" / "transit_microtransit"


def native_patch_sha256(directory=None):
    return patch_source_sha256(PATCH_DIR if directory is None else directory)


def _run(arguments, timeout=180):
    result = subprocess.run(arguments, capture_output=True, text=True, timeout=timeout)
    if result.returncode:
        detail = (result.stderr or result.stdout).strip()[-4000:]
        raise RuntimeError(f"Cannot prepare six-seat microtransit runtime: {detail}")
    return result.stdout


def _verified_classes(directory, image_id, patch_hash):
    try:
        manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
        if manifest["image_id"] != image_id or manifest["patch_sha256"] != patch_hash:
            return None
        if (manifest.get("verified_capacity") != 6 or manifest.get("verified_metrics_version") != 1
                or manifest.get("verified_endpoint_index_version") != 1
                or manifest.get("verified_idle_lane_version") != 1
                or manifest.get("verified_bus_schedule_version") != 1
                or manifest.get("verified_intermodal_version") != 1
                or manifest.get("verified_external_demand_fast_path_version") != 1
                or manifest.get("verified_empty_road_fast_path_version") != 1
                or manifest.get("verified_zone_field_mask_version") != 1
                or manifest.get("verified_observed_bus_version") != 1
                or manifest.get("verified_idle_parking_version") != 1
                or manifest.get("verified_reactive_fleet_version") != 1
                or manifest.get("verified_zone_endpoint_version") != 1
                or manifest.get("verified_taxi_spawn_eligibility_version") != 1
                or manifest.get("verified_route_error_version") != 1
                or manifest.get("verified_zone_lazy_field_mask_version") != 1
                or manifest.get("verified_taxi_pickup_endpoint_version") != 1):
            return None
        files = manifest["classes"]
        if not files or len(files) > 200:
            return None
        paths = []
        for relative, expected in files.items():
            candidate = (directory / relative).resolve()
            if not candidate.is_relative_to(directory.resolve()) or not relative.startswith("mets_r/") or candidate.suffix != ".class":
                return None
            if hashlib.sha256(candidate.read_bytes()).hexdigest() != expected:
                return None
            paths.append((relative, candidate))
        return paths
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _runtime_jar(directory, classes):
    """Package only verified class bytes into one immutable classpath overlay.

    A separate Docker mount for every nested Java class can exceed Windows'
    command-line limit. Reuse an archive only when its complete contents still
    match the verified classes; extra or stale entries must never shadow code.
    """
    expected = {relative: filename.read_bytes() for relative, filename in classes}
    archive_path = directory / "runtime.jar"
    try:
        with zipfile.ZipFile(archive_path) as archive:
            names = archive.namelist()
            if len(names) == len(expected) and set(names) == set(expected) and all(
                    archive.read(name) == content for name, content in expected.items()):
                return archive_path
    except (OSError, ValueError, zipfile.BadZipFile, RuntimeError):
        pass
    temporary_path = None
    try:
        with tempfile.NamedTemporaryFile(prefix="runtime-", suffix=".jar.tmp",
                                         dir=directory, delete=False) as temporary:
            temporary_path = Path(temporary.name)
        with zipfile.ZipFile(temporary_path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for relative, content in sorted(expected.items()):
                info = zipfile.ZipInfo(relative, date_time=(1980, 1, 1, 0, 0, 0))
                info.compress_type = zipfile.ZIP_DEFLATED
                archive.writestr(info, content)
        temporary_path.replace(archive_path)
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)
    return archive_path


def prepare_microtransit_runtime(config):
    """Prepare and configure native six-seat support before simulator cleanup."""
    docker = str(_launcher_value(config, ("docker_executable",),
                                env_name="METSR_DOCKER_EXECUTABLE", default="docker"))
    cli = _shell_args(_launcher_value(config, ("docker_cli_args",), env_name="METSR_DOCKER_CLI_ARGS"))
    image = str(_launcher_value(config, ("docker_image",), env_name="METSR_DOCKER_IMAGE",
                               default=DEFAULT_METSR_SIM_IMAGE))
    script = PATCH_DIR / "patch_runtime.py"
    patch_hash = native_patch_sha256()
    command = [docker, *cli]
    # Match the launcher's existing fresh-image policy, then pin the exact
    # digest so the extension and the launched native classes cannot drift.
    _run([*command, "pull", image])
    info = json.loads(_run([*command, "image", "inspect", image]))[0]
    image_id = info["Id"]
    digests = info.get("RepoDigests") or []
    if not digests:
        raise RuntimeError("Six-seat runtime needs a simulator image with an immutable repository digest")
    pinned = digests[0]
    directory = CACHE_ROOT / (image_id.split(":")[-1][:16] + "-" + patch_hash[:16])
    directory.mkdir(parents=True, exist_ok=True)
    classes = _verified_classes(directory, image_id, patch_hash)
    if classes is None:
        _run([*command, "run", "--rm", "--network", "none", "--pull=never",
              "--mount", f"type=bind,source={PATCH_DIR.resolve()},target=/transit-extension,readonly",
              "--mount", f"type=bind,source={directory.resolve()},target=/transit-compiled",
              pinned, "python3", "/transit-extension/patch_runtime.py",
              "--output", "/transit-compiled", "--sim-dir", str(config.sim_dir),
              "--plugin-dir", str(config.repast_plugin_dir), "--image-id", image_id,
              "--patch-sha256", patch_hash])
        classes = _verified_classes(directory, image_id, patch_hash)
        if classes is None:
            raise RuntimeError("Native microtransit compiler did not produce verified six-seat classes")
    runtime_args = _shell_args(_launcher_value(config, ("docker_args",), env_name="METSR_DOCKER_ARGS"))
    archive = _runtime_jar(directory, classes)
    target = "/transit-extension/runtime.jar"
    runtime_args.extend(["--mount", f"type=bind,source={archive.resolve()},target={target},readonly"])
    prepend = getattr(config, "java_classpath_prepend", None) or []
    if isinstance(prepend, str):
        prepend = [prepend]
    config.java_classpath_prepend = [target, *(entry for entry in prepend if entry != target)]
    config.docker_image = pinned
    config.docker_args = runtime_args
    return {"capacity": 6, "ordinary_taxi_capacity": 4, "image": pinned, "patch_sha256": patch_hash,
            "extension": "Per-vehicle capacity, taxi/bus lifecycle metrics, explicit bus route requests, native timeout outcomes, exact endpoint indexing, curbside idle and future bus timetables",
            "metrics_version": 1, "endpoint_index_version": 1, "idle_lane_version": 1,
            "bus_schedule_version": 1, "intermodal_version": 1,
            "external_demand_fast_path_version": 1, "empty_road_fast_path_version": 1,
            "zone_field_mask_version": 1, "observed_bus_version": 1,
            "idle_parking_version": 1, "reactive_fleet_version": 1, "zone_endpoint_version": 1,
            "taxi_spawn_eligibility_version": 1, "route_error_version": 1,
            "zone_lazy_field_mask_version": 1, "taxi_pickup_endpoint_version": 1, "verified": True}
