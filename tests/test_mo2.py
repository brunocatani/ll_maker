import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from llmaker.mo2 import detect_instance

ROOT=Path(__file__).resolve().parents[1]/'workspace'/'tests'
ROOT.mkdir(parents=True,exist_ok=True)


class DetectionTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(dir=ROOT)
        self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)

    def test_requires_inherited_mo2_injection(self):
        with patch('llmaker.mo2.injected_module',return_value=None):
            with self.assertRaisesRegex(ValueError,'Launch LL Maker'):detect_instance()

    def test_uses_launching_process_not_an_unrelated_instance(self):
        parent=self.root/'Actual';parent.mkdir();(parent/'ModOrganizer.ini').write_text('')
        other=self.root/'Other';other.mkdir();(other/'ModOrganizer.ini').write_text('')
        with patch('llmaker.mo2.injected_module',return_value=other/'usvfs_x64.dll'),patch('llmaker.mo2.launching_organizer',return_value=parent/'ModOrganizer.exe'):
            self.assertEqual(detect_instance(),str(parent))

    def test_orphaned_helper_uses_its_injected_library(self):
        (self.root/'ModOrganizer.ini').write_text('')
        with patch('llmaker.mo2.injected_module',return_value=self.root/'usvfs_x64.dll'),patch('llmaker.mo2.launching_organizer',return_value=None):
            self.assertEqual(detect_instance(),str(self.root))

    def test_does_not_fall_back_to_another_instance_when_parent_is_known(self):
        (self.root/'ModOrganizer.ini').write_text('')
        with patch('llmaker.mo2.injected_module',return_value=self.root/'usvfs_x64.dll'),patch('llmaker.mo2.launching_organizer',return_value=self.root/'Elsewhere'/'ModOrganizer.exe'):
            with self.assertRaisesRegex(ValueError,'configuration was not found'):detect_instance()


if __name__=='__main__':unittest.main()
