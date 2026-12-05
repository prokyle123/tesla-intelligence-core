"""Check that stable packaging includes the research UI and scheduled maintenance."""
from pathlib import Path
import subprocess
import unittest

ROOT = Path(__file__).resolve().parents[1]


class PackageTests(unittest.TestCase):
    def test_version_agrees_with_pinned_bootstrap(self):
        version = (ROOT / 'VERSION').read_text().strip()
        self.assertRegex(version, r'^2\.0\.0(?:-preview\.\d+)?$')
        self.assertIn(f'tag=v{version}', (ROOT / 'scripts/fetch-release.sh').read_text())

    def test_research_assets_and_worker_entry_points(self):
        for name in ('index.html', 'network.js', 'platform.js', 'center.js', 'live.js', 'theater.js'):
            self.assertTrue((ROOT / 'ghost_tesla_ai/research_lab/assets' / name).is_file(), name)
        for name in ('engine.py', 'bridge.py', 'desktop_acceptance.py', 'particle_cuda.py', 'discovery.py'):
            self.assertTrue((ROOT / 'research-worker/lab' / name).is_file(), name)

    def test_maintenance_units_reference_versioned_entry_points(self):
        for name, module in {
            'ghost-tessie-history': 'tessie_reconcile',
            'ghost-preconditioning-shadow': 'preconditioning_shadow',
            'ghost-research-lab-live': 'research_lab.live_pi',
        }.items():
            with self.subTest(unit=name):
                unit = (ROOT / 'systemd/templates' / f'{name}.service.in').read_text()
                timer = (ROOT / 'systemd/templates' / f'{name}.timer.in').read_text()
                self.assertIn(f' -m ghost_tesla_ai.{module}', unit)
                self.assertIn(f'Unit={name}.service', timer)
                self.assertTrue((ROOT / 'ghost_tesla_ai' / (module.replace('.', '/') + '.py')).is_file())

    def test_installer_shell_sources_parse(self):
        for path in [ROOT / name for name in ('install.sh', 'update.sh', 'uninstall.sh')]:
            subprocess.run(['bash', '-n', path], check=True)
