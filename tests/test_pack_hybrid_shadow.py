import importlib.util
from pathlib import Path
import unittest

spec = importlib.util.spec_from_file_location('pack_hybrid_shadow',
    Path(__file__).resolve().parents[1] / 'release-sidecars/pack_hybrid_shadow.py')
hybrid = importlib.util.module_from_spec(spec)
spec.loader.exec_module(hybrid)


class HybridShadow(unittest.TestCase):
    def test_rejects_missing_features_and_too_few_days(self):
        row = {'battery_temp_c':20, 'outside_temp_c':10, 'inside_temp_c':15,
               'battery_level':40, 'speed_kmh':0, 'charge_input_kw':0,
               'charger_power_kw':0, 'climate_on':0, 'preconditioning':0,
               'battery_heater_on':0, 'plugged_in':0,'shift_state':'P',
               'charging_state':'Disconnected','target_ts':1000,'actual_value':19}
        self.assertIsNone(hybrid.features({**row,'outside_temp_c':None}))
        self.assertIsNone(hybrid.fit([row]*120))
        rows = [{**row,'target_ts':1000+(i//15)*86400+i*60} for i in range(120)]
        artifact = hybrid.fit(rows)
        self.assertEqual(artifact['rows'], 120)
        self.assertAlmostEqual(artifact['retention'], .1)

    def test_independent_session_and_regime_checks(self):
        base = 1000
        rows = [{'issued_at':base+i*86400,'session_start':base+i*86400,'regime':'passive',
                 'incumbent_c':30,'physical_c':32,'persistence_c':31,'residual_c':34,
                 'actual_c':34} for i in range(21)]
        self.assertEqual(hybrid.summarize(rows)['status'],'qualified_shadow')
        rows[0]['regime'] = 'moving'
        self.assertEqual(hybrid.summarize(rows)['status'],'review_degradation')
        for row in rows:
            row['session_start'] = base
        self.assertEqual(hybrid.summarize(rows)['status'],'collecting')
