#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""اختبارات وحدات صغيرة دون شبكة ودون إعادة حساب كاملة.

تشغيل: python -m unittest discover -s tests -v
اختبارات الاستخراج/المقاطع تُتخطى إن غابت المكتبات الجغرافية.
"""
import importlib.util
import sys
import unittest
from datetime import date
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "update_data.py"
spec = importlib.util.spec_from_file_location("update_data", SCRIPT)
ud = importlib.util.module_from_spec(spec)
sys.modules["update_data"] = ud
spec.loader.exec_module(ud)


class TestEncoding(unittest.TestCase):
    def test_roundtrip_delta1e5(self):
        coords = [(31.53, 31.44), (31.53123, 31.44111), (31.84, 31.52)]
        enc = ud.encode_line(coords)
        self.assertEqual(enc[:2], [3153000, 3144000])
        back = ud.decode_line(enc)
        for (lon, lat), (lon2, lat2) in zip(coords, back):
            self.assertAlmostEqual(lon, lon2, places=5)
            self.assertAlmostEqual(lat, lat2, places=5)

    def test_single_point(self):
        self.assertEqual(ud.decode_line(ud.encode_line([(30.0, 31.0)])),
                         [(30.0, 31.0)])


class TestMonths(unittest.TestCase):
    def test_shift_and_bounds(self):
        self.assertEqual(ud.shift_month("2026-01", -1), "2025-12")
        self.assertEqual(ud.shift_month("2026-12", 1), "2027-01")
        self.assertEqual(ud.month_bounds("2026-02"),
                         (date(2026, 2, 1), date(2026, 2, 28)))
        months = ud.last_n_months(date(2026, 12, 29))
        self.assertEqual(len(months), 12)
        self.assertEqual(months[0], "2026-12")
        self.assertEqual(months[-1], "2026-01")

    def test_prune_keeps_12(self):
        existing = ["2025-11", "2025-12", "2026-01", "2026-12"]
        self.assertEqual(ud.months_to_prune(existing, date(2026, 12, 29)),
                         ["2025-11", "2025-12"])

    def test_month_final_rules(self):
        today = date(2027, 1, 5)
        full = {"complete": True, "end": "2026-12-31",
                "sectors": {s.id: {"status": "valid"} for s in ud.SECTORS}}
        self.assertTrue(ud.month_is_final(full, "2026-12", today))
        # غطّى حتى آخر 7 أيام وكل القطاعات موجودة: نهائي دون إعادة حساب
        near = dict(full, complete=False, end="2026-12-27")
        self.assertTrue(ud.month_is_final(near, "2026-12", today))
        early = dict(full, complete=False, end="2026-12-10")
        self.assertFalse(ud.month_is_final(early, "2026-12", today))
        # الشهر الحالي لا يكون نهائيًا أبدًا
        self.assertFalse(ud.month_is_final(full, "2027-01", today))
        self.assertFalse(ud.month_is_final(None, "2026-11", today))

    def test_backfill_plan_bounded_and_prioritised(self):
        today = date(2026, 12, 29)
        plan = ud.plan_backfill({}, today, max_sector_months=7)
        self.assertEqual(len(plan), 7)               # حد آمن
        self.assertTrue(all(m == "2026-11" for m, _ in plan))  # السابق أولًا
        # شهر سابق نهائي: ينتقل للذي قبله، ولا يعيد قطاعات صالحة
        meta = {"2026-11": {"complete": True, "end": "2026-11-30",
                            "sectors": {s.id: {"status": "valid"}
                                        for s in ud.SECTORS}},
                "2026-10": {"complete": False, "end": "2026-10-31",
                            "sectors": {ud.SECTORS[0].id: {"status": "valid"}}}}
        plan2 = ud.plan_backfill(meta, today, max_sector_months=3)
        self.assertTrue(all(m == "2026-10" for m, _ in plan2))
        self.assertNotIn(ud.SECTORS[0].id, [s for _, s in plan2])


class TestMonthChoice(unittest.TestCase):
    def test_validate_month_choice(self):
        today = date(2026, 12, 29)
        self.assertEqual(ud.validate_month_choice("2026-01", today),
                         "2026-01")
        self.assertEqual(ud.validate_month_choice("2026-12", today),
                         "2026-12")
        for bad in (None, "", "2026-1", "2026/01", "2026-13",
                    "2027-01", "2025-12"):
            with self.assertRaises(ValueError, msg=repr(bad)):
                ud.validate_month_choice(bad, today)

    def test_parse_args_month_mode(self):
        month = ud.month_key(ud.cairo_today())
        cfg = ud.parse_args(["--mode", "month", "--month", month,
                             "--sector", "burullus-damietta"])
        self.assertEqual(cfg.mode, "month")
        self.assertEqual(cfg.month, month)
        self.assertEqual(cfg.sector_ids, ["burullus-damietta"])
        with self.assertRaises(SystemExit):
            ud.parse_args(["--mode", "month"])  # بلا شهر
        with self.assertRaises(SystemExit):
            ud.parse_args(["--mode", "weekly", "--month", "2026-01"])

    def test_prune_keeps_archive_transect_pairs(self):
        import json
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            store = ud.DataStore(Path(tmp))
            store.months_dir.mkdir(parents=True)
            store.transects_dir.mkdir(parents=True)
            for name in ("2026-12__2026-11", "2026-12__2026-01",
                         "2026-01__2025-12"):
                (store.transects_dir / f"{name}.json").write_text(
                    json.dumps({"transects": []}))
            removed = store.prune(date(2026, 12, 29))
            self.assertIn("2026-01__2025-12.json", removed)
            self.assertTrue(store.transects_path(
                "2026-12", "2026-01").exists())
            index = store.build_index(date(2026, 12, 29))
            self.assertIn("2026-12__2026-01", index["transects"])
            self.assertIn("2026-12__2026-11", index["transects"])


class TestTriageAndSelection(unittest.TestCase):
    def _item(self, iid, dt, cloud):
        return {"id": iid,
                "properties": {"datetime": dt, "eo:cloud_cover": cloud},
                "assets": {"B03": {}, "B08": {}, "SCL": {}},
                "geometry": None}

    def test_triage_rejects(self):
        sector = ud.SECTORS[0]
        items = [self._item("A", "2026-12-20T08:00:00Z", 10),
                 self._item("B", "2026-12-21T08:00:00Z", 90),
                 self._item("C", "2026-12-22T08:00:00Z", 5)]
        out = ud.triage_items(items, sector, {"C": {"reason": "x"}})
        self.assertEqual([t.ok for t in out], [True, False, False])
        self.assertEqual(out[2].reason, "rejected_before")

    def test_monthly_selection_diversifies_days(self):
        items = [self._item(f"S{i}", f"2026-12-{10 + i // 3:02d}T08:00:00Z",
                            5 + i) for i in range(9)]
        chosen = ud.select_monthly_scenes(items, cap=3)
        days = {ud.item_datetime(c).date() for c in chosen}
        self.assertEqual(len(days), 3)


class TestWriteIfChanged(unittest.TestCase):
    def test_volatile_keys_do_not_rewrite(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "x.json"
            self.assertTrue(ud.write_json_if_changed(
                path, {"a": 1, "generatedAt": "t1"}))
            self.assertFalse(ud.write_json_if_changed(
                path, {"a": 1, "generatedAt": "t2"}))
            self.assertTrue(ud.write_json_if_changed(
                path, {"a": 2, "generatedAt": "t2"}))


@unittest.skipUnless(ud.HAS_GEO, "المكتبات الجغرافية غير مثبتة")
class TestExtractionSynthetic(unittest.TestCase):
    """بحر شمالًا/يابسة جنوبًا + بحيرة داخلية: يجب حذف البحيرة."""

    def test_main_sea_only(self):
        import numpy as np
        sector = ud.SECTORS_BY_ID["burullus-damietta"]
        grid = ud.SectorGrid(sector, resolution=50)
        ndwi = np.full((grid.height, grid.width), -0.5, dtype="float32")
        # البحر شمال الخط المرجعي المفصل (lat أكبر من lat المرجع عند lon)
        cols = np.arange(grid.width)
        rows = np.arange(grid.height)
        xs = grid.transform.c + (cols + 0.5) * grid.transform.a
        ys = grid.transform.f + (rows + 0.5) * grid.transform.e
        lon_grid, lat_grid = grid.to_lonlat.transform(
            *np.meshgrid(xs, ys))
        ref_lon = [pt[0] for pt in sector.reference]
        ref_lat = [pt[1] for pt in sector.reference]
        ndwi[lat_grid > np.interp(lon_grid, ref_lon, ref_lat)] = 0.5
        # بحيرة داخلية في الجنوب
        h, w = grid.height, grid.width
        ndwi[int(h * 0.75):int(h * 0.85), int(w * 0.4):int(w * 0.6)] = 0.5
        valid = np.ones_like(ndwi, dtype=bool)
        ext = ud.extract_shoreline(ndwi, valid, grid)
        self.assertTrue(ext.lines_utm)
        # لا مقطع حول البحيرة (جنوبًا بعيدًا عن المرجعي)
        for line in ext.lines_utm:
            self.assertLess(line.distance(grid.ref_utm),
                            ud.STRIP_HALF_WIDTH_M)

    def test_transect_nsm_sign(self):
        sector = ud.SECTORS_BY_ID["bardawil-arish"]
        idx = list(ud.SECTORS_BY_ID).index("bardawil-arish")
        # خطان مستقيمان: الحالي شمال السابق بـ ~0.001 درجة (~111م بحرًا)
        prev = [(33.65, 31.168), (33.80, 31.128)]
        cur = [(33.65, 31.169), (33.80, 31.129)]

        def entry(coords):
            return {"status": "warning", "uncertaintyM": 10.0,
                    "lines": [ud.encode_line(coords)]}

        rows = ud.compute_transects(idx, sector, entry(cur), entry(prev), 10)
        self.assertGreater(len(rows), 10)
        self.assertTrue(all(r[0] == idx for r in rows))
        self.assertTrue(all(80 < r[6] < 140 for r in rows))  # ترسيب موجب
        summary = ud.nsm_summary(rows, 30)
        self.assertEqual(summary["transects"], len(rows))

    def test_pair_transects_single_sector_merge(self):
        """شهر مختار لقطاع واحد: مقاطع باقي القطاعات تبقى، وملخص
        nsm لشهر حالي لا يُكتب فوقه بمقارنة أبعد من الشهر السابق."""
        import json
        import tempfile
        today = date(2026, 12, 29)
        sector_id = "bardawil-arish"
        idx = list(ud.SECTORS_BY_ID).index(sector_id)
        prev = [(33.65, 31.168), (33.80, 31.128)]
        cur = [(33.65, 31.169), (33.80, 31.129)]

        def entry(coords):
            return {"status": "warning", "uncertaintyM": 10.0,
                    "lines": [ud.encode_line(coords)], "nsm": None}

        with tempfile.TemporaryDirectory() as tmp:
            store = ud.DataStore(Path(tmp))
            store.save_month("2026-01", ud.month_payload(
                "2026-01", today, {sector_id: entry(prev)}))
            dec = entry(cur)
            dec["nsm"] = {"medianM": -2.0, "transects": 5}
            store.save_month("2026-12", ud.month_payload(
                "2026-12", today, {sector_id: dec}))
            store.transects_dir.mkdir(parents=True, exist_ok=True)
            other = [0, 0, 2500000, 3150000, 2500000, 3150000, 1.0]
            store.transects_path("2026-12", "2026-01").write_text(
                json.dumps({"currentMonth": "2026-12",
                            "comparisonMonth": "2026-01",
                            "spacingM": 200, "transects": [other]}))
            cfg = ud.RunConfig(mode="month", month="2026-01",
                               sector_ids=[sector_id],
                               data_dir=Path(tmp))
            count = ud.update_pair_transects(
                store, cfg, "2026-12", "2026-01", today, [sector_id])
            saved = json.loads(store.transects_path(
                "2026-12", "2026-01").read_text())
            self.assertEqual(count, len(saved["transects"]))
            self.assertIn(other, saved["transects"])  # قطاع آخر باقٍ
            self.assertTrue(any(r[0] == idx
                                for r in saved["transects"]))
            dec_after = store.load_month("2026-12")["sectors"][sector_id]
            self.assertEqual(dec_after["nsm"]["medianM"], -2.0)

    def test_reference_covers_published_december_lines(self):
        """المرجع المفصل يجب أن يغطي خطوط ديسمبر المنشورة؛ مرجع
        anchor/mid التقريبي كان يبعد كيلومترات ففشلت بوابة الجودة."""
        import json
        data = json.loads((SCRIPT.parent.parent / "data" / "months"
                           / "2026-12.json").read_text())
        for sector in ud.SECTORS:
            grid = ud.SectorGrid(sector, resolution=50)
            lines = [grid.line_from_lonlat(ud.decode_line(x))
                     for x in data["sectors"][sector.id]["lines"]]
            ratio, _gaps, _samples = ud.assess_gaps(lines, grid, "x")
            self.assertGreater(ratio, 0.85, sector.id)


if __name__ == "__main__":
    unittest.main()
