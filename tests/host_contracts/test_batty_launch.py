"""Batty provider launch boundaries over real private X11 and D-Bus."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'third_party/kilix-apps/config'))
from kilix_sdk import bus_platform, bus_supervision, xapp


class BattyLaunchTests(unittest.TestCase):
    def test_private_child_route_bus_and_lifetime(self):
        with tempfile.TemporaryDirectory(prefix='bt-host-contract-') as directory:
            root = Path(directory)
            runtime = root / 'runtime'
            runtime.mkdir(mode=0o700)
            output = root / 'child.json'
            env = {key: value for key, value in os.environ.items()
                   if not key.startswith(('BATTY', 'KITTY', 'KILIX', 'PLEB', 'GPU_TERMINAL', 'DBUS'))}
            env.update(KILIX_STORAGE_HOME=directory, KILIX_SESSION_HOME=directory,
                       XDG_RUNTIME_DIR=str(runtime), KILIX_HOST_CLIP='0',
                       BATTY_CONTROL='/nonexistent/control',
                       BATTY_CONTROL_DIR='/nonexistent/registry',
                       BATTY_SESSION_DIR='/nonexistent/owners')
            with patch.dict(os.environ, env, clear=True):
                with xapp.XAppSession('host-contract-'+str(os.getpid()), 64, 48) as session:
                    session.start_xvfb()
                    child = session.launch_app([sys.executable, '-c',
                        'import os,json,time; from pathlib import Path; '
                        'Path('+repr(str(output))+').write_text(json.dumps(dict(os.environ))); time.sleep(30)'],
                        isolate_bus=True)
                    deadline = time.monotonic()+5
                    while not output.exists() and child.poll() is None and time.monotonic()<deadline:
                        time.sleep(.02)
                    values = json.loads(output.read_text())
                    self.assertFalse(any(name.startswith('BATTY_') for name in values))
                    self.assertEqual(values['DISPLAY'], session.display)
                    self.assertEqual(values['KILIX_PRIVATE_XAPP'], '1')
                    self.assertTrue(values['DBUS_SESSION_BUS_ADDRESS'].startswith('unix:'))
                    import dbus
                    peer = dbus.bus.BusConnection(values['DBUS_SESSION_BUS_ADDRESS'])
                    try:
                        driver = peer.get_object('org.freedesktop.DBus', '/org/freedesktop/DBus')
                        daemon_pid = driver.GetConnectionUnixProcessID(
                            'org.freedesktop.DBus', dbus_interface='org.freedesktop.DBus')
                        self.assertEqual(daemon_pid, int(values['DBUS_SESSION_BUS_PID']))
                    finally:
                        peer.close()
                    # Registry v1 requires the provider to parent both processes.
                    # The private-bus wait owner parents this application.
                    self.assertIsNone(session._capture_publication)
                self.assertIsNotNone(child.poll())
                self.assertFalse(Path('/proc', values['DBUS_SESSION_BUS_PID']).exists())

    def test_direct_child_capture_lifetime(self):
        with tempfile.TemporaryDirectory(prefix='bt-host-capture-') as directory:
            env = dict(KILIX_STORAGE_HOME=directory, KILIX_SESSION_HOME=directory,
                       XDG_RUNTIME_DIR=directory, PLEB_DESKTOP_DISPLAY=':65000')
            with patch.dict(os.environ, env):
                with xapp.XAppSession('capture-contract', 64, 48) as session:
                    session.start_xvfb()
                    child = session.launch_app([sys.executable, '-c', 'import time; time.sleep(30)'],
                                               clipboard=False)
                    publication = session._capture_publication
                    self.assertIsNotNone(publication)
                    record = json.loads(publication.path.read_text())
                    self.assertEqual(record['app_pid'], child.pid)
                    self.assertEqual(record['display'], session.display)
                    path = publication.path
                self.assertFalse(path.exists())
                self.assertIsNotNone(child.poll())

    def test_installation_plans_match_both_sdks(self):
        plans = []
        for root in (ROOT/'third_party/kilix-apps', ROOT/'third_party/kilix-desktop/src'):
            sdk = root/'config/kilix_sdk'
            bus_platform.validate_source_delivery(sdk)
            plan = json.loads(subprocess.check_output(
                [sys.executable, '-I', str(root/'scripts/install-private-bus-supervisor.py'), '--plan']))
            self.assertIn(bus_supervision.installed_program(sdk), [item['target'] for item in plan])
            self.assertEqual(len(plan), 6)
            plans.append(plan)
        self.assertEqual(*plans)

    def test_desktop_and_apps_use_identical_host_modules(self):
        for name in ('xapp', 'clipboard', 'browser_portals', 'portal_bridge',
                     'notifications', 'accessibility_bus', 'capture_registry'):
            relative = Path('config/kilix_sdk') / (name+'.py')
            self.assertEqual((ROOT/'third_party/kilix-apps'/relative).read_bytes(),
                             (ROOT/'third_party/kilix-desktop/src'/relative).read_bytes())
