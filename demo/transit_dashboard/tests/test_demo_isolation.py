"""Keep transit extensions opt-in without opening sockets or launching processes."""

import ast
import inspect
from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[3]


def imports_in(path):
    tree = ast.parse(path.read_text(encoding="utf-8-sig"), filename=str(path))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            yield from ((alias.name, None) for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            yield from ((node.module or "", alias.name) for alias in node.names)


class DemoIsolationTests(unittest.TestCase):
    def test_shared_layers_do_not_depend_on_demos(self):
        violations = []
        for directory in ("clients", "models", "utils"):
            for path in (ROOT / directory).rglob("*.py"):
                for module, name in imports_in(path):
                    if module == "demo" or module.startswith("demo."):
                        violations.append((path.relative_to(ROOT).as_posix(), module, name))
        self.assertEqual(violations, [], "Shared code must not import demo extensions")

    def test_transit_extensions_are_local_client_overrides(self):
        from clients.METSRClient import METSRClient

        methods = ("add_bus_requests", "add_taxi", "add_zone", "query_request", "query_zone")
        shared_before = {name: getattr(METSRClient, name) for name in methods}
        from demo.transit_dashboard.helpers.client import TransitDemoAPIsMixin, TransitDemoClient

        self.assertTrue(issubclass(TransitDemoClient, METSRClient))
        for name, original in shared_before.items():
            with self.subTest(method=name):
                self.assertIs(getattr(METSRClient, name), original)
                self.assertIs(getattr(TransitDemoClient, name), getattr(TransitDemoAPIsMixin, name))
                self.assertIsNot(getattr(TransitDemoClient, name), original)
        for name in ("add_observed_bus_runs", "retire_taxi"):
            self.assertFalse(hasattr(METSRClient, name))
            self.assertIs(getattr(TransitDemoClient, name), getattr(TransitDemoAPIsMixin, name))
        for method, parameters in (
            ("add_bus_requests", ("route_name", "observed_run_id")),
            ("add_taxi", ("passenger_capacity", "retire_after_service")),
            ("query_zone", ("field_mask",)),
        ):
            for parameter in parameters:
                with self.subTest(method=method, parameter=parameter):
                    self.assertNotIn(parameter, inspect.signature(getattr(METSRClient, method)).parameters)
                    self.assertIn(parameter, inspect.signature(getattr(TransitDemoClient, method)).parameters)

    def test_demo_launch_paths_select_local_client_and_launcher(self):
        for relative in (
            "demo/transit_dashboard/__main__.py",
            "demo/transit_dashboard/experiment.py",
            "demo/transit_dashboard/matching_routes.py",
            "demo/transit_cosim/__main__.py",
        ):
            with self.subTest(path=relative):
                imports = set(imports_in(ROOT / relative))
                self.assertIn(("demo.transit_dashboard.helpers.client", "TransitDemoClient"), imports)
                self.assertIn(("demo.transit_dashboard.helpers.launch", "run_simulation_in_docker"), imports)
                self.assertNotIn(("clients.METSRClient", "METSRClient"), imports)
                self.assertNotIn(("utils.simulation_launch", "run_simulation_in_docker"), imports)
                self.assertFalse(any(module.startswith("utils.transit") for module, _ in imports))


if __name__ == "__main__":
    unittest.main()
