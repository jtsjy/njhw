# Nanjing historical weather · 南京历史气象

南京城区附近。下面的 CSV 与离线 HTML 是截至 2026-12-08 的存档；在线图表从 2008-01-01 起滚动更新，结束日期以网页为准。

- [逐日气温](data/daily-temperature.csv)：6,917 天，NOAA 南京站实测、ERA5 与近期 IFS 分列。
- [逐小时气温和降水](data/hourly-weather.csv)：166,008 小时。包含 ERA5 与独立的近期 IFS 列。
- [站点质量标志](data/station-quality-flags.csv) 和 [按年覆盖统计](data/annual-coverage.csv)。
- [数据来源、字段和缺测说明](DATA.md)。

下载仓库到本地，用浏览器打开 `njhw.html`，无需联网。月图有温度 K 线和向下伸的逐日降水蓝柱；年图包含日最高／日最低及 31 天局部拟合。

空白不等于 0。逐小时降水是格点估计，而非雨量计实测；近期 IFS 不用于 ERA5 年度拟合。详细口径及来源以 DATA.md 为准。

Online version: [Nanjing Historical Weather](https://jtsjy.github.io/njhw/). The website and chart assets are in `site/`.


## 在线数据自动更新

- GitHub Actions 每天北京时间约 10:37 检查，也可在 Actions 手动运行。只更新 `site/njhw-data/`；有有效改动才提交，同一次工作流发布 Pages。
- 按北京时间的完整自然日取数。温度用 00:00–23:00 的 24 个整点，降水取 01:00 到次日 00:00 的前一小时累计。先取 ERA5；还缺的完整新日先用 IFS。已有 IFS 的日期等同一天的 ERA5 温度、降水都齐了，再整天替换，统一更新日表和小时表。
- 新月份自动新增小时 JSON，新年份自动新增日表键。跳过未齐的当前日、不会越过断档写入，也不会把缺测当 0。取数或校验报错时不会提交。ERA5 近实时部分可能仍是 ERA5T。
