"""Demo-local Docker launch support for the verified microtransit runtime.

Shared launcher modules remain unchanged. This adapter reuses their argument,
resource, JFR and handle helpers, adding the demo overlay to its own Java argv.
It never patches shared functions or process-wide launcher configuration.
"""
import os
import subprocess
import time
from os import path

from utils.configuration import _launcher_value
from utils import simulation_commands as _shared_commands
from utils.simulation_commands import (
    DEFAULT_METSR_SIM_IMAGE, _append_resource_arguments, _launcher_resources,
    _shell_args, _thin_run_binding,
)
from utils.simulation_handles import (
    SimulationLaunchGroup, SimulationLaunchHandle, _attach_launch_group,
    _preparation_duration, _write_metsr_container_id,
)


def _prepend_runtime_classpath(options, classpath, separator=":"):
    """Prepend explicitly configured, verified demo JARs to a base classpath."""
    prepend = getattr(options, "java_classpath_prepend", None) or []
    if isinstance(prepend, str):
        prepend = [prepend]
    if not isinstance(prepend, (list, tuple)) or any(
            not isinstance(entry, str) or not entry for entry in prepend):
        raise ValueError("java_classpath_prepend must contain nonempty classpath entries")
    return separator.join(prepend) + separator + classpath if prepend else classpath


def get_classpath2(options, includeBin=True, separator=":"):
    """Return the unchanged shared classpath with this demo's overlay first."""
    return _prepend_runtime_classpath(
        options, _shared_commands.get_classpath2(options, includeBin, separator), separator
    )


def _build_batch_java_command(options, index, sim_dir, classpath_separator=":"):
    """Keep shared JVM/JFR behavior and prepend the demo runtime to its classpath."""
    command, jfr = _shared_commands._build_batch_java_command(
        options, index, sim_dir, classpath_separator=classpath_separator
    )
    # The shared builder always puts its effective classpath immediately before
    # BatchMain. Do not accidentally change an earlier user-provided -cp option.
    classpath_index = command.index("repast.simphony.batch.BatchMain") - 1
    if command[classpath_index - 1] != "-cp":
        raise RuntimeError("The shared Java command has no expected batch classpath")
    command[classpath_index] = _prepend_runtime_classpath(
        options, command[classpath_index], classpath_separator
    )
    return command, jfr


def run_simulation_in_docker(options):
    """Launch this demo with its verified native runtime overlay and scoped handles.

    Supported overrides include ``docker_image``, ``docker_cpus``,
    ``docker_memory``, ``docker_cpuset_cpus``, ``jvm_options``, and the JFR
    options accepted by the Java command builder. All commands are argv lists and
    are executed without a host or in-container shell.
    """
    docker_executable = str(
        _launcher_value(
            options,
            ("docker_executable",),
            env_name="METSR_DOCKER_EXECUTABLE",
            default="docker",
        )
    )
    image = str(
        _launcher_value(
            options,
            ("docker_image",),
            env_name="METSR_DOCKER_IMAGE",
            default=DEFAULT_METSR_SIM_IMAGE,
        )
    )
    cli_args = _shell_args(
        _launcher_value(
            options, ("docker_cli_args",), env_name="METSR_DOCKER_CLI_ARGS"
        )
    )
    runtime_args = _shell_args(
        _launcher_value(options, ("docker_args",), env_name="METSR_DOCKER_ARGS")
    )
    if any(
        argument == "--pull" or argument.startswith("--pull=")
        for argument in runtime_args
    ):
        raise ValueError(
            "docker_args must not override the launcher-managed --pull=always policy"
        )
    bind_target = str(
        _launcher_value(
            options,
            ("docker_bind_target", "container_bind_target"),
            env_name="METSR_DOCKER_BIND_TARGET",
            default="/home/test",
        )
    )
    network = _launcher_value(
        options,
        ("docker_network",),
        env_name="METSR_DOCKER_NETWORK",
        default="host",
    )
    thin_binding = _thin_run_binding(options)
    handles = SimulationLaunchGroup()

    try:
        for i in range(0, options.num_simulations):
            sim_dir = path.abspath(options.sim_dirs[i])
            property_file = path.join(sim_dir, "data", "Data.properties")
            if thin_binding is not None and not path.isfile(property_file):
                raise FileNotFoundError(
                    "Thin-run Data.properties is missing; call prepare_sim_dirs() "
                    f"before launching ({property_file})"
                )
            java_command, jfr = _build_batch_java_command(options, i, sim_dir)
            resources = _launcher_resources(options, "docker", i)
            resources["jfr"] = jfr
            command = [
                docker_executable,
                *cli_args,
                "run",
                "--pull=always",
                "-d",
                "--rm",
                "--label",
                "mets-r.hpc=true",
            ]
            if network not in (None, "", False):
                command.extend(["--network", str(network)])
            _append_resource_arguments(command, resources)
            command.extend(runtime_args)
            command.extend(
                [
                    "--mount",
                    f"type=bind,source={sim_dir},target={bind_target}",
                ]
            )
            if thin_binding is not None:
                thin_source, thin_target = thin_binding
                command.extend(
                    [
                        "--mount",
                        (
                            f"type=bind,source={thin_source},target={thin_target},"
                            "readonly"
                        ),
                    ]
                )
            command.extend(
                [
                    "--workdir",
                    bind_target,
                    image,
                    *java_command,
                ]
            )

            launch_cwd = os.getcwd()
            launch_started = time.perf_counter()
            launched_at = time.time()
            try:
                result = subprocess.run(
                    command,
                    text=True,
                    capture_output=True,
                    check=False,
                )
            except FileNotFoundError as exc:
                if getattr(exc, "winerror", None) == 206:
                    raise RuntimeError(
                        "Docker launch arguments exceed the Windows command-line length limit. "
                        "Package runtime class overlays into a single JAR rather than one bind mount per class."
                    ) from exc
                raise RuntimeError(
                    f"Docker executable {docker_executable!r} was not found. "
                    "Set options.docker_executable or METSR_DOCKER_EXECUTABLE."
                ) from exc
            finally:
                # Docker Desktop bind mounts can detach the current Windows-drive
                # mount under WSL. Re-enter its absolute path before later imports
                # (including MKL) or relative-path operations use the stale cwd.
                try:
                    os.getcwd()
                except FileNotFoundError:
                    os.chdir(launch_cwd)
            launch_duration = time.perf_counter() - launch_started
            if result.returncode != 0:
                error = (result.stderr or result.stdout or "").strip()
                raise RuntimeError(
                    f"Failed to launch METS-R Docker container: {error or result.returncode}"
                )
            container_id = (result.stdout or "").strip().splitlines()
            container_id = container_id[-1].strip() if container_id else ""
            if not container_id:
                raise RuntimeError("Docker did not return a METS-R container ID")
            handle = SimulationLaunchHandle(
                "docker",
                command,
                sim_dir,
                container_id=container_id,
                launch_result=result,
                docker_executable=docker_executable,
                log_path=path.join(sim_dir, "logs", "mets_r.log"),
                image=image,
                resources=resources,
                timings={
                    "preparation": _preparation_duration(options, i),
                    "launch": launch_duration,
                },
                launched_at=launched_at,
            )
            handles.append(handle)
            _write_metsr_container_id(sim_dir, container_id)
            if getattr(options, "verbose", False):
                print("Container ID:", container_id)
    except Exception:
        handles.cleanup()
        raise
    return _attach_launch_group(options, handles)
