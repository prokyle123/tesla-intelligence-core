import unittest

from ghost_tesla_ai.readiness_now_v2 import score_measured
from ghost_tesla_ai.winter_shared_score_v1 import score_projected


class ReadinessCurves(unittest.TestCase):
    def test_score_parity_and_deductions_across_operating_grid(self):
        for limited in (False, True):
            for pack_f in range(-40, 121, 2):
                previous = -1
                for soc in range(101):
                    row = {
                        "battery_level": soc,
                        "battery_temp_c": (pack_f - 32) / 1.8,
                        "battery_heater_no_power": limited,
                    }
                    now = score_measured(row)
                    departure = score_projected(soc, pack_f, None, row)
                    score = now["score"]
                    breakdown = now["score_breakdown"]
                    case = (limited, pack_f, soc)
                    self.assertEqual(score, departure["score"], case)
                    self.assertGreaterEqual(score, previous, case)
                    self.assertLessEqual(score, breakdown["policy_ceiling"]["score"], case)
                    self.assertAlmostEqual(
                        score + sum(item["penalty"] for item in breakdown["active_penalties"]),
                        100,
                        places=2,
                        msg=case,
                    )
                    previous = score

    def test_critical_limits(self):
        for soc, pack_f, limited, ceiling in (
            (5, 70, False, 15), (100, 20, False, 54.9),
            (100, 32, False, 74.9), (100, 32, True, 54.9),
            (100, 70, True, 74.9),
        ):
            with self.subTest(soc=soc, pack_f=pack_f, limited=limited):
                result = score_measured({
                    "battery_level": soc,
                    "battery_temp_c": (pack_f - 32) / 1.8,
                    "not_enough_power_to_heat": limited,
                })
                self.assertLessEqual(result["score"], ceiling)
                self.assertNotEqual(result["state"], "READY")


if __name__ == "__main__":
    unittest.main()
