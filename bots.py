#!/usr/bin/env python3
"""نموذج أولي جاف لقناة النشرة الذكية.

الافتراضي: جلب وتنسيق وطباعة فقط، دون نشر.
النشر لا يحدث إلا بخيار --send مع توكن البوت في متغير بيئة
واسم قناة مؤكد صراحة في سطر الأوامر.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Africa/Algiers")
STATE_PATH = Path(__file__).with_name("state.json")
USER_AGENT = "RandomIdeasSmartBulletin/0.1 (trial; contact via channel)"

CITIES = [
    ("الجزائر العاصمة", 36.7538, 3.0588),
    ("وهران", 35.6969, -0.6331),
    ("قسنطينة", 36.3650, 6.6147),
    ("عنابة", 36.9000, 7.7667),
    ("تمنراست", 22.7850, 5.5228),
]

WEATHER_CODES = {
    0: "صافي",
    1: "صافي غالبًا",
    2: "غائم جزئيًا",
    3: "غائم",
    45: "ضباب",
    48: "ضباب متجمد",
    51: "رذاذ خفيف",
    53: "رذاذ",
    55: "رذاذ كثيف",
    56: "رذاذ متجمد خفيف",
    57: "رذاذ متجمد كثيف",
    61: "مطر خفيف",
    63: "مطر",
    65: "مطر غزير",
    66: "مطر متجمد خفيف",
    67: "مطر متجمد غزير",
    71: "ثلج خفيف",
    73: "ثلج",
    75: "ثلج كثيف",
    77: "حبيبات ثلج",
    80: "زخات خفيفة",
    81: "زخات",
    82: "زخات عنيفة",
    85: "زخات ثلج خفيفة",
    86: "زخات ثلج كثيفة",
    95: "عاصفة رعدية",
    96: "عاصفة رعدية مع برد خفيف",
    99: "عاصفة رعدية مع برد كثيف",
}

ARABIC_WEEKDAYS = {
    0: "الاثنين",
    1: "الثلاثاء",
    2: "الأربعاء",
    3: "الخميس",
    4: "الجمعة",
    5: "السبت",
    6: "الأحد",
}

ARABIC_MONTHS = {
    1: "جانفي",
    2: "فيفري",
    3: "مارس",
    4: "أفريل",
    5: "ماي",
    6: "جوان",
    7: "جويلية",
    8: "أوت",
    9: "سبتمبر",
    10: "أكتوبر",
    11: "نوفمبر",
    12: "ديسمبر",
}


def fetch_json(url: str, headers: dict[str, str] | None = None) -> dict | list:
    request = urllib.request.Request(
        url,
        headers={"User-Agent": USER_AGENT, **(headers or {})},
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.loads(response.read().decode("utf-8"))


def arabic_date(moment: datetime) -> str:
    return (
        f"{ARABIC_WEEKDAYS[moment.weekday()]} {moment.day} "
        f"{ARABIC_MONTHS[moment.month]} {moment.year}"
    )


def weather_post() -> str:
    latitudes = ",".join(str(city[1]) for city in CITIES)
    longitudes = ",".join(str(city[2]) for city in CITIES)
    params = urllib.parse.urlencode(
        {
            "latitude": latitudes,
            "longitude": longitudes,
            "current": "temperature_2m,weather_code,wind_speed_10m",
            "daily": (
                "temperature_2m_max,temperature_2m_min,"
                "precipitation_probability_max,sunrise,sunset"
            ),
            "forecast_days": 1,
            "timezone": "Africa/Algiers",
        }
    )
    data = fetch_json(f"https://api.open-meteo.com/v1/forecast?{params}")
    places = data if isinstance(data, list) else [data]
    if len(places) != len(CITIES):
        raise RuntimeError(f"Open-Meteo أعاد {len(places)} مواقع بدل {len(CITIES)}")

    now = datetime.now(TZ)
    lines = [f"🌦️ طقس الجزائر — {arabic_date(now)}", ""]
    for (name, _, _), place in zip(CITIES, places, strict=True):
        current = place["current"]
        daily = place["daily"]
        condition = WEATHER_CODES.get(int(current["weather_code"]), "حالة غير معروفة")
        rain = daily["precipitation_probability_max"][0]
        rain_text = f"، احتمال مطر {round(rain)}%" if rain is not None and rain >= 20 else ""
        lines.append(
            f"{name}: {round(current['temperature_2m'])}° الآن، {condition}، "
            f"العظمى {round(daily['temperature_2m_max'][0])}° "
            f"والصغرى {round(daily['temperature_2m_min'][0])}°{rain_text}"
        )

    algiers_daily = places[0]["daily"]
    sunrise = algiers_daily["sunrise"][0][-5:]
    sunset = algiers_daily["sunset"][0][-5:]
    lines.extend(
        [
            "",
            f"الجزائر العاصمة: الشروق {sunrise} · الغروب {sunset}",
            "المصدر: Open-Meteo",
            "#طقس_الجزائر",
        ]
    )
    return "\n".join(lines)


def load_state() -> dict:
    if not STATE_PATH.exists():
        return {"seen": []}
    return json.loads(STATE_PATH.read_text(encoding="utf-8"))


def save_state(state: dict) -> None:
    STATE_PATH.write_text(
        json.dumps(state, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def fingerprint(text: str) -> str:
    normalized = re.sub(r"\W+", " ", text.casefold()).strip()
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def tech_candidates(limit: int = 8) -> str:
    query = (
        '("artificial intelligence" OR "AI model" OR cybersecurity OR smartphone) '
        "sourcelang:english"
    )
    params = urllib.parse.urlencode(
        {
            "query": query,
            "mode": "artlist",
            "maxrecords": 30,
            "timespan": "1d",
            "sort": "datedesc",
            "format": "json",
        }
    )
    try:
        data = fetch_json(f"https://api.gdeltproject.org/api/v2/doc/doc?{params}")
    except urllib.error.HTTPError as error:
        if error.code == 429:
            return (
                "GDELT رد الآن بـ429: طلبات كثيرة. "
                "لا نعيد المحاولة فورًا؛ ننتظر الدورة التالية ونعتمد Cache ومنع التكرار."
            )
        raise
    articles = data.get("articles", []) if isinstance(data, dict) else []
    state = load_state()
    seen = set(state.get("seen", []))

    lines = [
        "مرشحو أخبار التقنية من GDELT — للمراجعة والتلخيص بالعربية، لا للنشر المباشر",
        "",
    ]
    accepted = 0
    for article in articles:
        title = (article.get("title") or "").strip()
        url = (article.get("url") or "").strip()
        if not title or not url:
            continue
        mark = fingerprint(f"{title} {url}")
        if mark in seen:
            continue
        seen.add(mark)
        accepted += 1
        domain = article.get("domain") or urllib.parse.urlparse(url).netloc
        lines.append(f"{accepted}. {title}")
        lines.append(f"   {domain} — {url}")
        if accepted >= limit:
            break

    if accepted == 0:
        lines.append("لا مرشح جديد في آخر يوم بعد منع التكرار.")
    state["seen"] = sorted(seen)[-500:]
    save_state(state)
    return "\n".join(lines)


def sports_post() -> str:
    key = os.environ.get("API_FOOTBALL_KEY", "").strip()
    today = datetime.now(TZ).date().isoformat()
    if not key:
        return (
            "⚽ بوت الرياضة جاهز للربط، لكن مفتاح API-Football غير موجود بعد.\n"
            "عند توفره في Secrets سنجلب مواعيد اليوم بطلب واحد، "
            "ونحترم سقف 100 طلب يوميًا في الخطة المجانية.\n"
            "#رياضة"
        )

    params = urllib.parse.urlencode(
        {"date": today, "timezone": "Africa/Algiers"}
    )
    data = fetch_json(
        f"https://v3.football.api-sports.io/fixtures?{params}",
        headers={"x-apisports-key": key},
    )
    fixtures = data.get("response", []) if isinstance(data, dict) else []
    lines = [f"⚽ مباريات اليوم — {arabic_date(datetime.now(TZ))}", ""]
    for item in fixtures[:20]:
        fixture = item.get("fixture", {})
        league = item.get("league", {})
        teams = item.get("teams", {})
        kickoff = fixture.get("date", "")[11:16]
        home = teams.get("home", {}).get("name", "?")
        away = teams.get("away", {}).get("name", "?")
        lines.append(f"{kickoff} {home} × {away} — {league.get('name', '')}")
    if len(lines) == 2:
        lines.append("لا مباريات في القائمة المسترجعة اليوم.")
    lines.extend(["", "المصدر: API-Football", "#رياضة"])
    return "\n".join(lines)


BOT_TOKEN_ENV = {
    "weather": "WEATHER_BOT_TOKEN",
    "tech": "TECH_BOT_TOKEN",
    "sports": "SPORTS_BOT_TOKEN",
}


def send_telegram(section: str, channel: str, text: str) -> dict:
    token = os.environ.get(BOT_TOKEN_ENV[section], "").strip()
    if not token:
        raise RuntimeError(f"متغير البيئة {BOT_TOKEN_ENV[section]} غير موجود")
    if not channel.startswith("@"):
        raise RuntimeError("اسم القناة المؤكد يجب أن يبدأ بـ @")
    payload = urllib.parse.urlencode(
        {
            "chat_id": channel,
            "text": text,
            "disable_notification": "true",
            "disable_web_page_preview": "false",
        }
    ).encode("utf-8")
    request = urllib.request.Request(
        f"https://api.telegram.org/bot{token}/sendMessage",
        data=payload,
        headers={"User-Agent": USER_AGENT},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        result = json.loads(response.read().decode("utf-8"))
    if not result.get("ok"):
        raise RuntimeError(f"Telegram رفض النشر: {result}")
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description="بوتات النشرة الذكية — نموذج أولي")
    parser.add_argument("section", choices=["weather", "tech", "sports"])
    parser.add_argument("--send", action="store_true", help="انشر فعليًا بدل الطباعة")
    parser.add_argument("--channel", help="اسم القناة المؤكد، مثل @RandomIdeasLiveDz")
    args = parser.parse_args()

    builders = {
        "weather": weather_post,
        "tech": tech_candidates,
        "sports": sports_post,
    }
    text = builders[args.section]()
    print(text)

    if args.send:
        if args.section == "tech":
            raise SystemExit("قسم التقنية مرشحون للمراجعة فقط، ولا يُنشر مباشرة")
        if not args.channel:
            raise SystemExit("النشر يحتاج --channel باسم القناة المؤكد")
        result = send_telegram(args.section, args.channel, text)
        message_id = result["result"]["message_id"]
        print(f"\nنُشر في {args.channel}، message_id={message_id}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
