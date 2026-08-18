from __future__ import annotations

import tempfile
import tomllib
import unittest
from pathlib import Path

from mcai_companion.wizard import write_character, write_env


class WizardTests(unittest.TestCase):
    def test_generated_files_are_parseable(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            env_path = root / ".env"
            character_path = root / "character.toml"
            write_env({"MCAI_PROVIDER": "mock", "EMPTY": ""}, env_path)
            write_character(character_path, name='露"米', summary="好奇", speech_style="简洁")
            self.assertIn("MCAI_PROVIDER=mock", env_path.read_text(encoding="utf-8"))
            with character_path.open("rb") as handle:
                character = tomllib.load(handle)
            self.assertEqual('露"米', character["identity"]["name"])


if __name__ == "__main__":
    unittest.main()
