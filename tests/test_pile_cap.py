import json
import unittest

from oif.pile_cap import PileCapInputError, calculate_pile_cap


def bending(moment=100):
    return {"moment_kn_m": moment, "width_mm": 1000, "effective_depth_mm": 500,
            "steel_area_mm2": 1000, "concrete_rb_mpa": 14.5,
            "steel_rs_mpa": 350, "xi_r": 0.6}


def shear(shear_kn=100):
    return {"shear_kn": shear_kn, "inclined_moment_kn_m": 30,
            "width_mm": 1000, "effective_depth_mm": 500, "projection_mm": 1000,
            "concrete_rb_mpa": 14.5, "concrete_rbt_mpa": 1.05,
            "steel_area_mm2": 1000, "steel_rs_mpa": 350,
            "anchorage_verified": True}


def punching(force=500, corner=False):
    contours = {"closed": {"perimeter_mm": 4000}}
    if corner:
        contours["open"] = {"perimeter_mm": 2000}
    return {"net_force_kn": force, "concrete_rbt_mpa": 1,
            "effective_depth_x_mm": 500, "effective_depth_y_mm": 500,
            "contours": contours, "no_transverse_reinforcement": True,
            "moments_and_eccentricity_zero": True}


class PileCapTests(unittest.TestCase):
 def test_full_set_is_serializable_and_checks_three_failure_modes(self):
    result = calculate_pile_cap({"bending_x": bending(), "bending_y": bending(200),
                                 "shear_x": shear(), "shear_y": shear(1000),
                                 "column_punching": punching(),
                                 "corner_pile_punching": punching(1100, corner=True)})
    assert result["status"] == "fail"
    assert result["checks"]["bending_x"]["status"] == "pass"
    assert result["checks"]["bending_y"]["status"] == "fail"
    assert result["checks"]["shear_x"]["status"] == "pass"
    assert result["checks"]["shear_y"]["status"] == "fail"
    assert result["checks"]["column_punching"]["capacity_kn"] == 2000
    assert result["checks"]["corner_pile_punching"]["capacity_kn"] == 1000
    assert result == json.loads(json.dumps(result))


 def test_missing_input_and_unsupported_geometry_do_not_pass(self):
    result = calculate_pile_cap({"bending_x": {"moment_kn_m": 100},
                                 "corner_pile_punching": {**punching(corner=True),
                                                           "moments_and_eccentricity_zero": False}})
    assert result["status"] == "not_calculated"
    assert "width_mm" in result["checks"]["bending_x"]["missing"]
    assert result["checks"]["corner_pile_punching"]["status"] == "not_calculated"


 def test_corner_pile_with_verified_contour_moments_can_pass_conservatively(self):
    item = punching(100, corner=True)
    item["moments_and_eccentricity_zero"] = False
    item["contour_moments_include_eccentricity"] = True
    for contour in item["contours"].values():
        contour.update(moment_x_kn_m=10, moment_y_kn_m=10,
                       section_modulus_x_mm2=1_000_000,
                       section_modulus_y_mm2=1_000_000)
    result = calculate_pile_cap({"corner_pile_punching": item})
    assert result["checks"]["corner_pile_punching"]["status"] == "pass"


 def test_bending_beyond_xi_r_requires_another_method(self):
    result = calculate_pile_cap({"bending_x": {**bending(), "xi_r": 0.01}})
    assert result["checks"]["bending_x"]["status"] == "not_calculated"


 def test_inclined_shear_requires_anchor_confirmation(self):
    result = calculate_pile_cap({"shear_x": {**shear(), "anchorage_verified": False}})
    assert result["checks"]["shear_x"]["status"] == "not_calculated"


 def test_corner_pile_requires_both_contours(self):
    with self.assertRaisesRegex(PileCapInputError, "contours"):
        calculate_pile_cap({"corner_pile_punching": {**punching(corner=True),
                                                     "contours": {"closed": {"perimeter_mm": 4000}}}})


 def test_nonfinite_and_nonpositive_values_are_rejected(self):
    with self.assertRaises(PileCapInputError):
        calculate_pile_cap({"bending_x": {**bending(), "width_mm": float("nan")}})
    with self.assertRaises(PileCapInputError):
        calculate_pile_cap({"column_punching": {**punching(), "net_force_kn": -1}})
