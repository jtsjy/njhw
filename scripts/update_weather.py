"""Refresh only the online Nanjing chart data; archival CSVs are immutable."""
from __future__ import annotations

import argparse
from datetime import date, datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
import json
import math
import os
import re
import sys
import tempfile
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import urlopen
from zoneinfo import ZoneInfo

ZONE = ZoneInfo("Asia/Shanghai")
DAY = timedelta(days=1)
ERA5, IFS = 0, 1
DATA = Path(__file__).resolve().parents[1] / "site" / "njhw-data"
ENDPOINT = "https://archive-api.open-meteo.com/v1/archive"


def dates(start, end):
    return (start + i * DAY for i in range((end-start).days + 1))


def valid(value, lo, hi):
    return type(value) in (float, int) and math.isfinite(value) and lo <= value <= hi


def scale(value, factor):
    return int((Decimal(str(value)) * factor).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def parse_hourly(payload, start, end):
    if payload.get("utc_offset_seconds") != 28800:
        raise ValueError("Unexpected API timezone; expected UTC+08")
    units = payload["hourly_units"]
    if (units.get("temperature_2m"), units.get("precipitation")) != ("°C", "mm"):
        raise ValueError("Unexpected API units")
    h = payload["hourly"]
    ts, temps, rain = (h[k] for k in ("time", "temperature_2m", "precipitation"))
    if not (ts and len(ts) == len(temps) == len(rain) == len(set(ts))):
        raise ValueError("Invalid hourly time series")
    values = dict(zip(ts, zip(temps, rain)))
    for d in dates(start, end):
        slots = [f"{d.isoformat()}T{i:02}:00" for i in range(24)]
        temp = [values.get(k, (None, None))[0] for k in slots]
        # The API gives the PRECEDING hour's precipitation at a timestamp.
        # Day D uses D 01:00 ... D+1 00:00 for rain and D 00:00 ... D 23:00 for temperature.
        pr = [values.get(k, (None, None))[1] for k in slots[1:] + [f"{d+DAY}T00:00"]]
        if all(valid(v, -70, 65) for v in temp) and all(valid(v, 0, 500) for v in pr):
            yield d, [[scale(v, 10) for v in temp], [scale(v, 100) for v in pr]]


def parse_snowfall(payload, start, end):
    """Select the same 24 ending timestamps as precipitation, not snow depth (cm)."""
    units = payload["hourly_units"]
    if (payload.get("utc_offset_seconds") != 28800 or units.get("precipitation") != "mm"
            or units.get("snowfall_water_equivalent") != "mm"):
        raise ValueError("Unexpected snowfall timezone or units")
    h = payload["hourly"]
    ts, pr, snow = (h[k] for k in ("time", "precipitation", "snowfall_water_equivalent"))
    if not (ts and len(ts) == len(pr) == len(snow) == len(set(ts))):
        raise ValueError("Invalid hourly snow time series")
    values = dict(zip(ts, zip(pr, snow)))
    for d in dates(start, end):
        slots = [f"{d}T{i:02}:00" for i in range(1,24)] + [f"{d+DAY}T00:00"]
        pairs = [values.get(k, (None, None)) for k in slots]
        if all(valid(v, 0, 500) for pair in pairs for v in pair):
            yield d, [[scale(v, 100) for v in series] for series in zip(*pairs)]


def fetch(source, start, end, *, snow=False):
    model = {ERA5:"era5", IFS:"ecmwf_ifs"}[source]
    query = urlencode(dict(latitude=31.93, longitude=118.90, timezone="Asia/Shanghai",
        hourly="precipitation,snowfall_water_equivalent" if snow else "temperature_2m,precipitation",
        start_date=start, end_date=end+DAY, models=model))
    # Around Shanghai midnight the archive API may still enforce yesterday's UTC date.
    # Restrict only for this recognized response; unexpected 400s still fail the update.
    limited = end+DAY
    trimmed = False
    for attempt in range(3):
        url = f"{ENDPOINT}?{query}"
        try:
            with urlopen(url, timeout=45) as reply:
                payload = json.load(reply)
                grid = {ERA5:(32.0,119.0), IFS:(31.880491,118.91697)}[source]
                if any(not math.isclose(payload[k], v, abs_tol=.001)
                       for k, v in zip(("latitude","longitude"), grid)):
                    raise ValueError(f"Historical model grid changed: {model}; check consistency before replacing data")
                parse = parse_snowfall if snow else parse_hourly
                return dict(parse(payload, start, end))
        except HTTPError as exc:
            if exc.code == 400 and not trimmed:
                try:
                    reason = json.loads(exc.read()).get("reason", "")
                except (ValueError, TypeError):
                    reason = ""
                match = re.fullmatch(r"Parameter '(?:end_date|start_date)' is out of allowed range from \d{4}-\d{2}-\d{2} to (\d{4}-\d{2}-\d{2})",reason)
                if match:
                    allowed = date.fromisoformat(match[1])
                    if allowed <= start:
                        return {}  # not even next midnight is available
                    if allowed < limited:
                        query = query.replace("end_date="+limited.isoformat(),"end_date="+allowed.isoformat(),1)
                        trimmed = True
                        continue
            if exc.code != 429 and exc.code < 500:
                raise
            if attempt == 2:
                raise
        except (URLError, TimeoutError):
            if attempt == 2:
                raise
        time.sleep(2 ** (attempt + 1))
    raise RuntimeError("Unreachable fetch retry")


def read(p):
    return json.loads(p.read_text(encoding="utf-8"))


def write(p, value):
    p.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", dir=p.parent, encoding="utf-8", delete=False) as out:
        json.dump(value, out, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        out.write("\n")
    os.chmod(out.name, 0o644)
    os.replace(out.name, p)


def day_row(hours, d):
    """Derive daily temperature and precipitation from one 24-hour record."""
    if not isinstance(hours, list) or len(hours) != 3:
        raise ValueError(f"Invalid hourly record: {d}")
    temp, rain, source = hours
    if not (type(source) is int and source in (ERA5, IFS)
            and isinstance(temp, list) and isinstance(rain, list)
            and len(temp) == len(rain) == 24
            and all(type(t) is int and -700 <= t <= 650 for t in temp)
            and all(type(r) is int and 0 <= r <= 50000 for r in rain)):
        raise ValueError(f"Incomplete or invalid hourly record: {d}")
    return [temp[0], max(temp), min(temp), temp[-1], source, sum(rain), source]


def validate_archive(raw, months):
    """Reject missing, orphaned or inconsistent records before publishing."""
    if not isinstance(raw, dict) or not raw or any(not re.fullmatch(r"[0-9]{4}", y) for y in raw):
        raise ValueError("Invalid daily archive years")
    years = sorted(int(y) for y in raw)
    if years != list(range(years[0], years[-1]+1)):
        raise ValueError("Existing daily archive has a missing year")
    existing, counts = {}, {}
    for y in years:
        jan = date(y, 1, 1)
        rows = raw[str(y)]
        full = (date(y+1, 1, 1)-jan).days
        if (not isinstance(rows, list) or not 0 < len(rows) <= full
                or (y != years[-1] and len(rows) != full)):
            raise ValueError(f"Non-contiguous daily coverage: {y}")
        for i, row in enumerate(rows):
            d = jan + i * DAY
            key, k = f"{d:%Y-%m}", f"{d.day:02}"
            month = months.get(key)
            if not isinstance(month, dict) or k not in month:
                raise ValueError(f"Missing hourly day: {d}")
            if (not isinstance(row, list) or not all(type(x) is int for x in row)
                    or row != day_row(month[k], d)):
                raise ValueError(f"Daily/hourly archive disagrees on {d}")
            existing[d] = row
            counts[key] = counts.get(key, 0) + 1
    if set(counts) != set(months) or any(len(months[m]) != n for m, n in counts.items()):
        raise ValueError("Hourly archive contains extra months or days")
    return existing


def fetch_snowfall(source, start, end):
    return fetch(source, start, end, snow=True)


def validate_snowfall(snow, existing, months):
    """A missing date is unknown. Every other absent date in the range is verified zero."""
    if (not isinstance(snow, dict) or snow.get("unit") != "0.01 mm"
            or snow.get("from") != str(min(existing)) or snow.get("through") != str(max(existing))
            or not isinstance(snow.get("days"), dict) or not isinstance(snow.get("missing"), list)
            or not isinstance(snow.get("rounding"), dict)):
        raise ValueError("Invalid snowfall archive or date range")
    missing = snow["missing"]
    if (not all(isinstance(k, str) for k in missing)
            or missing != sorted(set(missing))
            or not (set(missing) | set(snow["days"])) <= {str(d) for d in existing}
            or set(missing) & set(snow["days"]) or not snow["rounding"].keys() <= snow["days"].keys()):
        raise ValueError("Invalid snowfall coverage")
    for k, entry in snow["days"].items():
        _, pr, src = months[k[:7]][k[-2:]]
        if (not isinstance(entry, list) or len(entry) != 3 or type(entry[2]) is not int
                or entry[2] != src or type(entry[0]) is not int or not isinstance(entry[1], list)
                or len(entry[1]) != 24
                or not all(type(s) is int and 0 <= s <= p for s,p in zip(entry[1],pr))
                or sum(entry[1]) != entry[0] or not (entry[0] or k in snow["rounding"])):
            raise ValueError(f"Invalid snowfall record: {k}")
        if k in snow["rounding"]:
            corrections = snow["rounding"][k]
            if not isinstance(corrections, list) or not corrections:
                raise ValueError(f"Invalid snowfall rounding metadata: {k}")
            previous = -1
            for pair in corrections:
                if (not isinstance(pair,list) or len(pair) != 2 or not all(type(n) is int for n in pair)
                        or not previous < pair[0] < 24 or not 0 < pair[1] - pr[pair[0]] <= 10
                        or entry[1][pair[0]] != pr[pair[0]]):
                    raise ValueError(f"Inconsistent raw snowfall: {k}")
                previous = pair[0]


def refresh_snowfall(old, existing, months, changed, get=fetch_snowfall):
    """Backfill by year; on normal runs retry gaps and replace only new or promoted days."""
    days = dict(old["days"]) if old else {}
    rounding = dict(old["rounding"]) if old else {}
    needed = set(changed) | {date.fromisoformat(k) for k in old["missing"]} if old else set(existing)
    missing = set()
    groups = {}
    for d in sorted(needed):
        days.pop(str(d), None)
        rounding.pop(str(d), None)
        missing.add(str(d))
        groups.setdefault((existing[d][6], d.year), []).append(d)
    for (src, _), group in groups.items():
        # Snow has its own request so an outage or late snow data does not stop the main chart.
        try:
            response = get(src, group[0], group[-1])
        except (URLError, TimeoutError, ValueError, KeyError, TypeError) as exc:
            print(f"Snowfall unavailable for {group[0]}..{group[-1]}: {exc}", file=sys.stderr)
            continue
        for d in group:
            k = str(d)
            if d not in response:
                continue
            pr, water = response[d]
            archived = months[k[:7]][k[-2:]][1]
            if pr != archived or len(water) != 24 or not all(
                    type(s) is int and 0 <= s <= p + 10 for s,p in zip(water,pr)):
                print(f"Snowfall inconsistent with archived precipitation on {k}", file=sys.stderr)
                continue
            missing.remove(k)
            if any(water):
                # Independent rounding of model variables can make SWE exceed total by 0.1 mm.
                # Retain raw values, including traces, but never stack more than total.
                corrections = [[h,s] for h,(s,p) in enumerate(zip(water,pr)) if s > p]
                if corrections:
                    rounding[k] = corrections
                shown = [min(s,p) for s,p in zip(water,pr)]
                days[k] = [sum(shown), shown, src]
    new = {"unit":"0.01 mm", "from":str(min(existing)), "through":str(max(existing)),
           "days":days, "rounding":rounding, "missing":sorted(missing)}
    validate_snowfall(new, existing, months)
    if missing:
        print(f"Snowfall pending for {len(missing)} day(s); retrying next run", file=sys.stderr)
    return new


def refresh(root, today, get=fetch, write_data=True, get_snow=None):
    daily_path = root / "daily.json"
    raw = read(daily_path)
    months = {p.stem: read(p) for p in (root / "hourly").glob("*.json")}
    existing = validate_archive(raw, months)
    snow_path = root / "snowfall.json"
    snow = read(snow_path) if snow_path.exists() else None
    if snow_path.exists():
        validate_snowfall(snow, existing, months)
    last = max(existing)
    end = min(today-DAY, last+31*DAY)   # bounded catch-up after a long outage
    if last > today-DAY:
        raise ValueError("Existing archive contains a future or incomplete day")
    provisional = [d for d,row in existing.items() if row[4] == IFS or row[6] == IFS]
    candidates = sorted({*provisional, *dates(last+DAY, end)})
    blocks = {}
    for d in candidates:
        blocks.setdefault((d.year,d.month),[]).append(d)
    official, fallback = {}, {}
    for group in blocks.values():
        official.update(get(ERA5,group[0],group[-1]))
        missing = [d for d in group if d not in existing and d not in official]
        if missing:
            fallback.update(get(IFS,missing[0],missing[-1]))
    changed_months, changed_days = set(), set()
    appended = replaced = 0
    through = last
    for d in candidates:
        if d in official:
            pair, src = official[d], ERA5
        elif d in fallback and d not in existing:
            pair, src = fallback[d], IFS
        else:
            if d not in existing:  # a later day's data is not appended across a gap
                break
            continue
        if d not in existing and d != through+DAY:
            raise ValueError("Attempt to append a non-contiguous date")
        hours = [*pair, src]
        new_row = day_row(hours, d)
        y, key, k = str(d.year), f"{d:%Y-%m}", f"{d.day:02}"
        month = months.setdefault(key, {})
        idx = (d-date(d.year, 1, 1)).days
        rows = raw.setdefault(y,[])
        if d in existing:
            rows[idx] = new_row
            replaced += 1
        else:
            if idx != len(rows) or k in month:
                raise ValueError(f"Cannot append {d} at expected calendar position")
            rows.append(new_row)
            through = d
            appended += 1
        month[k] = hours
        changed_months.add(key)
        changed_days.add(d)
    if changed_months:
        existing = validate_archive(raw, months)
    new_snow = snow
    if snow is not None or get_snow is not None:
        new_snow = refresh_snowfall(snow, existing, months, changed_days, get_snow or fetch_snowfall)
    if write_data:
        for key in sorted(changed_months):
            write(root/"hourly"/(key+".json"), months[key])
        if changed_months:
            write(daily_path, raw)
        if new_snow != snow:
            write(snow_path, new_snow)
    return {"appended": appended, "replaced": replaced, "through": through.isoformat(),
            "waiting": max(0, (today-DAY-through).days)}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--data-dir", type=Path, default=DATA)
    p.add_argument("--as-of", type=date.fromisoformat, default=datetime.now(ZONE).date())
    p.add_argument("--dry-run", action="store_true")
    args = p.parse_args()
    print(json.dumps(refresh(args.data_dir, args.as_of, write_data=not args.dry_run,
                             get_snow=fetch_snowfall)))


if __name__ == "__main__":
    main()
