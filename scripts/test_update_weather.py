from operator import setitem
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import update_weather as w


class Refresh(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def seed(self, year=2026, length=365, provisional_last=True):
        rows, months = [], {}
        for i in range(length):
            d = date(year, 1, 1) + i * w.DAY
            source = int(provisional_last and i == length - 1)
            temp = 10 if source else 12
            rows.append([temp, temp, temp, temp, source, 24*source, source])
            month = months.setdefault(f"{d:%Y-%m}", {})
            month[f"{d.day:02}"] = [[temp]*24, [source]*24, source]
        w.write(self.root/"daily.json", {str(year): rows})
        for key, month in months.items():
            w.write(self.root/"hourly"/(key+".json"), month)

    def snapshot(self):
        return {p: p.read_bytes() for p in self.root.rglob("*.json")}

    def fake(self, era=(), ifs=()):
        def get(src,start,end):
            return {date.fromisoformat(k):[[19 if src==w.ERA5 else 20]*24,[2]*24]
                    for k in (era if src==w.ERA5 else ifs)
                    if start<=date.fromisoformat(k)<=end}
        return get

    def test_cross_year_and_promotion(self):
        self.seed()
        first = w.refresh(self.root,date(2027,1,3),self.fake(
            era=["2026-12-31"],ifs=["2027-01-01","2027-01-02","2027-01-03"]))
        self.assertEqual(first, {"appended":2,"replaced":1,"through":"2027-01-02","waiting":0})
        self.assertEqual(w.read(self.root/"daily.json")["2027"][0],[20,20,20,20,1,48,1])
        self.assertEqual(w.read(self.root/"hourly"/"2026-12.json")["31"][2],0)
        f = self.fake(era=["2027-01-01"],ifs=["2027-01-02"])
        second=w.refresh(self.root,date(2027,1,3),f)
        self.assertEqual(second["replaced"],1)
        self.assertEqual(w.read(self.root/"daily.json")["2027"][0],[19,19,19,19,0,48,0])
        self.assertEqual(w.read(self.root/"hourly"/"2027-01.json")["01"],[[19]*24,[2]*24,0])
        self.assertEqual(w.refresh(self.root,date(2027,1,3),f)["replaced"],0)

    def test_cross_month_with_leap_day(self):
        n=(date(2028,2,29)-date(2028,1,1)).days
        self.seed(2028, n, provisional_last=False)
        f = self.fake(era=["2028-02-29"],ifs=["2028-03-01"])
        result=w.refresh(self.root,date(2028,3,2),f)
        self.assertEqual(result["appended"],2)
        self.assertIn("29",w.read(self.root/"hourly"/"2028-02.json"))
        self.assertIn("01",w.read(self.root/"hourly"/"2028-03.json"))

    def test_no_append_past_gap_and_no_downgrade(self):
        self.seed()
        f=self.fake(era=["2027-01-02"],ifs=["2026-12-31"])
        got=w.refresh(self.root,date(2027,1,3),f)
        self.assertEqual(got["waiting"],2)
        self.assertEqual(got["appended"],0)
        self.assertEqual(w.read(self.root/"daily.json")["2026"][-1][4],1)

    def test_provider_failure_does_not_write(self):
        self.seed()
        path=self.root/"daily.json"
        before=path.read_bytes()
        def broken(src,start,end):
            if src==w.IFS:
                raise TimeoutError()
            return {date(2026,12,31):[[19]*24,[0]*24]}
        with self.assertRaises(TimeoutError):
            w.refresh(self.root,date(2027,1,2),broken)
        self.assertEqual(path.read_bytes(),before)

    def test_invalid_archive_blocks_update_before_fetch_or_write(self):
        def unexpected_fetch(*args):
            self.fail("A damaged archive must stop before fetching new data")

        cases = {
            "missing day": lambda m: m.pop("01"),
            "missing hour": lambda m: m["12"][0].pop(),
            "wrong temperature": lambda m: setitem(m["09"][0], 12, 100),
            "wrong rain total": lambda m: setitem(m["06"][1], 1, 3),
            "wrong source": lambda m: setitem(m["08"], 2, 1),
            "extra day": lambda m: m.update({"32": m["01"]}),
        }
        for name, corrupt in cases.items():
            with self.subTest(case=name):
                self.seed()
                path = self.root/"hourly"/"2026-01.json"  # outside the refresh window
                month = w.read(path)
                corrupt(month)
                w.write(path, month)
                before = self.snapshot()
                with self.assertRaises(ValueError):
                    w.refresh(self.root, date(2027, 1, 2), unexpected_fetch)
                self.assertEqual(self.snapshot(), before)

    def test_invalid_new_day_does_not_partially_promote_old_data(self):
        self.seed()
        before = self.snapshot()
        def get(src, start, end):
            return {day: [[10]*24, [2]*(24 if day.year == 2026 else 23)]
                    for day in w.dates(start, end)}
        with self.assertRaises(ValueError):
            w.refresh(self.root, date(2027, 1, 2), get)
        self.assertEqual(self.snapshot(), before)

    def test_pending_era5_keeps_both_ifs_series(self):
        self.seed()
        before = self.snapshot()
        d = date(2026, 12, 31)
        times = [f"{d}T{i:02}:00" for i in range(24)] + ["2027-01-01T00:00"]
        payload = {
            "utc_offset_seconds": 28800,
            "hourly_units": {"temperature_2m": "°C", "precipitation": "mm"},
            "hourly": {"time": times, "temperature_2m": [2]*25,
                       "precipitation": [0]*24 + [None]},
        }

        def get(src, start, end):
            self.assertEqual(src, w.ERA5)
            return dict(w.parse_hourly(payload, start, end))

        self.assertEqual(w.refresh(self.root, d+w.DAY, get)["replaced"], 0)
        self.assertEqual(self.snapshot(), before)
        payload["hourly"]["precipitation"][-1] = 1.23
        self.assertEqual(w.refresh(self.root, d+w.DAY, get)["replaced"], 1)
        self.assertEqual(w.read(self.root/"daily.json")["2026"][-1],
                         [20, 20, 20, 20, 0, 123, 0])
        self.assertEqual(w.read(self.root/"hourly"/"2026-12.json")["31"],
                         [[20]*24, [0]*23 + [123], 0])

    def test_midnight_alignment_and_partial_data(self):
        d=date(2028,2,29)
        hours=[f"{d}T{i:02}:00" for i in range(24)]+["2028-03-01T00:00"]
        obj={"utc_offset_seconds":28800,"hourly_units":{"temperature_2m":"°C","precipitation":"mm"},
             "hourly":{"time":hours, "temperature_2m":list(range(25)),
                       "precipitation":[999]+[0]*23+[2.37]}}
        t,r=dict(w.parse_hourly(obj,d,d))[d]
        self.assertEqual(t[-1],230)
        self.assertEqual(sum(r),237)
        obj["hourly"]["precipitation"][-1]=None
        self.assertFalse(dict(w.parse_hourly(obj,d,d)))

    def test_snow_water_equivalent_units_and_last_hour(self):
        d = date(2028, 2, 29)
        h = {"time": [f"{d}T{i:02}:00" for i in range(24)] + [f"{d+w.DAY}T00:00"],
             "precipitation": [0.9, 0.3]+[0]*22+[1.7],
             "snowfall_water_equivalent": [0.8, 0.1]+[0]*22+[1.2]}
        payload = {"hourly":h, "utc_offset_seconds":28800,
                   "hourly_units":{"precipitation":"mm","snowfall_water_equivalent":"mm"}}
        pr, snow = dict(w.parse_snowfall(payload, d, d))[d]
        self.assertEqual(pr, [30]+[0]*22+[170])
        self.assertEqual(snow, [10]+[0]*22+[120])
        h["snowfall_water_equivalent"][-1] = None
        self.assertFalse(dict(w.parse_snowfall(payload,d,d)))
        payload["hourly_units"]["snowfall_water_equivalent"] = "cm"
        with self.assertRaises(ValueError):
            dict(w.parse_snowfall(payload,d,d))

    def test_snow_sparse_zeros_rounding_and_inconsistent_data(self):
        self.seed(length=5, provisional_last=False)
        def snow(src, start, end):
            self.assertEqual(src, w.ERA5)
            pr = [0]*24
            return {start: [pr, [0]*24], start+w.DAY: [pr, [10]+[0]*23],
                    start+2*w.DAY: [pr, [0]*23+[11]],  # >0.1 mm larger than total
                    start+3*w.DAY: [[1]*24, [0]*24]}  # totals differ; no final day
        when = date(2026,1,6)
        before = self.snapshot()
        w.refresh(self.root, when, self.fake(), write_data=False, get_snow=snow)
        self.assertEqual(self.snapshot(), before)
        w.refresh(self.root, when, self.fake(), get_snow=snow)
        sf = w.read(self.root/"snowfall.json")
        self.assertEqual(sf["days"], {"2026-01-02":[0,[0]*24,w.ERA5]})
        self.assertEqual(sf["rounding"], {"2026-01-02":[[0,10]]})
        self.assertEqual(sf["missing"], ["2026-01-03","2026-01-04","2026-01-05"])
        def retry(src,start,end):
            self.assertEqual(start,date(2026,1,3))
            self.assertEqual(end,date(2026,1,5))
            return {day:[[0]*24,[0]*24] for day in w.dates(start,end)}
        w.refresh(self.root, when, self.fake(), get_snow=retry)
        sf = w.read(self.root/"snowfall.json")
        self.assertEqual(sf["missing"], [])
        self.assertEqual(sf["rounding"], {"2026-01-02":[[0,10]]})
        before = self.snapshot()
        w.refresh(self.root, when, self.fake(), get_snow=lambda *args:self.fail("unexpected fetch"))
        self.assertEqual(self.snapshot(),before)

    def test_snow_promotion_new_year_and_outage(self):
        self.seed()
        sf_path = self.root/"snowfall.json"
        w.write(sf_path, {"from":"2026-01-01","through":"2026-12-31","unit":"0.01 mm",
                          "days":{"2026-12-31":[24,[1]*24,w.IFS]},
                          "rounding":{"2026-12-31":[[23,11]]},"missing":[]})
        def snow(src,start,end):
            if src == w.ERA5:
                raise TimeoutError("temporary SWE outage")
            self.assertEqual(start, date(2027,1,1))
            return {start:[[2]*24,[1]+[0]*22+[2]]}
        get = self.fake(era=["2026-12-31"], ifs=["2027-01-01"])
        result = w.refresh(self.root,date(2027,1,2),get,get_snow=snow)
        self.assertEqual(result["replaced"], 1)
        self.assertEqual(result["appended"], 1)
        sf = w.read(sf_path)
        self.assertEqual(sf["missing"],["2026-12-31"])
        self.assertEqual(sf["through"],"2027-01-01")
        self.assertEqual(sf["rounding"], {})
        self.assertEqual(sf["days"], {"2027-01-01":[3,[1]+[0]*22+[2],w.IFS]})
        def recovered(src,start,end):
            self.assertEqual(src,w.ERA5)
            return {day:[[2]*24,[2]*24] for day in w.dates(start,end)}
        w.refresh(self.root,date(2027,1,2),self.fake(era=["2027-01-01"]),get_snow=recovered)
        sf = w.read(sf_path)
        self.assertEqual(sf["missing"],[])
        self.assertEqual(sf["days"], {k:[48,[2]*24,0] for k in ["2026-12-31","2027-01-01"]})

    def test_invalid_snow_blocks_writes(self):
        self.seed(length=1)
        for row in ([24,[1]*24,0], [23,[1]*23,1], [0,[1]*24,1], [48,[2]*24,1]):
            with self.subTest(row=row):
                w.write(self.root/"snowfall.json", {"unit":"0.01 mm","from":"2026-01-01",
                        "through":"2026-01-01","missing":[],"days":{"2026-01-01":row},"rounding":{}})
                before = self.snapshot()
                with self.assertRaises(ValueError):
                    w.refresh(self.root,date(2026,1,2),self.fake(era=["2026-01-01"]))
                self.assertEqual(self.snapshot(),before)


if __name__=="__main__":
    unittest.main()
