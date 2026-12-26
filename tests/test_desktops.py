import os
from pathlib import Path
import runpy
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PySide6.QtWidgets import QApplication, QLabel, QComboBox, QSpinBox

import flow_platform
import install

ROOT = Path(__file__).resolve().parents[1]


class DesktopTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.panel = runpy.run_path(str(ROOT / 'flow-control.py'))['Panel']

    def show_display(self, window):
        index = next(i for i, (_, method) in enumerate(window.pages) if method == 'display_page')
        window.navigation.setCurrentRow(index)
        return window.scroll.widget()

    def test_ubuntu_gnome_uses_desktop_fallback(self):
        with tempfile.TemporaryDirectory() as path, patch.dict(os.environ, {'XDG_CURRENT_DESKTOP': 'ubuntu:GNOME'}, clear=True):
            armoury = Path(path)
            overdrive = armoury / 'panel_overdrive/current_value'
            overdrive.parent.mkdir()
            overdrive.write_text('1\n')
            with patch.dict(self.panel.display_page.__globals__, {'ARMOURY': armoury}), patch.object(self.panel, 'kde_display_controls', side_effect=AssertionError('KScreen on GNOME')):
                window = self.panel(show_peripherals=False)
                page = self.show_display(window)
                labels = [label.text() for label in page.findChildren(QLabel)]
                self.assertTrue(any('桌面环境的显示设置' in text for text in labels))
                self.assertIn('面板 Overdrive', labels)
                self.assertNotIn('外设', [title for title, _ in window.pages])

    def test_arch_kde_populates_display_controls(self):
        size = {'width': 2560, 'height': 1600}
        data = {'name': 'eDP-1', 'brightness': .55, 'currentModeId': '1', 'modes': [
            {'id': '1', 'size': size, 'refreshRate': 60},
            {'id': '2', 'size': size, 'refreshRate': 180},
            {'id': '3', 'size': {'width': 1920, 'height': 1080}, 'refreshRate': 120},
        ]}
        with patch.dict(os.environ, {'XDG_CURRENT_DESKTOP': 'KDE'}, clear=True), patch.dict(self.panel.display_page.__globals__, {'internal_panel': lambda: data, 'ARMOURY': Path('/nonexistent')}), patch.object(flow_platform.shutil, 'which', side_effect=lambda name: '/usr/bin/kcmshell6' if name == 'kcmshell6' else None):
            self.assertEqual(flow_platform.keyboard_settings_command(), ('kcmshell6', 'kcm_keyboard'))
            window = self.panel()
            page = self.show_display(window)
            self.assertEqual(page.findChild(QSpinBox).value(), 55)
            refresh = page.findChild(QComboBox)
            self.assertEqual([refresh.itemText(i) for i in range(refresh.count())], ['60 Hz', '180 Hz'])
            self.assertIn('外设', [title for title, _ in window.pages])

    def test_public_install_omits_external_devices(self):
        args = ('/usr/bin/python3', Path('/tmp/config'), Path('/tmp/data'))
        user = list(install.plan(False, False, None, *args, no_peripherals=True))
        self.assertEqual(len(user), 1)
        self.assertIn('--no-peripherals', user[0][1])
        [(_, rules, _)] = list(install.plan(True, False, None, *args, no_peripherals=True))
        self.assertIn('18c6', rules)
        for product in ('1ad3', '1b7e', '1932'):
            self.assertNotIn(product, rules)
