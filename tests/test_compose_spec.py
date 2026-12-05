from pathlib import Path
import json
import unittest

import yaml


ROOT = Path(__file__).resolve().parents[1]


class ComposeSpecTests(unittest.TestCase):
    def test_service_files_validate_against_pinned_compose_spec(self) -> None:
        schema_path = ROOT / "schemas" / "compose-spec.json"
        self.assertTrue(schema_path.is_file(), "pinned Compose Specification schema is required")

        import jsonschema

        schema = json.loads(schema_path.read_text(encoding="utf-8"))
        validator_type = jsonschema.validators.validator_for(schema)
        validator_type.check_schema(schema)
        validator = validator_type(schema)

        files = sorted((ROOT / "services").glob("*/compose.yaml")) + [ROOT / "deploy" / "compose.yaml"]
        self.assertTrue((ROOT / "deploy" / "compose.yaml").is_file())
        for path in files:
            with self.subTest(compose_file=path.relative_to(ROOT)):
                document = yaml.safe_load(path.read_text(encoding="utf-8"))
                validator.validate(document)


if __name__ == "__main__":
    unittest.main()
