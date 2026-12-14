"""Demo runtime launch contracts; every Docker/process call is mocked."""

import os
from pathlib import Path
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

from demo.transit_dashboard.helpers import launch
from utils import simulation_commands


def options(directory):
    return SimpleNamespace(
        num_simulations=1,
        sim_dirs=[str(directory)],
        sim_dir="/opt/METS-R_SIM/METS_R/",
        repast_plugin_dir="/opt/Eclipse/plugins/",
        java_path="/opt/jdk/bin/",
        java_options="-Xms1G -Xmx3G",
        verbose=False,
        preparation_timings=[{"preparation": 0.25}],
    )


class DemoLaunchTests(unittest.TestCase):
    def setUp(self):
        # platform.system() can spawn Windows' `ver` on its first call. Keep
        # argument parsing deterministic while subprocess.run represents Docker.
        patch = mock.patch.object(simulation_commands.platform, "system", return_value="Windows")
        patch.start()
        self.addCleanup(patch.stop)

    def test_demo_prepend_leaves_the_shared_classpath_unchanged(self):
        config = options("unused")
        ordinary = simulation_commands.get_classpath2(config)
        for entries in ("/transit/runtime.jar", ["/transit/runtime.jar"],
                        ("/transit/runtime.jar",)):
            with self.subTest(entries=entries):
                config.java_classpath_prepend = entries
                self.assertEqual(launch.get_classpath2(config), "/transit/runtime.jar:" + ordinary)
                self.assertEqual(simulation_commands.get_classpath2(config), ordinary)
        config.java_classpath_prepend = []
        self.assertEqual(launch.get_classpath2(config), ordinary)

    def test_invalid_prepend_is_rejected_before_launch(self):
        config = options("unused")
        for entries in ([None], [""], {"runtime.jar": True}):
            with self.subTest(entries=entries):
                config.java_classpath_prepend = entries
                with mock.patch.object(launch.subprocess, "run") as run:
                    with self.assertRaisesRegex(ValueError, "java_classpath_prepend"):
                        launch.run_simulation_in_docker(config)
                    run.assert_not_called()

    def test_without_overlay_the_java_command_is_identical(self):
        config = options("unused")
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(
                launch._build_batch_java_command(config, 0, "unused"),
                simulation_commands._build_batch_java_command(config, 0, "unused"),
            )

    def test_docker_preserves_jvm_resources_mounts_and_scoped_cleanup(self):
        with tempfile.TemporaryDirectory() as directory:
            config = options(directory)
            config.docker_executable = "docker-test"
            config.docker_image = "demo@sha256:verified-image"
            config.docker_cpus = 2
            config.docker_memory = "6g"
            config.enable_jfr = True
            config.java_classpath_prepend = ["/transit-extension/runtime.jar"]
            overlay_mount = "type=bind,source=C:/runtime.jar,target=/transit-extension/runtime.jar,readonly"
            config.docker_args = ["--mount", overlay_mount]
            results = [subprocess.CompletedProcess([], 0, "owned-container\n", ""),
                       subprocess.CompletedProcess([], 0, "owned-container\n", "")]
            with mock.patch.dict(os.environ, {}, clear=True), \
                    mock.patch.object(launch.subprocess, "run", side_effect=results) as run:
                handles = launch.run_simulation_in_docker(config)
                handle = handles[0]
                command = run.call_args_list[0].args[0]
                self.assertEqual(command, handle.command)
                self.assertNotIn("shell", run.call_args_list[0].kwargs)
                self.assertEqual(command[:4], ["docker-test", "run", "--pull=always", "-d"])
                self.assertEqual(command[command.index("--cpus") + 1], "2")
                self.assertEqual(command[command.index("--memory") + 1], "6g")
                self.assertEqual(command.count(overlay_mount), 1)
                self.assertIn("-Xmx3G", command)
                self.assertTrue(any(value.startswith("-XX:StartFlightRecording=") for value in command))
                classpath = command[command.index("repast.simphony.batch.BatchMain") - 1]
                self.assertEqual(classpath, "/transit-extension/runtime.jar:" +
                                 simulation_commands.get_classpath2(config))
                self.assertEqual(handle.image, config.docker_image)
                self.assertEqual(handle.identifier, "owned-container")
                self.assertEqual(handle.timings["preparation"], 0.25)
                self.assertIs(handles, config.launch_handles)
                self.assertTrue((Path(directory) / "profiles").is_dir())
                handles.cleanup(timeout=7)
                handles.cleanup(timeout=7)
                self.assertEqual(run.call_count, 2)
                self.assertEqual(run.call_args_list[1].args[0],
                                 ["docker-test", "stop", "--time", "7", "owned-container"])

    def test_windows_long_command_diagnostic_is_local_to_the_demo(self):
        failure = FileNotFoundError("command too long")
        failure.winerror = 206
        config = options("unused")
        with mock.patch.dict(os.environ, {}, clear=True), \
                mock.patch.object(launch.subprocess, "run", side_effect=failure) as run:
            with self.assertRaisesRegex(RuntimeError, "Windows command-line length limit"):
                launch.run_simulation_in_docker(config)
            run.assert_called_once()


if __name__ == "__main__":
    unittest.main()
