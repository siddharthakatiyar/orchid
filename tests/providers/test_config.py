import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from contracts import ContractValidationError
from providers import load_provider_config


class ProviderConfigTests(unittest.TestCase):
    def test_loads_json_configuration(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "providers.json"
            path.write_text(json.dumps({"providers": [{"name": "mock", "kind": "deterministic_mock", "provider_org": "fixture"}]}))
            configs = load_provider_config(path)
            self.assertEqual(configs[0].name, "mock")
            self.assertEqual(configs[0].qualified_model_classes, frozenset({"cheap"}))

    def test_rejects_duplicate_names(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "providers.toml"
            path.write_text('[[providers]]\nname = "mock"\nkind = "mock"\nprovider_org = "a"\n[[providers]]\nname = "mock"\nkind = "mock"\nprovider_org = "b"\n')
            with self.assertRaises(ContractValidationError):
                load_provider_config(path)


if __name__ == "__main__":
    unittest.main()
