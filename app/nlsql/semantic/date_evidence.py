"""支持的中文日期语法；不能确定连续区间时交给日期选择器。

对照 ride-nl2sql-java 的 DateEvidence.java：
- 支持 2026年8月、2026年8月1日、8月1日至8月7日、ISO 日期、季度、全年；
- 支持 今天/昨天/本月/上月；
- 离散日期、排除条件、无法连成区间的写法一律返回 None。

业务今天固定为 2026-10-08，与 policy.txt 保持一致。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, timedelta
from typing import List, Optional

TODAY = date(2026, 10, 8)

_DATE = re.compile(r"(?:(\d{4})年)?(?:(\d{1,2})月)?(\d{1,2})日")
_MONTH = re.compile(r"(?:(\d{4})年)?(\d{1,2})月")
_ISO = re.compile(r"(?<!\d)\d{4}-\d{2}-\d{2}(?!\d)")
_QUARTER = re.compile(r"(?:(\d{4})年)?第([一二三四1-4])季度")
_ANNUAL = re.compile(r"(\d{4})年(?:全年|整年)")
_EXCLUDE = re.compile(r"日和|日、|日及|不要|排除|不含|不包括")
_CONNECTOR = re.compile(r"至|到|—|~|～|-")
_ISO_CONNECTOR = re.compile(r"至|到|/|~|～")


@dataclass(frozen=True)
class Range:
    """左闭右开的自然日期区间，与计划里的 start/end 直接比较。"""

    start: date
    end: date

    def matches(self, plan) -> bool:
        return self.start.isoformat() == plan.start and self.end.isoformat() == plan.end


def parse(text: Optional[str]) -> Optional[Range]:
    if not text:
        return None
    try:
        return _read(re.sub(r"\s+", "", text))
    except (ValueError, OverflowError):
        return None


def _add_months(value: date, months: int) -> date:
    total = value.month - 1 + months
    year = value.year + total // 12
    month = total % 12 + 1
    return date(year, month, 1)


def _read(text: str) -> Optional[Range]:
    # 离散日期和排除条件不能压成一个连续区间。
    if _EXCLUDE.search(text):
        return None

    year, month = TODAY.year, TODAY.month
    dates: List[date] = []
    previous_end = -1
    for match in _DATE.finditer(text):
        if previous_end >= 0 and not _CONNECTOR.fullmatch(text[previous_end:match.start()]):
            return None
        year = int(match.group(1)) if match.group(1) else year
        month = int(match.group(2)) if match.group(2) else month
        dates.append(date(year, month, int(match.group(3))))
        previous_end = match.end()
    if dates:
        return _interval(dates)

    previous_end = -1
    for match in _ISO.finditer(text):
        if previous_end >= 0 and not _ISO_CONNECTOR.fullmatch(text[previous_end:match.start()]):
            return None
        dates.append(date.fromisoformat(match.group()))
        previous_end = match.end()
    if dates:
        return _interval(dates)

    relative = [word for word in ("今天", "昨天", "本月", "上月") if word in text]
    if len(relative) > 1:
        return None
    for word in relative:
        first_of_month = TODAY.replace(day=1)
        if word == "今天":
            return Range(TODAY, TODAY + timedelta(days=1))
        if word == "昨天":
            start = TODAY - timedelta(days=1)
            return Range(start, start + timedelta(days=1))
        if word == "本月":
            start = first_of_month
        else:  # 上月
            start = _add_months(first_of_month, -1)
        return Range(start, _add_months(start, 1))

    quarter = _QUARTER.search(text)
    if quarter:
        label = quarter.group(2)
        if label in "一二三四":
            number = "一二三四".index(label) + 1
        else:
            number = int(label)
        quarter_year = int(quarter.group(1)) if quarter.group(1) else year
        start = date(quarter_year, number * 3 - 2, 1)
        return Range(start, _add_months(start, 3))

    dates = []
    previous_end = -1
    for match in _MONTH.finditer(text):
        if previous_end >= 0 and not _CONNECTOR.fullmatch(text[previous_end:match.start()]):
            return None
        year = int(match.group(1)) if match.group(1) else year
        dates.append(date(year, int(match.group(2)), 1))
        previous_end = match.end()
    if dates:
        if len(dates) > 2 or dates[0] > dates[-1]:
            return None
        return Range(dates[0], _add_months(dates[-1], 1))

    annual = _ANNUAL.search(text)
    if annual:
        start = date(int(annual.group(1)), 1, 1)
        return Range(start, _add_months(start, 12))

    return None


def _interval(dates: List[date]) -> Optional[Range]:
    if len(dates) > 2 or dates[0] > dates[-1]:
        return None
    return Range(dates[0], dates[-1] + timedelta(days=1))
