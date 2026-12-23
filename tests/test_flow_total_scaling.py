"""Unit tests for MP-F total-flow resolution scaling and volume conversion."""

import os
import unittest
import xml.etree.ElementTree as ET

from flow_scaling import (
    ACCUM_FLOW_RESO_FACTORS,
    DEFAULT_ACCUM_FLOW_RESO_FACTOR,
    LITERS_PER_FT3,
    LITERS_PER_GAL,
    apply_accum_resolution,
    convert_flow_total_units,
    convert_volume,
    format_total_flow,
    parse_isdu_uint8,
    simulate_raw_flow_total,
    volume_unit_for_flow_unit,
)


REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
IODD_NS = {"io": "http://www.io-link.com/IODD/2010/10"}
MPF_IODD_FILES = [
    os.path.join(
        REPO_ROOT,
        "iodd_files/extracted_KEYENCE_MP-F_IO-Link_V1_0/KEYENCE_MP-F_IO-Link_V1_0",
        name,
    )
    for name in (
        "KEYENCE-MP-F10-20230410-IODD1.1.xml",
        "KEYENCE-MP-F20-20230410-IODD1.1.xml",
        "KEYENCE-MP-F80-20230410-IODD1.1.xml",
    )
]


def _text_map(root):
    texts = {}
    for node in root.findall(".//io:ExternalTextCollection/io:PrimaryLanguage/io:Text", IODD_NS):
        texts[node.get("id")] = node.get("value")
    return texts


class TestMpfIoddAccumulatedFlow(unittest.TestCase):
    def test_all_mpf_iodds_define_total_flow_and_resolution(self):
        for path in MPF_IODD_FILES:
            with self.subTest(iodd=os.path.basename(path)):
                self.assertTrue(os.path.isfile(path), path)
                tree = ET.parse(path)
                root = tree.getroot()
                texts = _text_map(root)

                flow_total_pd = None
                for item in root.findall(".//io:ProcessDataIn//io:RecordItem", IODD_NS):
                    name = item.find("io:Name", IODD_NS)
                    if name is not None and name.get("textId") == "TI_PDIn1FlowTotal":
                        flow_total_pd = item
                        break
                self.assertIsNotNone(flow_total_pd)
                self.assertEqual(flow_total_pd.get("bitOffset"), "128")
                datatype = flow_total_pd.find("io:SimpleDatatype", IODD_NS)
                self.assertEqual(datatype.get("{http://www.w3.org/2001/XMLSchema-instance}type"), "IntegerT")
                self.assertEqual(datatype.get("bitLength"), "32")
                self.assertEqual(texts.get("TI_PDIn1FlowTotal"), "Accumulated Flow")
                self.assertIsNone(datatype.get("gradient"))

                idx_2008 = root.find(".//io:Variable[@index='2008']", IODD_NS)
                idx_2009 = root.find(".//io:Variable[@index='2009']", IODD_NS)
                self.assertIsNotNone(idx_2008)
                self.assertIsNotNone(idx_2009)
                self.assertEqual(texts.get(idx_2008.find("io:Name", IODD_NS).get("textId")), "Reso_Instant.Flow")
                self.assertEqual(texts.get(idx_2009.find("io:Name", IODD_NS).get("textId")), "Reso_Accumulated Flow")
                self.assertEqual(idx_2009.get("defaultValue"), "0")

                reso_2008 = [
                    texts[sv.find("io:Name", IODD_NS).get("textId")]
                    for sv in idx_2008.findall("./io:Datatype/io:SingleValue", IODD_NS)
                ]
                reso_2009 = [
                    texts[sv.find("io:Name", IODD_NS).get("textId")]
                    for sv in idx_2009.findall("./io:Datatype/io:SingleValue", IODD_NS)
                ]
                self.assertEqual(reso_2008, ["0.01", "0.1", "1"])
                self.assertEqual(reso_2009, ["0.001", "0.01", "0.1", "1"])

                # IO-Link IODD has no standalone index 3012; Flow unit is index 3000 subindex 13.
                self.assertIsNone(root.find(".//io:Variable[@index='3012']", IODD_NS))
                idx_3000 = root.find(".//io:Variable[@index='3000']", IODD_NS)
                self.assertIsNotNone(idx_3000)
                flow_unit_item = None
                for item in idx_3000.findall(".//io:RecordItem", IODD_NS):
                    if item.get("subindex") == "13":
                        flow_unit_item = item
                        break
                self.assertIsNotNone(flow_unit_item)
                self.assertEqual(
                    texts.get(flow_unit_item.find("io:Name", IODD_NS).get("textId")),
                    "Flow unit",
                )


class TestAccumulatedFlowResolution(unittest.TestCase):
    def test_resolution_map_matches_iodd(self):
        self.assertEqual(ACCUM_FLOW_RESO_FACTORS[0], 0.001)
        self.assertEqual(ACCUM_FLOW_RESO_FACTORS[1], 0.01)
        self.assertEqual(ACCUM_FLOW_RESO_FACTORS[2], 0.1)
        self.assertEqual(ACCUM_FLOW_RESO_FACTORS[3], 1.0)
        self.assertEqual(DEFAULT_ACCUM_FLOW_RESO_FACTOR, 0.001)

    def test_raw_counts_scale_by_resolution(self):
        self.assertAlmostEqual(apply_accum_resolution(123456, 0.001), 123.456)
        self.assertAlmostEqual(apply_accum_resolution(123456, 0.01), 1234.56)
        self.assertAlmostEqual(apply_accum_resolution(123456, 0.1), 12345.6)
        self.assertAlmostEqual(apply_accum_resolution(123456, 1.0), 123456.0)

    def test_default_resolution_used_when_missing(self):
        self.assertAlmostEqual(apply_accum_resolution(2500), 2.5)

    def test_simulation_round_trip_keeps_engineering_total(self):
        raw = simulate_raw_flow_total(321.5)
        self.assertAlmostEqual(raw, 321500.0)
        self.assertAlmostEqual(apply_accum_resolution(raw), 321.5)

    def test_parse_isdu_uint8(self):
        self.assertEqual(parse_isdu_uint8(b"\x02"), 2)
        self.assertEqual(parse_isdu_uint8(2), 2)
        self.assertIsNone(parse_isdu_uint8(None))
        self.assertIsNone(parse_isdu_uint8(b""))


class TestVolumeUnitConversion(unittest.TestCase):
    def test_display_unit_follows_flow_rate_unit(self):
        self.assertEqual(volume_unit_for_flow_unit("L/min"), "L")
        self.assertEqual(volume_unit_for_flow_unit("CFM"), "ft³")

    def test_liter_cubic_foot_gallon_conversions(self):
        self.assertAlmostEqual(convert_volume(LITERS_PER_FT3, "L", "ft³"), 1.0)
        self.assertAlmostEqual(convert_volume(1.0, "ft³", "L"), LITERS_PER_FT3)
        self.assertAlmostEqual(convert_volume(LITERS_PER_GAL, "L", "gal"), 1.0)
        self.assertAlmostEqual(convert_volume(1.0, "gal", "L"), LITERS_PER_GAL)
        self.assertAlmostEqual(convert_volume(1.0, "gal", "ft³"), LITERS_PER_GAL / LITERS_PER_FT3)

    def test_scale_total_flow_from_ft3_and_gal(self):
        # Previously these were no-ops because conversion targeted L/min / CFM.
        liters_from_ft3 = convert_flow_total_units(2.0, rescale=True, scale_from="ft³", flow_unit="L/min")
        self.assertAlmostEqual(liters_from_ft3, 2.0 * LITERS_PER_FT3)

        liters_from_gal = convert_flow_total_units(10.0, rescale=True, scale_from="gal", flow_unit="L/min")
        self.assertAlmostEqual(liters_from_gal, 10.0 * LITERS_PER_GAL)

        ft3_from_gal = convert_flow_total_units(10.0, rescale=True, scale_from="gal", flow_unit="CFM")
        self.assertAlmostEqual(ft3_from_gal, (10.0 * LITERS_PER_GAL) / LITERS_PER_FT3)

    def test_native_liters_convert_to_display_volume_unit(self):
        self.assertAlmostEqual(
            convert_flow_total_units(28.316846592, rescale=False, scale_from="", flow_unit="CFM"),
            1.0,
        )
        self.assertAlmostEqual(
            convert_flow_total_units(100.0, rescale=False, scale_from="gal", flow_unit="L/min"),
            100.0,
        )

    def test_format_uses_volume_unit(self):
        self.assertEqual(format_total_flow(12.3, "L", 0.001), "12.300 L")
        self.assertTrue(format_total_flow(1.0, "ft³", 0.001).endswith(" ft³"))
        self.assertNotIn("/min", format_total_flow(1.0, "L", 0.001))
        self.assertNotIn("CFM", format_total_flow(1.0, "ft³", 0.001))


if __name__ == "__main__":
    unittest.main()
