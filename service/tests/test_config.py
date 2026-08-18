from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from mcai_companion.config import load_settings


class ConfigTests(unittest.TestCase):
    def test_environment_overrides_provider(self) -> None:
        with patch.dict(os.environ, {"MCAI_PROVIDER": "mock", "MCAI_PORT": "9876"}, clear=False):
            settings = load_settings()
        self.assertEqual("mock", settings.provider_name)
        self.assertEqual(9876, settings.port)
        self.assertIn("follow_player", settings.allowed_actions)

    def test_relative_paths_are_resolved_from_project_root(self) -> None:
        with patch.dict(os.environ, {"MCAI_CHARACTER": "characters/lumi.toml"}, clear=False):
            settings = load_settings()
        self.assertTrue(settings.database.is_absolute())
        self.assertEqual("lumi.toml", settings.character_path.name)


if __name__ == "__main__":
    unittest.main()
