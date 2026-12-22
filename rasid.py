#!/usr/bin/env python3
"""الراصد | طقس الجزائر — وحدة قسم الطقس (نسخة تجريبية معزولة).

المراحل الأربع منفصلة وقابلة للاختبار دون شبكة:
  1. fetch_places()  جلب Open-Meteo (الوحيدة التي تتصل بالشبكة).
  2. analyze()       تصنيف كل مدينة بعتبات حسب مناخها، وتحديد نوع اليوم.
  3. build_caption() تعليق يكفي وحده، محروس بحد 1024 وحدة UTF-16.
  4. render_card()   بطاقة 1080×1350 فوق خلفية الراصد، تخطيطها يتبع نوع اليوم.

التصنيف داخلي للقناة ومشتق من الأرقام فقط؛ لا يُسمّى «إنذارًا» ولا يقلد
النشريات الخاصة للديوان الوطني للأرصاد الجوية.
"""

from __future__ import annotations

import io
import json
import os
import random
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Africa/Algiers")
HERE = Path(__file__).resolve().parent
BACKGROUND_PATH = HERE / "rasid-background.jpg"
USER_AGENT = "RandomIdeasSmartBulletin/0.1 (trial; contact via channel)"
CARD_W, CARD_H = 1080, 1350
CAPTION_LIMIT = 1024  # تليغرام يعدّ وحدات UTF-16، فالرمز التعبيري قد يُحسب 2
CAIRO_VAR_URL = "https://github.com/google/fonts/raw/main/ofl/cairo/Cairo%5Bslnt%2Cwght%5D.ttf"
CAIRO_CACHE = Path("/tmp/cairo-var.ttf")
LOCAL_FONTS = (
    "/usr/share/fonts/truetype/noto/NotoKufiArabic-Bold.ttf",
    "/usr/share/fonts/truetype/noto/NotoSansArabic-Bold.ttf",
    "/usr/share/fonts/truetype/noto/NotoNaskhArabic-Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
)
FALLBACK_FONTS = (
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/freefont/FreeSansBold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
)
LRI, PDI = "\u2066", "\u2069"  # عزل الأرقام السالبة حتى لا تنقلب إشارتها في سطر عربي


# ---------- المدن: كل مدينة ممثلة لنطاق مناخي، لا للبلد كله ----------
@dataclass(frozen=True)
class City:
    name: str
    short: str
    lat: float
    lon: float
    region: str
    profile: str  # يحدد عتبات البرد والحر
    tag: str


CITIES = (
    City("الجزائر العاصمة", "العاصمة", 36.7538, 3.0588, "الوسط الساحلي", "coast", "طقس_العاصمة"),
    City("وهران", "وهران", 35.6969, -0.6331, "الغرب الساحلي", "coast", "طقس_وهران"),
    City("قسنطينة", "قسنطينة", 36.3650, 6.6147, "الشرق الداخلي", "tell", "طقس_قسنطينة"),
    City("عنابة", "عنابة", 36.9000, 7.7667, "الشرق الساحلي", "coast", "طقس_عنابة"),
    City("الجلفة", "الجلفة", 34.6728, 3.2630, "الهضاب العليا", "highland", "طقس_الجلفة"),
    City("بشار", "بشار", 31.6238, -2.2162, "الجنوب الغربي", "sahara", "طقس_بشار"),
    City("ورقلة", "ورقلة", 31.9493, 5.3250, "الجنوب الشرقي", "sahara", "طقس_ورقلة"),
    City("تمنراست", "تمنراست", 22.7850, 5.5228, "أقصى الجنوب", "south", "طقس_تمنراست"),
)

# عتبات (لافت، حدث، حدث قوي). البرد: الصغرى أقل من أو تساوي. الحر: العظمى أكبر من أو تساوي.
# تقدير أولي يحتاج معايرة بسجل أسابيع من التشغيل الجاف، لا معايير رسمية.
PROFILES = {
    "coast": {"cold": (6, 3, 0), "heat": (35, 39, 43)},
    "tell": {"cold": (3, 0, -3), "heat": (36, 40, 43)},
    "highland": {"cold": (0, -3, -6), "heat": (35, 38, 41)},
    "sahara": {"cold": (3, 0, -3), "heat": (43, 45, 48)},
    "south": {"cold": (3, 0, -3), "heat": (39, 41, 43)},
}
RAIN_MM = (4, 15, 30)        # مجموع المطر اليومي بالملم
RAIN_PROB_NOTABLE = 60       # احتمال وحده يكفي لـ«لافت»
SNOW_CM = (0.5, 5)           # حدث، حدث قوي
GUST_KMH = (50, 70, 90)      # أقصى هبة يومية

WEATHER_CODES = {
    0: "صافٍ", 1: "صافٍ غالبًا", 2: "غائم جزئيًا", 3: "غائم", 45: "ضباب",
    48: "ضباب متجمد", 51: "رذاذ خفيف", 53: "رذاذ", 55: "رذاذ كثيف",
    56: "رذاذ متجمد", 57: "رذاذ متجمد كثيف", 61: "مطر خفيف", 63: "مطر",
    65: "مطر غزير", 66: "مطر متجمد", 67: "مطر متجمد غزير", 71: "ثلج خفيف",
    73: "ثلج", 75: "ثلج كثيف", 77: "حبيبات ثلج", 80: "زخات خفيفة", 81: "زخات",
    82: "زخات عنيفة", 85: "زخات ثلج", 86: "زخات ثلج كثيفة", 95: "عواصف رعدية",
    96: "رعد مع حبات بَرَد", 99: "رعد مع بَرَد كثيف",
}
ARABIC_WEEKDAYS = ("الاثنين", "الثلاثاء", "الأربعاء", "الخميس", "الجمعة", "السبت", "الأحد")
ARABIC_MONTHS = ("", "جانفي", "فيفري", "مارس", "أفريل", "ماي", "جوان", "جويلية",
                 "أوت", "سبتمبر", "أكتوبر", "نوفمبر", "ديسمبر")
LEVEL_NAMES = {0: "هادئ", 1: "لافت", 2: "حدث", 3: "حدث قوي"}


def arabic_date(moment: datetime) -> str:
    return (f"{ARABIC_WEEKDAYS[moment.weekday()]} {moment.day} "
            f"{ARABIC_MONTHS[moment.month]} {moment.year}")


# ---------- 1. الجلب ----------
DAILY_FIELDS = (
    "weather_code,temperature_2m_max,temperature_2m_min,apparent_temperature_min,"
    "precipitation_sum,snowfall_sum,precipitation_probability_max,"
    "wind_gusts_10m_max,sunrise,sunset"
)


def fetch_places(cities: tuple[City, ...] = CITIES, timeout: int = 30) -> list[dict]:
    """طلب واحد لكل المدن من Open-Meteo المجاني. الوحيدة هنا التي تلمس الشبكة."""
    params = urllib.parse.urlencode({
        "latitude": ",".join(str(c.lat) for c in cities),
        "longitude": ",".join(str(c.lon) for c in cities),
        "current": "temperature_2m,weather_code,wind_speed_10m",
        "daily": DAILY_FIELDS,
        "forecast_days": 1,
        "timezone": "Africa/Algiers",
    })
    request = urllib.request.Request(
        f"https://api.open-meteo.com/v1/forecast?{params}",
        headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        data = json.loads(response.read().decode("utf-8"))
    places = data if isinstance(data, list) else [data]
    if len(places) != len(cities):
        raise RuntimeError(f"Open-Meteo أعاد {len(places)} مواقع بدل {len(cities)}")
    return places


# ---------- 2. التحليل ----------
@dataclass
class Hazard:
    kind: str     # rain, storm, snow, freeze, cold, heat, wind, fog
    level: int    # 1 لافت، 2 حدث، 3 حدث قوي
    label: str    # شارة قصيرة على البطاقة
    gear: str     # ماذا تأخذ أو تلبس
    caution: str  # ماذا تتجنب أو تنتبه له
    fact: str     # الرقم الذي يبرر النصيحة

    @property
    def action(self) -> str:
        return "، ".join(part for part in (self.gear, self.caution) if part)


@dataclass
class CityReport:
    city: City
    order: int
    tmin: float | None
    tmax: float | None
    app_min: float | None
    now: float | None
    rain_prob: float | None
    rain_mm: float | None
    snow_cm: float | None
    gust: float | None
    wind_now: float | None
    code: int | None      # الحالة الأسوأ لليوم كله (daily)
    code_now: int | None  # الحالة لحظة النشر صباحًا (current)
    sunrise: str = ""
    sunset: str = ""
    hazards: list[Hazard] = field(default_factory=list)

    @property
    def missing(self) -> bool:
        return self.tmin is None or self.tmax is None

    @property
    def level(self) -> int:
        return max((h.level for h in self.hazards), default=0)

    @property
    def score(self) -> float:
        return self.level * 100 + sum(h.level for h in self.hazards) * 10

    @property
    def scope(self) -> str:
        return f"{self.city.name} ومحيطها"

    @property
    def condition(self) -> str:
        return WEATHER_CODES.get(self.code, "") if self.code is not None else ""


@dataclass
class Report:
    cities: list[CityReport]          # الترتيب الجغرافي الثابت
    mode: str                         # calm | normal | event
    heroes: list[CityReport]          # مدن الحدث مرتبة بالأهمية
    decision: list[str]               # أسطر «قرار اليوم»
    others_line: str                  # سطر بقية المدن
    theme: str                        # لون البطاقة: calm, rain, snow, cold, heat, wind, fog
    moment: datetime

    @property
    def max_level(self) -> int:
        return max((c.level for c in self.cities), default=0)


def _num(value) -> float | None:
    if isinstance(value, list):
        value = value[0] if value else None
    try:
        return None if value is None else float(value)
    except (TypeError, ValueError):
        return None


def _code(value) -> int | None:
    number = _num(value)
    return None if number is None else int(number)


def t(value: float | None) -> str:
    """درجة حرارة صالحة داخل سطر عربي، مع عزل الإشارة السالبة."""
    if value is None:
        return "؟"
    number = round(value)
    if number == 0:
        number = 0  # لا «-0»
    return f"{LRI}{number}°{PDI}" if number < 0 else f"{number}°"


def mm(value: float) -> str:
    return f"{value:.0f}" if value >= 5 else f"{value:.1f}".rstrip("0").rstrip(".")


def _level(value: float | None, thresholds: tuple, above: bool = True) -> int:
    if value is None:
        return 0
    level = 0
    for index, limit in enumerate(thresholds, start=1):
        if (value >= limit) if above else (value <= limit):
            level = index
    return level


def classify(report: CityReport) -> list[Hazard]:
    """أخطار المدينة من الأرقام وحدها؛ حقل مفقود لا يصنع خطرًا."""
    c, out = report, []
    profile = PROFILES[c.city.profile]
    code = c.code if c.code is not None else c.code_now
    prob = round(c.rain_prob) if c.rain_prob is not None else None
    prob_text = f" (احتمال {prob}%)" if prob is not None else ""

    # مطر
    rain_level = _level(c.rain_mm, RAIN_MM)
    if code in (65, 82):
        rain_level = max(rain_level, 2)
    if rain_level == 0 and prob is not None and prob >= RAIN_PROB_NOTABLE:
        rain_level = 1
    if rain_level:
        fact = (f"أمطار نحو {mm(c.rain_mm)} ملم{prob_text}"
                if c.rain_mm and c.rain_mm >= 1 else f"احتمال مطر {prob}%")
        out.append({
            3: Hazard("rain", 3, "مطر غزير", "مظلة ومعطف مطري",
                      "ابتعد عن الأودية والطرق المنخفضة", fact),
            2: Hazard("rain", 2, "أمطار معتبرة", "مظلة وحذاء لا يتسرب له الماء", "", fact),
            1: Hazard("rain", 1, "زخات محتملة", "مظلة صغيرة في الحقيبة", "", fact),
        }[rain_level])

    # رعد وبَرَد (حبات الجليد): نميزها لفظيًا عن «البرد» بمعنى البرودة
    if code == 95:
        out.append(Hazard("storm", 2, "عواصف رعدية", "",
                          "ابتعد عن الأماكن المكشوفة وقت الرعد", "عواصف رعدية متوقعة"))
    elif code in (96, 99):
        out.append(Hazard("storm", 3, "رعد وحبات بَرَد", "",
                          "اركن السيارة تحت سقف وابتعد عن الأماكن المكشوفة",
                          "رعد مع حبات بَرَد متوقعة"))

    # ثلج ومطر متجمد
    snow = c.snow_cm or 0
    if snow >= SNOW_CM[1]:
        out.append(Hazard("snow", 3, "ثلوج كثيفة", "", "أجّل السفر غير الضروري وتحقق من الطرق",
                          f"ثلوج نحو {mm(snow)} سم"))
    elif snow >= SNOW_CM[0] or code in (73, 75, 86):
        out.append(Hazard("snow", 2, "ثلوج", "", "تحقق من حالة الطرق قبل السفر",
                          f"ثلوج نحو {mm(snow)} سم" if snow else "ثلوج متوقعة"))
    elif code in (71, 77, 85):
        out.append(Hazard("snow", 1, "ثلج خفيف محتمل", "", "انتبه للطرق الجبلية",
                          "ثلج خفيف محتمل"))
    if code in (56, 57, 66, 67):
        out.append(Hazard("freeze", 2, "مطر متجمد", "", "انتبه للانزلاق على الطرق والأرصفة",
                          "مطر أو رذاذ متجمد"))

    # برد (برودة)
    cold_level = _level(c.tmin, profile["cold"], above=False)
    if cold_level:
        fact = f"الصغرى {t(c.tmin)}"
        if c.app_min is not None and c.tmin is not None and c.app_min <= c.tmin - 3:
            fact += f" (الإحساس {t(c.app_min)})"
        frost = c.tmin is not None and c.tmin <= 0
        label = ("صقيع" if c.tmin < 0 else "برد قارس") if cold_level >= 2 else "برد صباحي"
        out.append({
            3: Hazard("cold", 3, label, "ملابس ثقيلة بطبقات", "انتبه للجليد على الطرق صباحًا", fact),
            2: Hazard("cold", 2, label, "معطف ثقيل صباحًا ومساءً",
                      "انتبه للجليد صباحًا" if frost else "", fact),
            1: Hazard("cold", 1, label, "سترة دافئة للصباح الباكر", "", fact),
        }[cold_level])

    # حر (يوم واحد لا يسمى «موجة حر»)
    heat_level = _level(c.tmax, profile["heat"])
    if heat_level:
        fact = f"العظمى {t(c.tmax)}"
        out.append({
            3: Hazard("heat", 3, "حر شديد جدًا", "ماء بكثرة",
                      "لا خروج بين 12 و16 إلا للضرورة", fact),
            2: Hazard("heat", 2, "حر شديد", "ماء وقبعة", "تجنب الشمس بين 12 و16", fact),
            1: Hazard("heat", 1, "حر", "قبعة وماء في الظهيرة", "", fact),
        }[heat_level])

    # رياح
    wind_level = _level(c.gust, GUST_KMH)
    if wind_level:
        fact = f"هبات حتى {round(c.gust)} كم/س"
        out.append({
            3: Hazard("wind", 3, "رياح عنيفة", "",
                      "تجنب الطرق المفتوحة وثبّت ما على الشرفات", fact),
            2: Hazard("wind", 2, "رياح قوية", "", "انتبه في الطرق المفتوحة وعلى الشرفات", fact),
            1: Hazard("wind", 1, "رياح نشطة", "", "انتبه للرياح في الطرق المفتوحة", fact),
        }[wind_level])

    # ضباب صباحي: هنا تفيد حالة «الآن» لأن النشر 06:57
    if c.code_now in (45, 48) or code in (45, 48):
        out.append(Hazard("fog", 1, "ضباب صباحي", "", "شغّل أضواء السيارة وتمهّل صباحًا",
                          "ضباب صباحي"))

    out.sort(key=lambda h: h.level, reverse=True)
    return out


def _join_ar(items: list[str]) -> str:
    items = list(dict.fromkeys(i for i in items if i))
    if len(items) <= 1:
        return "".join(items)
    return "، ".join(items[:-1]) + " و" + items[-1]


def combined_action(hazards: list[Hazard]) -> str:
    """أهم خطرين فقط: ما تأخذه أولًا ثم ما تتجنبه، دون تكرار المعطف مرتين."""
    top = hazards[:2]
    kinds = {h.kind: h for h in top}
    gear = [h.gear for h in top]
    if (kinds.get("rain") and kinds.get("cold")
            and kinds["rain"].level >= 2 and kinds["cold"].level >= 2):
        gear = ["معطف شتوي ثقيل مقاوم للمطر ومظلة"]
    parts = [_join_ar(gear), _join_ar([h.caution for h in top])]
    return "؛ ".join(p for p in parts if p)


def _city_decision(c: CityReport, max_facts: int = 3) -> str:
    action = combined_action(c.hazards)
    if max_facts <= 0:
        return f"{c.scope}: {action}."
    facts = "، ".join(dict.fromkeys(h.fact for h in c.hazards[:max_facts]))
    return f"{c.scope}: {action} — {facts}."


def _note_groups(cities: list[CityReport]) -> list[tuple[Hazard, list[CityReport]]]:
    """ملاحظات «لافت» مجمعة: نفس النصيحة لعدة مدن تُقال مرة واحدة."""
    groups: dict[str, tuple[Hazard, list[CityReport]]] = {}
    for c in cities:
        for h in c.hazards:
            if h.level == 1:
                groups.setdefault(h.action, (h, []))[1].append(c)
    return list(groups.values())


def _theme(heroes: list[CityReport], mode: str) -> str:
    if mode != "event" or not heroes:
        return "calm"
    kind = heroes[0].hazards[0].kind
    return {"storm": "rain", "freeze": "cold"}.get(kind, kind)


def analyze(places: list[dict], cities: tuple[City, ...] = CITIES,
            moment: datetime | None = None) -> Report:
    if len(places) != len(cities):
        raise ValueError(f"عدد المواقع {len(places)} لا يطابق المدن {len(cities)}")
    moment = moment or datetime.now(TZ)
    reports = []
    for index, (city, place) in enumerate(zip(cities, places)):
        cur, day = place.get("current") or {}, place.get("daily") or {}
        sunrise = (day.get("sunrise") or [""])[0] or ""
        sunset = (day.get("sunset") or [""])[0] or ""
        r = CityReport(
            city=city, order=index,
            tmin=_num(day.get("temperature_2m_min")), tmax=_num(day.get("temperature_2m_max")),
            app_min=_num(day.get("apparent_temperature_min")),
            now=_num(cur.get("temperature_2m")),
            rain_prob=_num(day.get("precipitation_probability_max")),
            rain_mm=_num(day.get("precipitation_sum")), snow_cm=_num(day.get("snowfall_sum")),
            gust=_num(day.get("wind_gusts_10m_max")), wind_now=_num(cur.get("wind_speed_10m")),
            code=_code(day.get("weather_code")), code_now=_code(cur.get("weather_code")),
            sunrise=sunrise[-5:], sunset=sunset[-5:],
        )
        r.hazards = classify(r)
        reports.append(r)

    top = max((r.level for r in reports), default=0)
    mode = "event" if top >= 2 else ("normal" if top == 1 else "calm")
    heroes = sorted([r for r in reports if r.level >= 2], key=lambda r: (-r.score, r.order))
    rest = [r for r in reports if r.level < 2]

    decision: list[str] = []
    if mode == "event":
        decision += [_city_decision(h) for h in heroes[:3]]
        if len(heroes) > 3:
            decision.append("وحدث أيضًا في " + _join_ar([h.city.short for h in heroes[3:]])
                            + "، التفاصيل في سطر كل مدينة.")
        notes = [f"{h.action} في {_join_ar([m.city.short for m in members])}"
                 for h, members in _note_groups(rest)]
        if not rest:
            others = ""
        elif notes:
            others = "بقية المدن مستقرة، مع " + "؛ ".join(notes) + "."
        else:
            others = "بقية المدن: أجواء مستقرة، لا تغيير في برنامجك."
    elif mode == "normal":
        for h, members in _note_groups([r for r in reports if r.level == 1])[:3]:
            names = _join_ar([m.city.short for m in members])
            fact = f" ({h.fact})" if len(members) == 1 and h.fact != h.label else ""
            decision.append(f"{names}: {h.label}{fact} — {h.action}.")
        others = "بقية المدن: أجواء مستقرة." if rest and any(r.level == 0 for r in reports) else ""
        if others:
            decision.append(others)
    else:
        valid = [r for r in reports if not r.missing]
        decision.append("كل المدن: يوم مستقر بلا مطر يُذكر ولا رياح قوية، "
                        "مناسب للتنقل والأشغال الخارجية.")
        if valid:
            cool = min(valid, key=lambda r: r.tmax)
            warm = max(valid, key=lambda r: r.tmax)
            coldest = min(valid, key=lambda r: r.tmin)
            line = (f"العظمى بين {t(cool.tmax)} في {cool.city.short} "
                    f"و{t(warm.tmax)} في {warm.city.short}")
            if coldest.tmin <= 10:
                line += f"؛ سترة خفيفة لصباح {coldest.city.short} (الصغرى {t(coldest.tmin)})"
            decision.append(line + ".")
        others = decision[-1]
    return Report(cities=reports, mode=mode, heroes=heroes, decision=decision,
                  others_line=others, theme=_theme(heroes, mode), moment=moment)


# ---------- 3. التعليق ----------
def utf16_len(text: str) -> int:
    return len(text.encode("utf-16-le")) // 2


def _emoji(c: CityReport) -> str:
    code = c.code if c.code is not None else c.code_now
    if any(h.kind == "heat" and h.level >= 2 for h in c.hazards):
        return "🔥"
    if code is None:
        return "▫️"
    if code >= 95:
        return "⛈️"
    if code in (71, 73, 75, 77, 85, 86):
        return "❄️"
    if code >= 51:
        return "🌧️"
    if code in (45, 48):
        return "🌫️"
    if code == 3:
        return "☁️"
    if code == 2:
        return "⛅"
    return "☀️"


def _city_line(c: CityReport, with_condition: bool) -> str:
    icon = "⚠️" if c.level >= 2 else _emoji(c)
    if c.missing:
        return f"▫️ {c.city.name}: بيانات ناقصة اليوم"
    parts = []
    head = f"{c.condition}، " if with_condition and c.condition else ""
    parts.append(f"{head}بين {t(c.tmin)} و{t(c.tmax)}")
    if c.rain_prob is not None and c.rain_prob >= 20:
        rain = f"مطر {round(c.rain_prob)}%"
        if c.rain_mm and c.rain_mm >= 1:
            rain += f" ({mm(c.rain_mm)} ملم)"
        parts.append(rain)
    if c.snow_cm and c.snow_cm >= SNOW_CM[0]:
        parts.append(f"ثلج {mm(c.snow_cm)} سم")
    if c.gust is not None and c.gust >= GUST_KMH[0]:
        parts.append(f"هبات {round(c.gust)} كم/س")
    return f"{icon} {c.city.name}: " + " · ".join(parts)


def _caption(report: Report, with_condition: bool = True, long_note: bool = True,
             max_heroes: int = 3, max_facts: int = 3, merge_calm: bool = False) -> str:
    head_emoji = {"calm": "☀️", "rain": "🌧️", "snow": "❄️", "cold": "🥶", "heat": "🔥",
                  "wind": "💨", "fog": "🌫️"}.get(report.theme, "🌦️")
    lines = [f"{head_emoji} الراصد | طقس الجزائر — {arabic_date(report.moment)}"]
    if report.mode == "event":
        first, extra = report.heroes[0], report.heroes[1:]
        labels = "، ".join(h.label for h in first.hazards if h.level >= 2)
        more = ""
        if extra:
            more = (" + " + _join_ar([h.city.short for h in extra]) if len(extra) <= 2
                    else f" + {len(extra)} مدن أخرى")
        lines.append(f"⚠️ حدث اليوم: {first.city.name} — {labels}{more}")
    elif report.mode == "normal":
        names = _join_ar([c.city.short for c in report.cities if c.level == 1])
        lines.append(f"🔹 يوم عادي، ملاحظات خفيفة في {names}")
    else:
        lines.append("🟢 يوم هادئ في كل المدن")

    lines += ["", "✅ قرار اليوم"]
    if report.mode == "event":
        shown = report.heroes[:max_heroes]
        decision = [_city_decision(h, max_facts) for h in shown]
        hidden = report.heroes[max_heroes:]
        if hidden:
            decision.append("وحدث أيضًا في " + _join_ar([h.city.short for h in hidden])
                            + "، التفاصيل في سطر كل مدينة.")
        if report.others_line:
            decision.append(report.others_line)
    else:
        decision = report.decision
    lines += [f"• {line}" for line in decision]

    lines += ["", "📍 مدنك اليوم"]
    calm_merge = []
    for c in report.cities:
        if merge_calm and c.level == 0 and not c.missing:
            calm_merge.append(f"{c.city.short} بين {t(c.tmin)} و{t(c.tmax)}")
            continue
        lines.append(_city_line(c, with_condition))
    if calm_merge:
        lines.append("☀️ مستقر: " + "، ".join(calm_merge))

    capital = report.cities[0]
    lines.append("")
    if capital.sunrise and capital.sunset:
        lines.append(f"🌅 العاصمة: الشروق {capital.sunrise} · الغروب {capital.sunset}")
    if report.mode == "event" and long_note:
        lines.append("ℹ️ تصنيف آلي لبيانات Open-Meteo وليس نشرة رسمية؛ "
                     "النشريات الخاصة يصدرها الديوان الوطني للأرصاد الجوية.")
    else:
        lines.append("المصدر: Open-Meteo · تصنيف آلي وليس نشرة رسمية")
    tags = ["#طقس_الجزائر"] + [f"#{h.city.tag}" for h in report.heroes[:2]]
    lines.append(" ".join(tags))
    return "\n".join(lines)


# مراحل الاختصار: نتخلى عن الكماليات بالترتيب، ولا نحذف سطر مدينة أبدًا
CAPTION_STAGES = (
    dict(),
    dict(with_condition=False),
    dict(with_condition=False, long_note=False, max_facts=2),
    dict(with_condition=False, long_note=False, max_heroes=2, max_facts=0),
    dict(with_condition=False, long_note=False, max_heroes=2, max_facts=0, merge_calm=True),
    dict(with_condition=False, long_note=False, max_heroes=1, max_facts=0, merge_calm=True),
)


def build_caption(report: Report, limit: int = CAPTION_LIMIT) -> str:
    """أغنى صيغة تدخل في الحد (بوحدات UTF-16 كما يعدّ تليغرام)."""
    text = ""
    for stage in CAPTION_STAGES:
        text = _caption(report, **stage)
        if utf16_len(text) <= limit:
            return text
    while utf16_len(text) > limit - 1:  # ملاذ أخير لا يُتوقع بلوغه بثماني مدن
        text = text[:-1]
    return text.rstrip() + "…"


# ---------- 4. البطاقة ----------
NAVY = (8, 22, 48)
SKY = (120, 205, 255)
ORANGE = (255, 146, 48)
WHITE = (255, 255, 255)
MUTED = (196, 220, 240)
THEME_TINT = {  # (لون الطبقة، شفافية الوسط) لأيام الحدث
    "rain": ((10, 34, 70), 175), "snow": ((40, 70, 110), 165), "cold": ((20, 60, 110), 160),
    "heat": ((120, 46, 10), 120), "wind": ((50, 60, 78), 165), "fog": ((70, 80, 92), 170),
}


def font_path(allow_download: bool = False) -> str:
    env = os.environ.get("RASID_FONT", "").strip()
    if env and Path(env).exists():
        return env
    if CAIRO_CACHE.exists() and CAIRO_CACHE.stat().st_size > 10_000:
        return str(CAIRO_CACHE)
    if allow_download:  # الإنتاج فقط؛ الاختبارات تمرر False
        try:
            request = urllib.request.Request(CAIRO_VAR_URL, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(request, timeout=30) as response:
                CAIRO_CACHE.write_bytes(response.read())
            return str(CAIRO_CACHE)
        except Exception:
            pass
    for candidate in LOCAL_FONTS:
        if Path(candidate).exists():
            return candidate
    raise RuntimeError("لا خط عربي متاح لرسم البطاقة")


def fallback_font_path(primary: str) -> str:
    """خط احتياطي يغطي اللاتينية والرموز (° % - · |) والعربية عند نقصها في الخط الأساسي."""
    if CAIRO_CACHE.exists() and CAIRO_CACHE.stat().st_size > 10_000 and str(CAIRO_CACHE) != primary:
        return str(CAIRO_CACHE)
    for candidate in FALLBACK_FONTS:
        if Path(candidate).exists():
            return candidate
    return primary


def _box(x0: float, y0: float, x1: float, y1: float) -> tuple[int, int, int, int]:
    ix0, iy0 = int(round(x0)), int(round(y0))
    ix1, iy1 = max(ix0 + 1, int(round(x1))), max(iy0 + 1, int(round(y1)))
    return (ix0, iy0, ix1, iy1)


def _rrect(draw, box: tuple[float, float, float, float] | list[float], radius: float,
           fill=None, outline=None, width: int = 1) -> None:
    ix0, iy0, ix1, iy1 = _box(box[0], box[1], box[2], box[3])
    r = max(0, min(int(round(radius)), (ix1 - ix0) // 2, (iy1 - iy0) // 2))
    if r <= 0:
        draw.rectangle([ix0, iy0, ix1, iy1], fill=fill, outline=outline, width=width)
    else:
        draw.rounded_rectangle([ix0, iy0, ix1, iy1], radius=r, fill=fill, outline=outline,
                               width=width)


def _icon_kind(c: CityReport) -> str:
    code = c.code if c.code is not None else (c.code_now or 0)
    if any(h.kind == "heat" and h.level >= 1 for h in c.hazards):
        return "hot"
    if code >= 95:
        return "storm"
    if code in (71, 73, 75, 77, 85, 86):
        return "snow"
    if code >= 51:
        return "rain"
    if code in (45, 48):
        return "fog"
    if any(h.kind == "wind" and h.level >= 2 for h in c.hazards):
        return "wind"
    return {0: "clear", 1: "clear", 2: "partly"}.get(code, "cloudy")


class _Card:
    _PUNCT_FALLBACK = str.maketrans({"·": "-", "|": "-", "…": "...", "−": "-"})
    _SKIP_GLYPH = frozenset(("\u2066", "\u2069", "\u200e", "\u200f"))

    def __init__(self, report: Report, background: Path | None, allow_download: bool):
        from PIL import Image, ImageDraw, ImageFont, features
        self.Image, self.ImageDraw, self.ImageFont = Image, ImageDraw, ImageFont
        self.raqm = features.check("raqm")
        self.report = report
        self.path = font_path(allow_download)
        self.fb_path = fallback_font_path(self.path)
        self._fonts: dict = {}
        self._font_meta: dict[int, tuple[int, int]] = {}
        self._probe = self._load_font(self.path, 32, 800)
        self._notdef = bytes(self._probe.getmask("\ufffe"))
        self._glyph_cache: dict[str, bool] = {}
        self.img = self._background(background)
        self.d = ImageDraw.Draw(self.img)

    # --- أدوات ---
    def _load_font(self, path: str, size: int, weight: int):
        face = self.ImageFont.truetype(path, size)
        try:
            axes = face.get_variation_axes()
            values = [weight if b"eight" in (a.get("name") or b"") or "eight" in str(a.get("name"))
                      else a.get("default", 0) for a in axes]
            face.set_variation_by_axes(values)
        except Exception:
            pass  # خط غير متغير
        return face

    def font(self, size: int, weight: int = 800):
        key = (self.path, size, weight)
        if key not in self._fonts:
            face = self._load_font(self.path, size, weight)
            self._fonts[key] = face
            self._font_meta[id(face)] = (size, weight)
        return self._fonts[key]

    def fallback_font(self, size: int, weight: int = 800):
        key = (self.fb_path, size, weight)
        if key not in self._fonts:
            face = self._load_font(self.fb_path, size, weight)
            self._fonts[key] = face
            self._font_meta[id(face)] = (size, weight)
        return self._fonts[key]

    def _has_glyph(self, ch: str) -> bool:
        if ch.isspace() or ch in self._SKIP_GLYPH:
            return True
        ok = self._glyph_cache.get(ch)
        if ok is None:
            mask = bytes(self._probe.getmask(ch))
            ok = bool(mask) and (not self._notdef or mask != self._notdef)
            self._glyph_cache[ch] = ok
        return ok

    def _has_all_glyphs(self, text: str) -> bool:
        return all(self._has_glyph(ch) for ch in text)

    def _resolve(self, text: str, fnt):
        """يختار خطًا يملك كل محارف النص (يمنع المربعات الفارغة مكان ° والرموز واللاتينية)."""
        clean = text.replace("−", "-")
        if self._has_all_glyphs(clean):
            return clean, fnt
        soft = clean.translate(self._PUNCT_FALLBACK)
        if self._has_all_glyphs(soft):
            return soft, fnt
        size, weight = self._font_meta.get(id(fnt), (28, 800))
        return clean, self.fallback_font(size, weight)

    def _kw(self, text: str) -> dict:
        arabic = any("\u0600" <= ch <= "\u06ff" for ch in text)
        if self.raqm:
            return {"direction": "rtl" if arabic else "ltr", "language": "ar" if arabic else None}
        return {}

    def width(self, text: str, fnt) -> float:
        text, fnt = self._resolve(text, fnt)
        return self.d.textlength(text, font=fnt, **self._kw(text))

    def fit(self, text: str, max_w: int, size: int, min_size: int, weight: int = 800):
        while size > min_size and self.width(text, self.font(size, weight)) > max_w:
            size -= 2
        fnt = self.font(size, weight)
        while self.width(text, fnt) > max_w and len(text) > 2:
            text = text[:-2].rstrip(" ،") + "…"
        return text, fnt

    def text(self, xy, text, fnt, fill, anchor="ra", shadow=True):
        text, fnt = self._resolve(text, fnt)
        kw = self._kw(text)
        x, y = int(round(xy[0])), int(round(xy[1]))
        if shadow:
            self.d.text((x + 2, y + 3), text, font=fnt, fill=(0, 8, 24),
                        anchor=anchor, **kw)
        self.d.text((x, y), text, font=fnt, fill=fill, anchor=anchor, **kw)

    def wrap(self, text: str, fnt, max_w: int, max_lines: int) -> list[str]:
        words, out, cur = text.split(), [], ""
        for word in words:
            trial = f"{cur} {word}".strip()
            if self.width(trial, fnt) <= max_w:
                cur = trial
                continue
            if cur:
                out.append(cur)
            cur = word
            if len(out) == max_lines:
                break
        if cur and len(out) < max_lines:
            out.append(cur)
        consumed = sum(len(line.split()) for line in out)
        if consumed < len(words) and out:
            out[-1] = out[-1].rstrip(" ،؛.") + "…"
        return out[:max_lines]

    def panel(self, box, fill, outline=None, width=2, radius=28):
        layer = self.Image.new("RGBA", self.img.size, (0, 0, 0, 0))
        _rrect(self.ImageDraw.Draw(layer), box, radius, fill=fill, outline=outline, width=width)
        self.img = self.Image.alpha_composite(self.img, layer)
        self.d = self.ImageDraw.Draw(self.img)

    def chip(self, right: int, top: int, label: str, strong: bool, size: int = 28) -> int:
        fnt = self.font(size, 800)
        w = int(self.width(label, fnt)) + 36
        h = size + 22
        if strong:
            _rrect(self.d, [right - w, top, right, top + h], h // 2, fill=ORANGE)
            self.text((right - 18, top + h // 2), label, fnt, NAVY, anchor="rm", shadow=False)
        else:
            _rrect(self.d, [right - w, top, right, top + h], h // 2, outline=ORANGE, width=3)
            self.text((right - 18, top + h // 2), label, fnt, (255, 200, 150), anchor="rm",
                      shadow=False)
        return right - w - 12

    # --- الخلفية ---
    def _background(self, path: Path | None):
        Image = self.Image
        report = self.report
        if path and Path(path).exists():
            src = Image.open(path).convert("RGB")
        elif path:
            import base64
            import io as _io
            from rasid_background import BACKGROUND_B64
            src = Image.open(_io.BytesIO(base64.b64decode(BACKGROUND_B64))).convert("RGB")
            scale = CARD_W / src.width
            src = src.resize((CARD_W, round(src.height * scale)), Image.LANCZOS)
            sun_y = int(src.height * 0.49) if src.height > CARD_H else CARD_H // 2 + 520
            top = max(0, min(src.height - CARD_H, sun_y - 520))
            img = src.crop((0, top, CARD_W, top + CARD_H)).convert("RGBA")
        else:  # بديل آمن إن غاب ملف الخلفية
            img = Image.new("RGBA", (CARD_W, CARD_H), NAVY + (255,))
            grad = Image.linear_gradient("L").resize((CARD_W, CARD_H))
            sky = Image.new("RGBA", (CARD_W, CARD_H), (24, 96, 150, 255))
            img = Image.composite(img, sky, grad)
        # تدرج كحلي للقراءة: أعلى وأسفل أغمق، الوسط يكشف الشمس في الأيام الهادئة
        tint, mid_alpha = THEME_TINT.get(report.theme, (NAVY, 40 if report.mode == "calm" else 95))
        mask = Image.new("L", (1, CARD_H))
        for y in range(CARD_H):
            p = y / CARD_H
            if p < 0.17:
                a = 150 - (150 - mid_alpha) * (p / 0.17)
            elif p < 0.47:
                a = mid_alpha
            else:
                a = mid_alpha + (225 - mid_alpha) * min(1, (p - 0.47) / 0.3)
            mask.putpixel((0, y), int(max(mid_alpha, a) if report.mode == "event" else a))
        mask = mask.resize((CARD_W, CARD_H))
        img = Image.composite(Image.new("RGBA", img.size, tint + (255,)), img, mask)
        overlay = Image.new("RGBA", img.size, (0, 0, 0, 0))
        od = self.ImageDraw.Draw(overlay)
        rng = random.Random(11)
        if report.theme == "rain":
            for _ in range(170):
                x, y = rng.randint(0, CARD_W), rng.randint(0, CARD_H)
                od.line([(x, y), (x - 12, y + 40)], fill=(170, 220, 255, rng.randint(30, 80)),
                        width=3)
        elif report.theme in ("snow", "cold"):
            for _ in range(150):
                x, y, r = rng.randint(0, CARD_W), rng.randint(0, CARD_H), rng.randint(2, 5)
                od.ellipse([x, y, x + r, y + r], fill=(235, 245, 255, rng.randint(60, 150)))
        elif report.theme == "heat":
            od.ellipse([CARD_W - 360, -220, CARD_W + 120, 260], fill=(255, 120, 40, 70))
        return Image.alpha_composite(img, overlay)

    # --- الأيقونات (بإحداثيات صحيحة ومضمونة على كل إصدارات Pillow) ---
    def icon(self, cx: float, cy: float, kind: str, s: float = 1.0):
        import math
        d = self.d
        sun, cloud, drop = (255, 200, 80), (240, 246, 255), (120, 205, 255)

        def pt(x: float, y: float) -> tuple[int, int]:
            return (int(round(x)), int(round(y)))

        def draw_sun(x: float, y: float, r: float, color):
            rr = max(4, int(round(r)))
            for a in range(0, 360, 45):
                ca, sa = math.cos(math.radians(a)), math.sin(math.radians(a))
                d.line([pt(x + ca * rr * 1.35, y + sa * rr * 1.35),
                        pt(x + ca * rr * 1.8, y + sa * rr * 1.8)],
                       fill=color, width=max(2, int(round(6 * s))))
            d.ellipse(_box(x - rr, y - rr, x + rr, y + rr), fill=color)

        def draw_cloud(x: float, y: float, color=cloud):
            d.ellipse(_box(x - 50 * s, y - 6 * s, x + 4 * s, y + 38 * s), fill=color)
            d.ellipse(_box(x - 24 * s, y - 30 * s, x + 36 * s, y + 38 * s), fill=color)
            d.ellipse(_box(x + 6 * s, y - 4 * s, x + 56 * s, y + 38 * s), fill=color)
            _rrect(d, (x - 46 * s, y + 14 * s, x + 52 * s, y + 40 * s), 10 * s, fill=color)

        if kind in ("clear", "hot"):
            draw_sun(cx, cy, 28 * s, (255, 120, 50) if kind == "hot" else sun)
        elif kind == "partly":
            draw_sun(cx - 22 * s, cy - 20 * s, 22 * s, sun)
            draw_cloud(cx + 6 * s, cy + 4 * s)
        elif kind == "cloudy":
            draw_cloud(cx, cy - 6 * s)
        elif kind == "fog":
            bh = max(4, int(round(9 * s)))
            for i, w in enumerate((56, 44, 56, 38)):
                y = int(round(cy - 28 * s + i * 19 * s))
                _rrect(d, (cx - w * s, y, cx + w * s, y + bh), bh // 2, fill=(220, 228, 236))
        elif kind == "wind":
            lw = max(2, int(round(6 * s)))
            for i, w in enumerate((60, 44, 52)):
                y = int(round(cy - 24 * s + i * 24 * s))
                x0 = int(round(cx - 52 * s))
                x1 = max(x0 + 8, int(round(cx - 52 * s + w * 1.65 * s)))
                d.line([(x0, y), (x1, y)], fill=cloud, width=lw)
                dx = max(5, int(round(11 * s)))
                dy = max(10, int(round(18 * s)))
                d.arc(_box(x1 - dx, y - dy, x1 + dx, y),
                      start=-90, end=180, fill=cloud, width=min(lw, max(2, dy // 2)))
        else:  # rain, storm, snow
            draw_cloud(cx, cy - 18 * s, (225, 235, 248) if kind != "storm" else (190, 198, 220))
            if kind == "rain":
                for dx in (-30, 0, 30):
                    x = cx + dx * s
                    d.line([pt(x, cy + 30 * s), pt(x - 10 * s, cy + 58 * s)], fill=drop,
                           width=max(2, int(round(7 * s))))
            elif kind == "snow":
                rr = max(3, int(round(7 * s)))
                for dx in (-30, 0, 30):
                    x, y = cx + dx * s, cy + 44 * s
                    d.ellipse(_box(x - rr, y - rr, x + rr, y + rr), fill=WHITE)
            else:
                d.polygon([pt(cx + 6 * s, cy + 22 * s), pt(cx - 16 * s, cy + 52 * s),
                           pt(cx - 2 * s, cy + 52 * s), pt(cx - 12 * s, cy + 78 * s),
                           pt(cx + 20 * s, cy + 42 * s), pt(cx + 4 * s, cy + 42 * s)],
                          fill=(255, 210, 60))

    def triangle(self, x: float, y: float, up: bool, color, s: float = 1.0):
        ix, iy = int(round(x)), int(round(y))
        dx, dy_a, dy_b = max(4, int(round(8 * s))), max(4, int(round(8 * s))), max(3, int(round(6 * s)))
        if up:
            self.d.polygon([(ix, iy - dy_a), (ix - dx, iy + dy_b), (ix + dx, iy + dy_b)], fill=color)
        else:
            self.d.polygon([(ix, iy + dy_a), (ix - dx, iy - dy_b), (ix + dx, iy - dy_b)], fill=color)

    # --- الأقسام ---
    def header(self):
        r = self.report
        self.text((CARD_W - 52, 40), "الراصد | طقس الجزائر", self.font(52, 900), WHITE)
        self.text((CARD_W - 52, 110), arabic_date(r.moment), self.font(30, 700), MUTED)
        self.text((52, 46), "Random ideas", self.font(32, 900), (255, 190, 120), anchor="la")
        self.text((52, 92), "@RandomIdeasLiveDz", self.font(24, 700), MUTED, anchor="la")
        label, strong = {"event": ("حدث اليوم" + (" · قوي" if r.max_level >= 3 else ""), True),
                         "normal": ("يوم عادي", False), "calm": ("يوم هادئ", False)}[r.mode]
        fnt = self.font(30, 900)
        w = int(self.width(label, fnt)) + 44
        x1, y0 = CARD_W - 52, 160
        if strong:
            _rrect(self.d, [x1 - w, y0, x1, y0 + 50], 25, fill=ORANGE)
            self.text((x1 - 22, y0 + 25), label, fnt, NAVY, anchor="rm", shadow=False)
        else:
            _rrect(self.d, [x1 - w, y0, x1, y0 + 50], 25, fill=(14, 40, 78), outline=SKY, width=3)
            self.text((x1 - 22, y0 + 25), label, fnt, SKY, anchor="rm", shadow=False)
        return 232

    def metrics(self, c: CityReport) -> list[tuple[str, str]]:
        out: list[tuple[str, str]] = []
        kinds = [h.kind for h in c.hazards]
        rain = c.rain_mm or 0
        for kind in kinds:
            if kind in ("rain", "storm") and rain >= 1:
                out.append(("المطر", f"{mm(rain)} ملم"))
            if kind in ("rain", "storm") and c.rain_prob is not None:
                out.append(("الاحتمال", f"{round(c.rain_prob)}%"))
            if kind == "snow" and c.snow_cm:
                out.append(("الثلج", f"{mm(c.snow_cm)} سم"))
            if kind in ("cold", "freeze"):
                out.append(("الصغرى", self._deg(c.tmin)))
                if c.app_min is not None and c.tmin is not None and c.app_min <= c.tmin - 3:
                    out.append(("الإحساس", self._deg(c.app_min)))
            if kind == "heat":
                out.append(("العظمى", self._deg(c.tmax)))
            if kind == "wind" and c.gust is not None:
                out.append(("الهبات", f"{round(c.gust)} كم/س"))
        out += [("العظمى", self._deg(c.tmax)), ("الصغرى", self._deg(c.tmin)),
                ("الآن", self._deg(c.now))]
        if c.gust is not None:
            out.append(("الهبات", f"{round(c.gust)} كم/س"))
        seen, unique = set(), []
        for label, value in out:
            if label not in seen and value:
                seen.add(label)
                unique.append((label, value))
        return unique[:4]

    @staticmethod
    def _deg(value: float | None) -> str:
        if value is None:
            return ""
        number = round(value) or 0
        return f"{number}°"

    # أبعاد بطاقة الحدث والتذييل: تُحسب قبل الرسم لمنع التداخل أو القص
    HERO_FULL = {"act": 31, "line": 44, "base": 362, "pad": 22, "max_lines": 3}
    HERO_COMPACT = {"act": 28, "line": 40, "base": 186, "pad": 18, "max_lines": 2}
    MIN_TILE_H = 100
    FOOT_TOP = CARD_H - 168

    def _hero_lines(self, c: CityReport, compact: bool) -> list[str]:
        spec = self.HERO_COMPACT if compact else self.HERO_FULL
        fnt = self.font(spec["act"], 700)
        label_w = self.width("القرار:", self.font(spec["act"], 900)) + 14
        return self.wrap(combined_action(c.hazards), fnt, int(CARD_W - 80 - 60 - label_w),
                         spec["max_lines"])

    def hero_height(self, c: CityReport, compact: bool) -> int:
        spec = self.HERO_COMPACT if compact else self.HERO_FULL
        return spec["base"] + len(self._hero_lines(c, compact)) * spec["line"] + spec["pad"]

    def hero(self, c: CityReport, top: int, compact: bool) -> int:
        spec = self.HERO_COMPACT if compact else self.HERO_FULL
        x0, x1 = 40, CARD_W - 40
        inner_r = x1 - 30
        act_lines = self._hero_lines(c, compact)
        height = self.hero_height(c, compact)
        self.panel([x0, top, x1, top + height], (6, 18, 40, 210), outline=ORANGE + (255,),
                   width=4, radius=34)
        right = inner_r
        for h in c.hazards[:3]:
            right = self.chip(right, top + (20 if compact else 24), h.label, h.level >= 2,
                              26 if compact else 28)
        sub = f"{c.city.region} · {c.condition}" if c.condition else c.city.region
        if compact:
            name, fnt = self.fit(c.city.name, 400, 48, 34, 900)
            self.text((inner_r, top + 78), name, fnt, WHITE)
            sub, sf = self.fit(sub, int(x1 - x0 - 230 - self.width(name, fnt)), 26, 20, 700)
            self.text((inner_r - int(self.width(name, fnt)) - 24, top + 92), sub, sf, MUTED)
            self.icon(x0 + 84, top + 104, _icon_kind(c), 0.75)
            line = "   ".join(f"{label} {value}" for label, value in self.metrics(c)[:3])
            line, lf = self.fit(line, x1 - x0 - 230, 28, 20, 800)
            self.text((inner_r, top + 140), line, lf, (255, 214, 170))
            y = top + spec["base"]
        else:
            name, fnt = self.fit(c.city.name, 560, 68, 44, 900)
            self.text((inner_r, top + 86), name, fnt, WHITE)
            sub, sf = self.fit(sub, 640, 28, 20, 700)
            self.text((inner_r, top + 188), sub, sf, MUTED)
            self.icon(x0 + 150, top + 128, _icon_kind(c), 1.3)
            vals = self.metrics(c)
            y = top + 240
            gap, n = 14, max(1, len(vals))
            bw = (x1 - x0 - 48 - gap * (n - 1)) / n
            for i, (label, value) in enumerate(vals):  # الأهم يمينًا
                bx1 = x1 - 24 - i * (bw + gap)
                bx0 = bx1 - bw
                self.panel([bx0, y, bx1, y + 100], (255, 255, 255, 20),
                           outline=SKY + (170,), width=2, radius=22)
                cx = (bx0 + bx1) / 2
                self.text((cx, y + 12), label, self.font(24, 700), MUTED, anchor="ma", shadow=False)
                v, vf = self.fit(value, int(bw - 20), 38, 26, 900)
                self.text((cx, y + 66), v, vf, WHITE, anchor="mm", shadow=False)
            y = top + spec["base"]
        label_font = self.font(spec["act"], 900)
        self.text((inner_r, y), "القرار:", label_font, ORANGE)
        label_w = int(self.width("القرار:", label_font)) + 14
        act_font = self.font(spec["act"], 700)
        for i, line in enumerate(act_lines):
            self.text((inner_r - label_w, y + i * spec["line"]), line, act_font, WHITE)
        return top + height

    def tile(self, c: CityReport, box, highlight: bool):
        x0, y0, x1, y1 = _box(box[0], box[1], box[2], box[3])
        h, w = y1 - y0, x1 - x0
        outline = ORANGE + (255,) if highlight else (150, 210, 255, 110)
        self.panel([x0, y0, x1, y1], (6, 20, 44, 190), outline=outline,
                   width=3 if highlight else 2, radius=24)
        big = h >= 118
        name_size, sub_size = (34, 22) if big else (31, 21)
        name, nf = self.fit(c.city.short, int(w - 22 - 262), name_size, 22, 900)
        note = c.hazards[0].label if c.hazards else ""
        sub, sf = self.fit(note or c.city.region, int(w - 22 - 262), sub_size, 16, 700)
        block = name_size + 14 + sub_size
        name_top = y0 + (h - block) / 2 - 6
        self.text((x1 - 22, name_top), name, nf, WHITE)
        self.text((x1 - 22, name_top + name_size + 14), sub, sf,
                  (255, 190, 130) if note else MUTED)
        cx_icon = x0 + 58
        self.icon(cx_icon, y0 + h * 0.40, _icon_kind(c), 0.5 if big else 0.44)
        if c.rain_prob is not None and c.rain_prob >= 20:
            self.text((cx_icon, y1 - (36 if big else 32)), f"{round(c.rain_prob)}%",
                      self.font(22 if big else 20, 800), SKY, anchor="ma", shadow=False)
        if c.missing:
            self.text((x0 + 190, y0 + h / 2), "بيانات ناقصة", self.font(24, 700), MUTED,
                      anchor="mm")
            return
        tx = x0 + 150
        self.triangle(tx - 26, y0 + h * 0.33, True, ORANGE, 1.1 if big else 0.95)
        self.text((tx, y0 + h * 0.33), self._deg(c.tmax), self.font(42 if big else 38, 900),
                  WHITE, anchor="lm")
        self.triangle(tx - 26, y0 + h * 0.70, False, SKY, 1.1 if big else 0.95)
        self.text((tx, y0 + h * 0.70), self._deg(c.tmin), self.font(32 if big else 29, 800),
                  MUTED, anchor="lm")

    def legend(self, box):
        x0, y0, x1, y1 = _box(box[0], box[1], box[2], box[3])
        h = y1 - y0
        self.panel([x0, y0, x1, y1], (6, 20, 44, 110), outline=(150, 210, 255, 70), width=2,
                   radius=24)
        fnt = self.font(22, 700)
        rows = [("up", "العظمى"), ("down", "الصغرى"), ("pct", "احتمال المطر")]
        step = h / (len(rows) + 1)
        for i, (kind, label) in enumerate(rows, start=1):
            y = y0 + step * i
            if kind == "pct":
                self.text((x1 - 22, y), "%", self.font(22, 900), SKY, anchor="rm", shadow=False)
            else:
                self.triangle(x1 - 30, y, kind == "up", ORANGE if kind == "up" else SKY, 0.9)
            self.text((x1 - 52, y), label, fnt, MUTED, anchor="rm", shadow=False)

    def grid_rows(self, n: int) -> int:
        return (n + 1) // 2

    def tile_height(self, n: int, top: float, bottom: float) -> float:
        rows = self.grid_rows(n)
        return (bottom - top - 14 * (rows - 1)) / rows if rows else 999

    def grid(self, cities: list[CityReport], top: float, bottom: float, highlight_level: int):
        if not cities:
            return
        gap, rows = 14, self.grid_rows(len(cities))
        tile_h = min(150, self.tile_height(len(cities), top, bottom))
        tile_w = (CARD_W - 80 - gap) / 2
        start = bottom - (tile_h * rows + gap * (rows - 1))  # الشبكة ملتصقة بالتذييل
        slots = list(cities) + ([None] if len(cities) % 2 else [])
        for i, c in enumerate(slots):
            row, col = divmod(i, 2)
            x1 = CARD_W - 40 - col * (tile_w + gap)  # العمود الأول يمينًا
            y0 = start + row * (tile_h + gap)
            box = (x1 - tile_w, y0, x1, y0 + tile_h)
            if c is None:
                self.legend(box)
            else:
                self.tile(c, box, c.level >= highlight_level)

    def _text_bottom(self, xy, text: str, fnt, anchor: str = "ra") -> int:
        clean, resolved = self._resolve(text, fnt)
        box = self.d.textbbox((int(round(xy[0])), int(round(xy[1]))), clean, font=resolved,
                              anchor=anchor, **self._kw(clean))
        return box[3]

    def footer(self, line: str | None):
        r = self.report
        cap = r.cities[0]
        rows: list[tuple[str, object, tuple[int, int, int], int]] = []
        if line:
            fnt = self.font(25, 800)
            parts = self.wrap(line, fnt, CARD_W - 104, 1)
            if parts:
                rows.append((parts[0], fnt, SKY, 0))
        if cap.sunrise and cap.sunset:
            rows.append((f"العاصمة: الشروق {cap.sunrise} · الغروب {cap.sunset}",
                         self.font(24, 700), (255, 226, 196), 40))
        rows.append(("المصدر: Open-Meteo · تصنيف آلي وليس نشرة رسمية",
                     self.font(21, 700), MUTED, 78))
        y = self.FOOT_TOP + 14
        last_text, last_fnt, _, last_dy = rows[-1]
        bottom = self._text_bottom((CARD_W - 52, y + last_dy), last_text, last_fnt)
        if bottom > CARD_H - 22:
            y -= (bottom - (CARD_H - 22))
        y = max(self.FOOT_TOP + 4, y)
        for text, fnt, fill, dy in rows:
            self.text((CARD_W - 52, y + dy), text, fnt, fill)

    def event_layout(self) -> tuple[list[tuple[CityReport, bool]], float]:
        """أغنى تخطيط تبقى فيه بطاقات المدن مقروءة (ارتفاع لا يقل عن MIN_TILE_H)."""
        r, top, bottom = self.report, self.header_bottom, self.FOOT_TOP
        options = [((False,), 1)]
        if len(r.heroes) > 1:
            options.insert(0, ((False, True), 2))
        options.append(((True,), 1))
        chosen = None
        for compacts, k in options:
            heroes = r.heroes[:k]
            y = top + sum(self.hero_height(h, cp) for h, cp in zip(heroes, compacts))
            y += 14 * (len(heroes) - 1) + 16
            n_rest = len(r.cities) - len(heroes)
            chosen = (list(zip(heroes, compacts)), y)
            if n_rest == 0 or self.tile_height(n_rest, y, bottom) >= self.MIN_TILE_H:
                break
        return chosen

    def render(self) -> bytes:
        r = self.report
        self.header_bottom = top = self.header()
        foot_top = self.FOOT_TOP
        if r.mode == "event":
            plan, _ = self.event_layout()
            y = top
            for i, (hero, compact) in enumerate(plan):
                y = self.hero(hero, y + (14 if i else 0), compact)
            shown = [h for h, _ in plan]
            rest = sorted([c for c in r.cities if c not in shown], key=lambda c: (-c.level, c.order))
            self.grid(rest, y + 16, foot_top, highlight_level=2)
            self.footer(r.others_line)
        elif r.mode == "normal":
            fnt = self.font(29, 800)
            lines = []
            for entry in [d for d in r.decision if d != r.others_line]:
                lines += self.wrap(entry, fnt, CARD_W - 150, 2)
            lines = lines[:4]
            h = 80 + len(lines) * 46
            self.panel([40, top, CARD_W - 40, top + h], (6, 18, 40, 195), outline=SKY + (200,),
                       width=3, radius=30)
            self.text((CARD_W - 72, top + 20), "قرار اليوم", self.font(32, 900), ORANGE)
            for i, line in enumerate(lines):
                self.text((CARD_W - 72, top + 70 + i * 46), line, fnt, WHITE)
            ordered = sorted(r.cities, key=lambda c: (-c.level, c.order))
            self.grid(ordered, top + h + 20, foot_top, highlight_level=1)
            self.footer(r.others_line)
        else:
            title, tf = self.fit("يوم هادئ في كل المدن", CARD_W - 104, 64, 40, 900)
            self.text((CARD_W - 52, top + 10), title, tf, WHITE)
            fnt = self.font(30, 700)
            y = top + 96
            for line in self.wrap(r.decision[-1], fnt, CARD_W - 104, 2):
                self.text((CARD_W - 52, y), line, fnt, (255, 226, 196))
                y += 44
            self.grid(r.cities, 640, foot_top, highlight_level=9)
            self.footer("قرار اليوم: يوم مناسب للتنقل والأشغال الخارجية.")
        buffer = io.BytesIO()
        self.img.convert("RGB").save(buffer, "JPEG", quality=90, optimize=True)
        return buffer.getvalue()


def render_card(report: Report, background: Path | None = BACKGROUND_PATH,
                allow_download: bool = False) -> bytes:
    return _Card(report, background, allow_download).render()


# ---------- عينات للتشغيل الجاف ----------
def load_sample(path: str | Path) -> tuple[list[dict], datetime | None]:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    moment = datetime.fromisoformat(data["moment"]).replace(tzinfo=TZ) if data.get("moment") else None
    return data["places"], moment
