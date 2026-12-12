import json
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
        self.y = 2026
        for year, length in ((2026,365),):
            rows = [[12,12,12,12,0,0,0] for _ in range(length)]
            rows[-1] = [10,10,10,10,1,24,1]
            w.write(self.root/"daily.json", {str(year): rows})
            w.write(self.root/"hourly"/f"{year}-12.json", {"31":[[10]*24,[1]*24,1]})

    def fake(self, era=(), ifs=()):
        def get(src,start,end):
            return {date.fromisoformat(k):[[19 if src==w.ERA5 else 20]*24,[2]*24]
                    for k in (era if src==w.ERA5 else ifs)
                    if start<=date.fromisoformat(k)<=end}
        return get

    def test_cross_year_and_promotion(self):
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
        w.write(self.root/"daily.json", {"2028":[[0,0,0,0,0,0,0] for _ in range(n)]})
        f = self.fake(era=["2028-02-29"],ifs=["2028-03-01"])
        result=w.refresh(self.root,date(2028,3,2),f)
        self.assertEqual(result["appended"],2)
        self.assertIn("29",w.read(self.root/"hourly"/"2028-02.json"))
        self.assertIn("01",w.read(self.root/"hourly"/"2028-03.json"))

    def test_no_append_past_gap_and_no_downgrade(self):
        f=self.fake(era=["2027-01-02"],ifs=["2026-12-31"])
        got=w.refresh(self.root,date(2027,1,3),f)
        self.assertEqual(got["waiting"],2)
        self.assertEqual(got["appended"],0)
        self.assertEqual(w.read(self.root/"daily.json")["2026"][-1][4],1)

    def test_provider_failure_does_not_write(self):
        path=self.root/"daily.json"
        before=path.read_bytes()
        def broken(src,start,end):
            if src==w.IFS:
                raise TimeoutError()
            return {date(2026,12,31):[[19]*24,[0]*24]}
        with self.assertRaises(TimeoutError):
            w.refresh(self.root,date(2027,1,2),broken)
        self.assertEqual(path.read_bytes(),before)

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


if __name__=="__main__":
    unittest.main()
