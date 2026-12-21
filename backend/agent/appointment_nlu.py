"""Deterministic Korean appointment NLU: relative dates, times, and place text.

Pure, offline helpers used by the deterministic notification fallback.
All datetime outputs are timezone-naive local ISO strings (YYYY-MM-DDTHH:MM:SS).
"""

from __future__ import annotations

import calendar
import re
from datetime import date, datetime, timedelta
from typing import Any

from backend import routing

_WEEKDAY_INDEX = {"월": 0, "화": 1, "수": 2, "목": 3, "금": 4, "토": 5, "일": 6}
_PM_KEYWORDS = ("오후", "저녁", "밤", "낮", "점심", "퇴근 후", "야근")
_AM_KEYWORDS = ("오전", "새벽", "아침")
_PM_MARKERS = ("오후", "저녁", "밤", "낮", "점심", "퇴근", "야근")
_AM_MARKERS = ("오전", "새벽", "아침")

RESCHEDULE_MARKERS = (
    "바꿀",
    "바꿔",
    "변경",
    "옮기",
    "미뤄",
    "미루",
    "늦",
    "맞출",
    "맞춰",
    "말고",
    "당기",
    "앞당",
    "취소",
    "캔슬",
    "못 가",
    "못 갈",
    "못 만나",
)
NEW_APPOINTMENT_MARKERS = (
    "보자",
    "만나",
    "만나자",
    "만날까",
    "보기로",
    "만나기로",
    "모이기로",
    "약속 잡",
    "약속잡",
    "시간 돼",
    "시간 괜찮",
    "가능",
    "괜찮",
    "어때",
    "어떄",
    "될까",
    "하자",
    "잡자",
    "정하자",
    "한잔",
    "밥 먹",
    "저녁 먹",
    "점심 먹",
    "커피",
    "카페 가",
    "같이 가",
    "모이자",
    "모여",
    "볼까",
    "먹자",
    "가자",
    "놀자",
    "데리러",
    "픽업",
    "도착할게",
    "도착해",
    "갈게",
    "갈 거",
    "갈거",
    "출발할게",
    "출발",
    "와줘",
    "기다릴게",
)
GROUP_MARKERS = ("단톡", "동기", "그룹", "팀방", "모임방")
CHATTER_MARKERS = ("언제", "한번", "나중에", "담에", "ㅋㅋ", "ㅎㅎ")
EVENING_DURATION_KEYWORDS = ("저녁", "밥", "술", "만찬")

_APPOINTMENT_CUE_RE = re.compile(
    r"(?:보자|볼까|만나|만날|모이|모여|약속\s*잡|시간\s*(?:돼|괜찮|어때)|"
    r"가능(?:해|한|할)?|괜찮(?:아|을까|어)|어때|어떄|될까|하자|잡자|정하자|"
    r"먹자|가자|놀자|한잔|밥\s*먹|저녁\s*먹|점심\s*먹|커피|카페\s*가|"
    r"같이\s*가|보기로|만나기로|모이기로|하기로|데리러|픽업|"
    r"도착(?:할게|해|할\s*거|할거)|갈(?:게|거|것)|출발(?:할게|하자|해)|"
    r"와\s*줘|와줘|기다(?:려|릴게))"
)
_RESCHEDULE_CUE_RE = re.compile(
    r"(?:바꿀|바꿔|변경|옮기|미뤄|미루|늦게|늦어|늦을|지연|맞출|맞춰|말고|"
    r"당기|앞당|취소|캔슬|못\s*가|못\s*갈|못\s*만나|"
    r"늦게\s*갈|더\s*늦)"
)
_AFFIRMATIVE_RE = re.compile(
    r"^(?:응+|어+|네+|넵+|예+|오케이|오케|오키|ㅇㅋ+|콜|좋아|좋아요|그래|그래요|알겠어|알겠어요|"
    r"그렇게\s*하자|그렇게\s*해|그때\s*봐|그때\s*보자|거기서\s*보자|거기서|거기|그곳|오전|오후|아침|저녁|밤|낮|점심)[!?.~\s]*$"
)

_DATE_ISO_RE = re.compile(r"(\d{4})-(\d{1,2})-(\d{1,2})")
_DATE_MD_RE = re.compile(r"(\d{1,2})\s*월\s*(\d{1,2})\s*일")
_DATE_SLASH_RE = re.compile(r"(?<!\d)(\d{1,2})\s*/\s*(\d{1,2})(?!\d)")
_DATE_WEEK_RE = re.compile(
    r"(이번\s*주|다음\s*주|이번주|다음주|담주|차주)?\s*(월|화|수|목|금|토|일)(?:요일|욜)"
)
_DATE_DAY_RE = re.compile(
    r"(?<![0-9월])(이번\s*달|이번\s*월|다음\s*달|다음\s*월|담\s*달|담\s*월|차\s*달|차\s*월)?\s*"
    r"(\d{1,2})\s*일(?!\s*(?:뒤|후|있다가|이따가|이따))"
)
_RELATIVE_DAY_RE = re.compile(
    r"(\d{1,3}|하루|이틀|사흘|나흘|닷새|엿새|이레|여드레|아흐레|열흘|일주일|한\s*주|두\s*주)\s*"
    r"(?:뒤|후|있다가|이따가|이따)"
)
_RELATIVE_MIN_RE = re.compile(
    r"(?<![가-힣0-9])(\d{1,3}|한|두|세|네|다섯|여섯|일곱|여덟|아홉|열)\s*분\s*(?:뒤|후|있다가|이따가|이따)"
)
_RELATIVE_HOUR_RE = re.compile(
    r"(?<![가-힣0-9])(\d{1,2}|한|두|세|네|다섯|여섯|일곱|여덟|아홉|열)\s*시간\s*(?:뒤|후|있다가|이따가|이따)"
)

_MERIDIEM_GROUP = r"(오전|오후|새벽|아침|저녁|밤|낮|점심)"
_TIME_RANGE_RE = re.compile(
    _MERIDIEM_GROUP + r"?\s*"
    r"(\d{1,2})\s*(?:시(?!간)|:)\s*(반|\d{1,2})?\s*(?:분)?"
    r"\s*(?:~|부터|에서|-|–|부터는)\s*"
    + _MERIDIEM_GROUP + r"?\s*"
    r"(\d{1,2})\s*(?:시(?!간)|:)\s*(반|\d{1,2})?\s*(?:분)?"
    r"(?:\s*까지)?"
)
_TIME_SINGLE_RE = re.compile(
    _MERIDIEM_GROUP + r"?\s*"
    r"(\d{1,2})\s*(?:시(?!간)|:)\s*(반|\d{1,2})?\s*(?:분)?"
    r"(?:\s*(?:쯤|경|무렵|전|이후|까지|부터|넘어서))?"
)

_PLACE_SUFFIX = (
    r"(?:역|터미널|카페|커피|식당|맛집|학교|대학교|캠퍼스|공원|병원|의원|약국|마트|시장|"
    r"술집|호프|펍|바|노래방|영화관|극장|공항|정류장|출구|건물|빌딩|타워|백화점|아울렛|몰|"
    r"플라자|프라자|광장|거리|성당|교회|절|사찰|도서관|서점|문고|분식|치킨|피자|고기집|고깃집|"
    r"국밥|라멘|초밥|베이커리|브런치|은행|우체국|미술관|박물관|공연장|체육관|수영장|헬스장|"
    r"당구장|볼링장|PC방|아파트|오피스텔|주차장)"
)
_KNOWN_PLACE_ALIASES = (
    "교보문고",
    "영풍문고",
    "알라딘",
    "스타벅스",
    "투썸플레이스",
    "투썸",
    "메가커피",
    "빽다방",
    "컴포즈커피",
    "이디야",
    "파리바게뜨",
    "뚜레쥬르",
    "던킨",
    "맥도날드",
    "버거킹",
    "롯데리아",
    "서브웨이",
    "CGV",
    "메가박스",
    "롯데시네마",
    "이마트",
    "홈플러스",
    "롯데마트",
    "코스트코",
    "다이소",
    "올리브영",
    "AK플라자",
    "신세계백화점",
    "롯데백화점",
    "천안터미널",
    "종합터미널",
    "천안역",
    "아산역",
    "두정동",
    "불당동",
    "성정동",
    "쌍용동",
    "청수동",
    "구성동",
    "백석동",
)
_PLACE_STOP_TOKENS = {
    "우리",
    "내",
    "거기",
    "여기",
    "어디",
    "너",
    "나",
    "지금",
    "오늘",
    "내일",
    "모레",
    "글피",
    "이따",
    "낼",
    "시간",
    "약속",
    "저녁",
    "점심",
    "아침",
    "오후",
    "오전",
    "밤",
    "새벽",
    "낮",
    "같이",
    "다시",
    "먼저",
    "잠깐",
    "조금",
    "보자",
    "만나",
    "만나자",
    "볼까",
    "갈게",
    "갈거",
    "늦게",
    "출발",
    "도착",
    "근처",
    "앞",
    "뒤",
    "옆",
    "쪽",
    "부근",
    "방향",
    "출구",
    "입구",
    "안",
    "밖",
    "그때",
    "그거",
    "이거",
    "저거",
    "거기서",
    "여기서",
}
_LEADING_NOISE_TOKENS = (
    "우리",
    "나",
    "너",
    "내",
    "그",
    "이",
    "저",
    "오늘",
    "내일",
    "모레",
    "저녁",
    "점심",
    "아침",
    "같이",
    "경무",
    "야",
    "아",
)


_KOREAN_HOUR_WORDS = {
    "한": 1,
    "두": 2,
    "세": 3,
    "네": 4,
    "다섯": 5,
    "여섯": 6,
    "일곱": 7,
    "여덟": 8,
    "아홉": 9,
    "열": 10,
    "열한": 11,
    "열두": 12,
}
_KOREAN_MINUTE_WORDS = {
    "오분": 5,
    "십분": 10,
    "십오분": 15,
    "이십분": 20,
    "이십오분": 25,
    "삼십분": 30,
    "삼십오분": 35,
    "사십분": 40,
    "사십오분": 45,
    "오십분": 50,
    "오십오분": 55,
}
_KOREAN_QUANTITY_WORDS = {
    "한": 1,
    "두": 2,
    "세": 3,
    "네": 4,
    "다섯": 5,
    "여섯": 6,
    "일곱": 7,
    "여덟": 8,
    "아홉": 9,
    "열": 10,
}
_KOREAN_HOUR_RE = re.compile(
    r"(" + "|".join(sorted(_KOREAN_HOUR_WORDS, key=len, reverse=True)) + r")\s*시(?!간)"
)
_KOREAN_MINUTE_RE = re.compile(
    r"(" + "|".join(sorted(_KOREAN_MINUTE_WORDS, key=len, reverse=True)) + r")"
)


def normalize_korean_hours(text: str) -> str:
    """Replace Korean time words like '여섯시' / '삼십분' with digits for parsing."""
    raw = str(text or "")

    def _replace_hour(match: re.Match[str]) -> str:
        return f"{_KOREAN_HOUR_WORDS[match.group(1)]}시"

    def _replace_minute(match: re.Match[str]) -> str:
        return f"{_KOREAN_MINUTE_WORDS[match.group(1)]}분"

    raw = _KOREAN_HOUR_RE.sub(_replace_hour, raw)
    return _KOREAN_MINUTE_RE.sub(_replace_minute, raw)


def extract_meridiem(text: str) -> str:
    """Return explicit AM/PM hints contained in text, or '' when absent."""
    raw = str(text or "")
    if any(k in raw for k in _PM_MARKERS):
        return "PM"
    if any(k in raw for k in _AM_MARKERS):
        return "AM"
    return ""


def has_appointment_cue(text: str) -> bool:
    return bool(_APPOINTMENT_CUE_RE.search(str(text or "")))


def has_reschedule_cue(text: str) -> bool:
    return bool(_RESCHEDULE_CUE_RE.search(str(text or "")))


def is_affirmative(text: str) -> bool:
    return bool(_AFFIRMATIVE_RE.match(str(text or "").strip()))


def _as_date(value: str | date | datetime) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return datetime.fromisoformat(str(value)[:10]).date()


def resolve_base_date(notification: dict[str, Any], fallback: str | None = None) -> str:
    """Use the notification timestamp's local date, falling back to today."""
    raw = str((notification or {}).get("timestamp") or "")
    match = re.match(r"(\d{4}-\d{2}-\d{2})", raw)
    if match:
        try:
            return datetime.fromisoformat(match.group(1)).strftime("%Y-%m-%d")
        except ValueError:
            pass
    if fallback:
        return fallback
    from backend import db

    return db.today_str()


def parse_date(text: str, base_date: str | date | datetime) -> str | None:
    """Parse an absolute or relative Korean date expression into YYYY-MM-DD."""
    raw = str(text or "")
    base = _as_date(base_date)

    iso = _DATE_ISO_RE.search(raw)
    if iso:
        try:
            return date(int(iso.group(1)), int(iso.group(2)), int(iso.group(3))).isoformat()
        except ValueError:
            return None

    md = _DATE_MD_RE.search(raw)
    if md:
        month, day = int(md.group(1)), int(md.group(2))
        candidate = _resolve_yearless(base, month, day)
        return candidate.isoformat() if candidate else None

    slash = _DATE_SLASH_RE.search(raw)
    if slash:
        month, day = int(slash.group(1)), int(slash.group(2))
        candidate = _resolve_yearless(base, month, day)
        return candidate.isoformat() if candidate else None

    relative_day = _RELATIVE_DAY_RE.search(raw)
    if relative_day:
        token = relative_day.group(1).replace(" ", "")
        day_words = {
            "하루": 1,
            "이틀": 2,
            "사흘": 3,
            "나흘": 4,
            "닷새": 5,
            "엿새": 6,
            "이레": 7,
            "여드레": 8,
            "아흐레": 9,
            "열흘": 10,
            "일주일": 7,
            "한주": 7,
            "두주": 14,
        }
        if token.isdigit():
            return (base + timedelta(days=int(token))).isoformat()
        if token in day_words:
            return (base + timedelta(days=day_words[token])).isoformat()

    if "내일모레" in raw or "내일 모레" in raw:
        return (base + timedelta(days=2)).isoformat()
    if "글피" in raw:
        return (base + timedelta(days=3)).isoformat()
    if "모레" in raw or "모래" in raw:
        return (base + timedelta(days=2)).isoformat()
    if any(k in raw for k in ("내일", "낼", "명일")):
        return (base + timedelta(days=1)).isoformat()
    if any(k in raw for k in ("오늘", "금일", "지금", "이따", "이따가", "당일")):
        return base.isoformat()

    monthly_day = re.search(r"(?:매월|매달|한\s*달\s*에\s*한\s*번)\s*(\d{1,2})\s*일", raw)
    if monthly_day:
        day = int(monthly_day.group(1))
        year, month = base.year, base.month
        for _ in range(14):
            last = calendar.monthrange(year, month)[1]
            if day <= last:
                candidate = date(year, month, day)
                if candidate >= base:
                    return candidate.isoformat()
            month += 1
            if month > 12:
                month = 1
                year += 1
        return None

    if "주말" in raw:
        monday = base - timedelta(days=base.weekday())
        if any(k in raw for k in ("다음", "담", "차")):
            target = monday + timedelta(days=12)
        else:
            delta = (5 - base.weekday()) % 7
            target = base + timedelta(days=delta)
        return target.isoformat()

    week = _DATE_WEEK_RE.search(raw)
    if week:
        prefix = (week.group(1) or "").replace(" ", "")
        weekday = _WEEKDAY_INDEX[week.group(2)]
        monday = base - timedelta(days=base.weekday())
        if prefix in ("다음주", "담주", "차주"):
            target = monday + timedelta(days=7 + weekday)
        elif prefix == "이번주":
            target = monday + timedelta(days=weekday)
            if target < base:
                target += timedelta(days=7)
        else:
            delta = (weekday - base.weekday()) % 7
            target = base + timedelta(days=delta)
        return target.isoformat()

    day_only = _DATE_DAY_RE.search(raw)
    if day_only:
        prefix = (day_only.group(1) or "").replace(" ", "")
        day = int(day_only.group(2))
        if prefix in ("다음달", "다음월", "담달", "담월", "차달", "차월"):
            year = base.year + (1 if base.month == 12 else 0)
            month = 1 if base.month == 12 else base.month + 1
        else:
            year, month = base.year, base.month
        try:
            candidate = date(year, month, day)
        except ValueError:
            return None
        if not prefix and candidate < base:
            next_month = month + 1
            next_year = year + (1 if next_month > 12 else 0)
            next_month = 1 if next_month > 12 else next_month
            last = calendar.monthrange(next_year, next_month)[1]
            if day <= last:
                candidate = date(next_year, next_month, day)
            else:
                candidate = candidate.replace(month=next_month, year=next_year, day=last)
        return candidate.isoformat()

    return None


def _resolve_yearless(base: date, month: int, day: int) -> date | None:
    for year in (base.year, base.year + 1):
        try:
            candidate = date(year, month, day)
        except ValueError:
            continue
        if (base - candidate).days > 180:
            continue
        return candidate
    return None


def _parse_minute(match_group: str | None) -> int:
    if not match_group:
        return 0
    if match_group == "반":
        return 30
    value = int(match_group)
    return value if 0 <= value <= 59 else 0


def _explicit_meridiem(token: str | None) -> str:
    if token in _PM_KEYWORDS:
        return "PM"
    if token in _AM_KEYWORDS:
        return "AM"
    return ""


def _global_meridiem(text: str) -> str:
    if any(k in text for k in _PM_MARKERS):
        return "PM"
    if any(k in text for k in _AM_MARKERS):
        return "AM"
    return ""


def _apply_meridiem(hour: int, mode: str, text: str) -> int:
    if mode == "PM":
        if hour == 12 and any(k in text for k in ("밤", "자정")):
            return 0
        if hour < 12:
            hour += 12
        return hour % 24
    if mode == "AM":
        if hour == 12:
            hour = 0
        return hour % 24
    # Matches legacy heuristic when context words resolve a bare hour.
    if 1 <= hour <= 6:
        return hour + 12
    if 7 <= hour <= 11 and any(k in text for k in ("이따", "퇴근", "야근")):
        return hour + 12
    return hour


def _ambiguous_bare_hour(text: str, mode: str, hour: int) -> int | None:
    if mode:
        return None
    if any(k in text for k in ("이따", "퇴근", "야근")):
        return None
    if 1 <= hour <= 11:
        return hour
    return None


def parse_time(
    text: str,
    base_date: str | date | datetime,
    reference_time: str | None = None,
) -> dict[str, Any]:
    """Extract an appointment start (and optional range end) from Korean text.

    Bare 1..11 hours without meridiem return ``ambiguous_hour`` instead of a
    concrete start time, so the caller can resolve against room context or HOLD.
    """
    raw = normalize_korean_hours(text)
    base = _as_date(base_date).isoformat()
    meridiem_hint = _global_meridiem(raw)
    result: dict[str, Any] = {
        "has_time": False,
        "start": None,
        "end": None,
        "ambiguous_hour": None,
        "hour": None,
        "minute": 0,
        "raw_hour": None,
        "raw_minute": 0,
        "raw_end_hour": None,
        "raw_end_minute": 0,
        "is_range": False,
        "meridiem": "",
        "meridiem_hint": meridiem_hint,
        "relative": False,
    }

    if reference_time:
        try:
            ref_dt = datetime.fromisoformat(str(reference_time)[:19])
        except ValueError:
            ref_dt = datetime.fromisoformat(f"{base}T12:00:00")
    else:
        ref_dt = datetime.fromisoformat(f"{base}T12:00:00")

    rel_min = _RELATIVE_MIN_RE.search(raw)
    rel_hour = _RELATIVE_HOUR_RE.search(raw)
    if rel_min or rel_hour:
        match = rel_min or rel_hour
        assert match is not None
        amount_token = match.group(1).replace(" ", "")
        if amount_token.isdigit():
            amount = int(amount_token)
        else:
            amount = int(_KOREAN_QUANTITY_WORDS.get(amount_token, 0))
        if amount > 0:
            delta = timedelta(minutes=amount) if match is rel_min else timedelta(hours=amount)
            target_dt = ref_dt + delta
            result.update(
                {
                    "has_time": True,
                    "start": target_dt.strftime("%Y-%m-%dT%H:%M:%S"),
                    "hour": target_dt.hour,
                    "minute": target_dt.minute,
                    "raw_hour": target_dt.hour,
                    "raw_minute": target_dt.minute,
                    "meridiem": meridiem_hint,
                    "relative": True,
                }
            )
            return result

    if "정오" in raw and not _TIME_SINGLE_RE.search(raw):
        start_dt = datetime.fromisoformat(f"{base}T12:00:00")
        result.update(
            {
                "has_time": True,
                "start": start_dt.strftime("%Y-%m-%dT%H:%M:%S"),
                "hour": 12,
                "minute": 0,
                "raw_hour": 12,
                "raw_minute": 0,
                "meridiem": "PM",
                "meridiem_hint": "PM",
            }
        )
        return result
    if "자정" in raw and not _TIME_SINGLE_RE.search(raw):
        start_dt = datetime.fromisoformat(f"{base}T00:00:00")
        result.update(
            {
                "has_time": True,
                "start": start_dt.strftime("%Y-%m-%dT%H:%M:%S"),
                "hour": 0,
                "minute": 0,
                "raw_hour": 0,
                "raw_minute": 0,
                "meridiem": "AM",
                "meridiem_hint": "AM",
            }
        )
        return result

    rng = _TIME_RANGE_RE.search(raw)
    if rng:
        mer1, h1_s, m1_s, mer2, h2_s, m2_s = rng.groups()
        h1, m1 = int(h1_s), _parse_minute(m1_s)
        h2, m2 = int(h2_s), _parse_minute(m2_s)
        mode1 = _explicit_meridiem(mer1)
        mode2 = _explicit_meridiem(mer2)
        global_mode = _global_meridiem(raw)
        effective1 = mode1 or mode2 or global_mode
        effective2 = mode2 or mode1 or global_mode
        ambiguous = _ambiguous_bare_hour(raw, effective1, h1)
        result.update(
            {
                "has_time": True,
                "hour": h1,
                "minute": m1,
                "raw_hour": h1,
                "raw_minute": m1,
                "raw_end_hour": h2,
                "raw_end_minute": m2,
                "is_range": True,
                "meridiem": "PM" if effective1 == "PM" else ("AM" if effective1 == "AM" else ""),
            }
        )
        if ambiguous is not None and effective2 == "":
            result["ambiguous_hour"] = ambiguous
            return result
        start_h = _apply_meridiem(h1, effective1, raw)
        end_h = _apply_meridiem(h2, effective2, raw)
        if not effective2 and effective1 == "" and end_h < start_h and end_h <= 11:
            end_h += 12
        start_dt = datetime.fromisoformat(f"{base}T{start_h:02d}:{m1:02d}:00")
        end_dt = datetime.fromisoformat(f"{base}T{end_h:02d}:{m2:02d}:00")
        if end_dt <= start_dt:
            end_dt += timedelta(hours=12 if end_h <= 11 else 24)
        result["start"] = start_dt.strftime("%Y-%m-%dT%H:%M:%S")
        result["end"] = end_dt.strftime("%Y-%m-%dT%H:%M:%S")
        result["hour"] = start_dt.hour
        return result

    single = _TIME_SINGLE_RE.search(raw)
    if not single:
        return result

    mer, hour_s, minute_s = single.groups()
    hour, minute = int(hour_s), _parse_minute(minute_s)
    mode = _explicit_meridiem(mer) or meridiem_hint
    ambiguous = _ambiguous_bare_hour(raw, mode, hour)
    result.update(
        {
            "has_time": True,
            "hour": hour,
            "minute": minute,
            "raw_hour": hour,
            "raw_minute": minute,
            "meridiem": mode,
            "meridiem_hint": mode or meridiem_hint,
        }
    )
    if ambiguous is not None:
        result["ambiguous_hour"] = ambiguous
        return result
    final_hour = _apply_meridiem(hour, mode, raw)
    start_dt = datetime.fromisoformat(f"{base}T{final_hour:02d}:{minute:02d}:00")
    result["start"] = start_dt.strftime("%Y-%m-%dT%H:%M:%S")
    result["hour"] = final_hour
    return result


def resolve_ambiguous_time(
    time_info: dict[str, Any],
    base_date: str | date | datetime,
    resolved_hour: int,
) -> tuple[str, str | None]:
    """Apply a context-resolved 24h hour to a previously ambiguous parse."""
    base = _as_date(base_date).isoformat()
    minute = int(time_info.get("raw_minute") or 0)
    start_dt = datetime.fromisoformat(f"{base}T{resolved_hour:02d}:{minute:02d}:00")
    if not time_info.get("is_range"):
        return start_dt.strftime("%Y-%m-%dT%H:%M:%S"), None
    end_hour = int(time_info.get("raw_end_hour") or resolved_hour)
    end_minute = int(time_info.get("raw_end_minute") or 0)
    raw_hour = int(time_info.get("raw_hour") or resolved_hour)
    delta_minutes = (end_hour * 60 + end_minute) - (raw_hour * 60 + minute)
    if delta_minutes <= 0:
        delta_minutes += 12 * 60
    end_dt = start_dt + timedelta(minutes=delta_minutes)
    return (
        start_dt.strftime("%Y-%m-%dT%H:%M:%S"),
        end_dt.strftime("%Y-%m-%dT%H:%M:%S"),
    )


def parse_recurrence(text: str) -> dict[str, Any]:
    """Detect Korean recurrence expressions such as 매주 / 격주 / 매월."""
    raw = str(text or "")
    if re.search(r"(격주|이주\s*마다|두\s*주\s*마다|2\s*주\s*마다)", raw):
        return {
            "kind": "biweekly",
            "interval_days": 14,
            "label": "격주",
            "count": 4,
        }
    if re.search(r"(매주|매\s*주|주\s*마다)", raw):
        return {
            "kind": "weekly",
            "interval_days": 7,
            "label": "매주",
            "count": 4,
        }
    if re.search(r"(매월|매달|월\s*마다|한\s*달\s*에\s*한\s*번)", raw):
        return {
            "kind": "monthly",
            "interval_days": 30,
            "label": "매월",
            "count": 3,
        }
    return {}


def _add_months(day_value: date, months: int) -> date:
    month_index = (day_value.month - 1) + months
    year = day_value.year + month_index // 12
    month = month_index % 12 + 1
    day = min(day_value.day, calendar.monthrange(year, month)[1])
    return date(year, month, day)


def next_occurrence_dates(
    first_date: str | date | datetime, recurrence: dict[str, Any]
) -> list[str]:
    """Return ISO dates for a recurrence starting from ``first_date``."""
    start = _as_date(first_date)
    kind = str((recurrence or {}).get("kind") or "")
    count = max(1, min(12, int((recurrence or {}).get("count") or 4)))
    dates: list[str] = []
    if kind == "weekly":
        for idx in range(count):
            dates.append((start + timedelta(days=7 * idx)).isoformat())
    elif kind == "biweekly":
        for idx in range(count):
            dates.append((start + timedelta(days=14 * idx)).isoformat())
    elif kind == "monthly":
        for idx in range(count):
            dates.append(_add_months(start, idx).isoformat())
        return dates
    else:
        return [start.isoformat()]
    return dates


def _clean_place_token(token: str) -> str:
    cleaned = token.strip(" \t\r\n.,!?~·'\"()[]{}")
    cleaned = re.sub(
        r"(?:에서|으로|로|에|쪽|근처|앞|옆|부근|방향)$", "", cleaned
    ).strip()
    return cleaned


def _strip_place_noise(token: str) -> str:
    if not token:
        return token
    for lead in sorted(_LEADING_NOISE_TOKENS, key=len, reverse=True):
        if not lead or not token.startswith(lead) or len(token) <= len(lead):
            continue
        rest = token[len(lead):]
        if re.search(rf"{_PLACE_SUFFIX}$", rest) or rest in _KNOWN_PLACE_ALIASES:
            return rest
    return token


_NON_PLACE_VERB_ENDINGS = (
    "시면",
    "으면",
    "다면",
    "라면",
    "이면",
    "하면",
    "되면",
    "오면",
    "가면",
    "보면",
    "주면",
    "나면",
    "려면",
    "자면",
    "고면",
    "거든",
    "잖아",
    "니면",
    "어면",
    "아면",
)


def _looks_like_place(token: str) -> bool:
    if not token or token in _PLACE_STOP_TOKENS:
        return False
    if re.search(r"(?:시|분|월|일|주)$", token):
        return False
    if re.fullmatch(r"[\d\s:~.-]+", token):
        return False
    if token in _KNOWN_PLACE_ALIASES:
        return True
    if routing.resolve_location_name(token):
        return True
    if token in {"집"}:
        return True
    if len(token) >= 2 and re.search(rf"{_PLACE_SUFFIX}$", token):
        return True
    if len(token) >= 2 and re.search(r"(?:동|읍|면|구|군)$", token):
        if token.endswith(_NON_PLACE_VERB_ENDINGS):
            return False
        return True
    return False


def extract_place(text: str) -> str | None:
    """Extract a place phrase, preferring known locations and preserving user text."""
    raw = str(text or "").strip()
    if not raw:
        return None

    # Ignore exit-number noise ("강남역 2번 출구에서" -> "강남역").
    without_exit = re.sub(r"\s*\d+\s*번\s*(?:출구|입구)", " ", raw)
    # When the speaker corrects a venue ("천안역 말고 신부동 터미널"),
    # only the text after the correction marker describes the destination.
    clause = re.split(r"(?:말고|대신|아니라|아니고)", without_exit)[-1].strip()
    if not clause:
        clause = without_exit
    compact_clause = clause.replace(" ", "")

    alias_pattern = "|".join(
        re.escape(alias) for alias in sorted(_KNOWN_PLACE_ALIASES, key=len, reverse=True)
    )
    alias_particle_re = re.compile(
        rf"({alias_pattern})\s*(?:에서|으로|로|에|쪽|근처|옆|부근)",
        re.IGNORECASE,
    )
    last_bound_alias: str | None = None
    for match in alias_particle_re.finditer(clause):
        last_bound_alias = match.group(1)
    if last_bound_alias:
        return last_bound_alias

    # 2) Well-known venue/brand names anywhere in the destination clause.
    for alias in sorted(_KNOWN_PLACE_ALIASES, key=len, reverse=True):
        if alias and (alias in clause or alias.replace(" ", "") in compact_clause):
            return alias

    # 3) Canonical locations used by routing.
    known = routing.resolve_location_name(clause)
    if known:
        return known

    # 4) Home is a valid meeting place even though it is not a venue suffix.
    home = re.search(r"(?:우리\s*집|내\s*집|우리집|집)\s*(?:에서|으로|로|에|앞|근처|쪽)", clause)
    if home:
        return "집"

    # 4) Particle-based extraction: "교보문고에서", "강남역으로", "카페 앞".
    particle_re = re.compile(
        r"([가-힣A-Za-z0-9]+?)\s*(?:에서|으로|로|쪽|근처|앞|옆|부근|방향)(?=\s|$|[.,!?~])"
    )
    last_particle: str | None = None
    for match in particle_re.finditer(clause):
        token = _strip_place_noise(_clean_place_token(match.group(1)))
        if not _looks_like_place(token):
            continue
        last_particle = token
    if last_particle:
        return last_particle

    # 5) Suffix scan by whitespace token; prefer the rightmost venue phrase
    # ("학교 앞 카페에서" -> "카페").
    last_token: str | None = None
    for token in re.split(r"\s+", clause):
        cleaned = _strip_place_noise(_clean_place_token(token))
        if not cleaned or cleaned in _PLACE_STOP_TOKENS:
            continue
        if not _looks_like_place(cleaned):
            continue
        last_token = cleaned
    if last_token:
        return last_token

    # 6) Last-resort compact suffix scan (kept for compatibility).
    suffix_match = re.search(
        rf"([가-힣A-Za-z0-9]{{1,14}}{_PLACE_SUFFIX})(?=\s|$|[.,!?~])", clause
    )
    if suffix_match:
        candidate = _strip_place_noise(suffix_match.group(1))
        if candidate and candidate not in _PLACE_STOP_TOKENS:
            return candidate

    gangnam = re.search(r"(강남(?:역)?)", clause)
    if gangnam:
        return gangnam.group(1)

    return None


def is_group_chat(room_title: str, sender: str) -> bool:
    room = str(room_title or "").strip()
    sender_s = str(sender or "").strip()
    if any(tag in room for tag in GROUP_MARKERS):
        return True
    if room and sender_s and room != sender_s:
        return True
    return False


def default_duration_minutes(text: str) -> int:
    return 90 if any(k in str(text or "") for k in EVENING_DURATION_KEYWORDS) else 60
