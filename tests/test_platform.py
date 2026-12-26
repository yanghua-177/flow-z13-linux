from pathlib import Path
import unittest
from unittest.mock import patch
import flow_platform
import install


class PlatformTests(unittest.TestCase):
    def test_legacy_power_profile(self):
        modern, legacy = flow_platform.POWER_PROFILE_ENDPOINTS
        def query(action, service, path, interface, key):
            self.assertEqual((action, key), ('get-property', 'ActiveProfile'))
            if service == modern[0]:
                raise RuntimeError('unavailable')
            self.assertEqual((service, path, interface), (*legacy, legacy[0]))
        self.assertEqual(flow_platform.power_profiles_endpoint(query), legacy)

    def test_no_power_service(self):
        def query(*args):
            raise FileNotFoundError('busctl')
        with self.assertRaisesRegex(RuntimeError, 'Power Profiles'):
            flow_platform.power_profiles_endpoint(query)

    def test_gnome_settings(self):
        with patch.dict('os.environ', {'XDG_CURRENT_DESKTOP': 'ubuntu:GNOME'}, clear=True), patch('shutil.which', return_value='/usr/bin/gnome-control-center'):
            self.assertEqual(flow_platform.keyboard_settings_command(), ('gnome-control-center', 'keyboard'))

    def test_install_is_opt_in_for_thermal(self):
        home = Path('/home/test')
        args = (Path('/usr/bin/python3'), home / '.config', home / '.local/share')
        self.assertEqual(len(list(install.plan(False, False, None, *args))), 2)
        self.assertEqual(len(list(install.plan(False, True, None, *args))), 3)
        self.assertEqual(len(list(install.plan(True, False, None, *args))), 1)
        self.assertIn('permissions 987', list(install.plan(True, True, 987, *args))[-1][1])

    def test_desktop_autostart_replaces_user_unit(self):
        files = list(install.plan(False, False, None, '/usr/bin/python3',
                                  Path('/home/test/.config'), Path('/home/test/.local/share'),
                                  xdg_autostart=True))
        self.assertEqual(len(files), 2)
        self.assertEqual(files[1][0].parent.name, 'autostart')
        self.assertIn('--restore-peripherals', files[1][1])

    def test_systemd_quoting(self):
        self.assertEqual(install.quote('/home/有 空格 % $/flow-control.py'), '"/home/有 空格 %% $$/flow-control.py"')

    def test_arion_rejects_unrelated_disk(self):
        import flow_peripherals
        with patch.object(flow_peripherals, 'arion_bridge', return_value=None):
            with self.assertRaisesRegex(RuntimeError, 'Arion'):
                flow_peripherals._arion_sg_path('/dev/sdz')
