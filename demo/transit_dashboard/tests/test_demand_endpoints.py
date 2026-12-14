"""The observed-OD demo must not diffuse requests across zone road lists."""
from pathlib import Path
from demo import HPC_ROOT
import tempfile
import unittest

from utils.configuration import _read_property_values, read_run_config
from utils.simulation_setup import modify_property_file


ROOT = Path(__file__).resolve().parents[3]


class DemandEndpointConfigurationTests(unittest.TestCase):
    def generated_properties(self, config_file):
        options = read_run_config(config_file)
        template = HPC_ROOT / "data" / f"Data.properties.{options.template}"
        original = template.read_bytes()
        with tempfile.TemporaryDirectory() as temporary:
            modify_property_file(options, str(HPC_ROOT / "data"), temporary,
                                 port=61234, instance=0, template=options.template,
                                 data_path_prefix="/opt/metsr-inputs")
            properties = _read_property_values(Path(temporary) / "Data.properties")
        self.assertEqual(template.read_bytes(), original, "Preparing a run must not rewrite the shared template")
        return properties

    def test_dashboard_overrides_native_diffusion_in_generated_run_properties(self):
        properties = self.generated_properties(ROOT / "demo/transit_dashboard/config.json")
        self.assertEqual(properties["DEMAND_DIFFUSION"], "false")
        self.assertEqual(properties["DISPATCHING_CONTROLLED_BY_CONTROL_APIS"], "true")
        self.assertEqual(properties["REPOSITIONING_CONTROLLED_BY_CONTROL_APIS"], "true")
        self.assertEqual(properties["CHARGING_CONTROLLED_BY_CONTROL_APIS"], "false")

    def test_ordinary_launcher_preserves_template_diffusion_default(self):
        template = _read_property_values(HPC_ROOT / "data/Data.properties.Template")
        self.assertEqual(template["DEMAND_DIFFUSION"], "true")
        properties = self.generated_properties(HPC_ROOT / "configs/metsr_config/run_interactive_Template.json")
        self.assertEqual(properties["DEMAND_DIFFUSION"], template["DEMAND_DIFFUSION"])


if __name__ == "__main__":
    unittest.main()
