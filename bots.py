#!/usr/bin/env python3
"""نموذج أولي جاف لقناة النشرة الذكية.

الافتراضي: جلب وتنسيق وطباعة فقط، دون نشر.
النشر لا يحدث إلا بخيار --send مع توكن البوت في متغير بيئة
واسم قناة مؤكد صراحة في سطر الأوامر.
"""

from __future__ import annotations

import argparse
import io
import math
import random
import uuid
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


def weather_data() -> list[dict]:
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
    return places


def decision_line(places: list[dict]) -> str:
    rains = [(CITIES[i][0], places[i]["daily"]["precipitation_probability_max"][0] or 0)
             for i in range(len(CITIES))]
    wettest, rain = max(rains, key=lambda item: item[1])
    coldest = min(places[i]["daily"]["temperature_2m_min"][0] for i in range(len(CITIES)))
    hottest = max(places[i]["daily"]["temperature_2m_max"][0] for i in range(len(CITIES)))
    windiest = max(places[i]["current"]["wind_speed_10m"] for i in range(len(CITIES)))
    if rain >= 80:
        return f"قرار اليوم: مظلة في اليد، فاحتمال المطر يبلغ {round(rain)}% في {wettest}."
    if coldest <= 6:
        return "قرار اليوم: معطف ثقيل صباحًا، فالبرد حاضر في المرتفعات."
    if hottest >= 35:
        return "قرار اليوم: ماء وظل في الظهيرة، فالحرارة مرتفعة جنوبًا."
    if windiest >= 40:
        return "قرار اليوم: انتبه للرياح القوية في الطرق المفتوحة."
    if rain >= 40:
        return "قرار اليوم: خذ احتياطك، فزخات محتملة في بعض المدن."
    return "قرار اليوم: أجواء مستقرة، يوم مناسب للخروج والتنقل."


def weather_caption(places: list[dict]) -> str:
    now = datetime.now(TZ)
    alg = places[0]["daily"]
    return "\n".join([
        f"🌦️ طقس الجزائر — {arabic_date(now)}",
        decision_line(places),
        f"الجزائر العاصمة: الشروق {alg['sunrise'][0][-5:]} · الغروب {alg['sunset'][0][-5:]}",
        "المصدر: Open-Meteo",
        "#طقس_الجزائر",
    ])


def weather_post(places: list[dict] | None = None) -> str:
    places = places or weather_data()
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


# ---------- بطاقة الطقس البصرية ----------
CARD_W, CARD_H = 1080, 1350
FONT_URLS = {
    900: "https://cdn.jsdelivr.net/fontsource/fonts/cairo@latest/arabic-900-normal.ttf",
    700: "https://cdn.jsdelivr.net/fontsource/fonts/cairo@latest/arabic-700-normal.ttf",
}
LOCAL_FONTS = {
    900: "/home/hatch/workspace/your_files/random-ideas-2026-12-22-26/hook-cards/Cairo-Black.ttf",
    700: "/home/hatch/workspace/your_files/random-ideas-2026-12-22-26/hook-cards/Cairo-Bold.ttf",
}


def _font_path(weight: int) -> str:
    local = Path(LOCAL_FONTS[weight])
    if local.exists():
        return str(local)
    cached = Path(f"/tmp/cairo-{weight}.ttf")
    if not cached.exists():
        request = urllib.request.Request(FONT_URLS[weight], headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(request, timeout=30) as response:
            cached.write_bytes(response.read())
    return str(cached)


def _palette(codes: list[int]) -> tuple[tuple, tuple, tuple, str]:
    if any(code >= 95 for code in codes):
        return (24, 18, 54), (52, 36, 96), (240, 170, 60), "storm"
    if any(code in (71, 73, 75, 77, 85, 86) for code in codes):
        return (38, 64, 104), (110, 150, 190), (235, 244, 252), "snow"
    if any(code >= 51 for code in codes):
        return (16, 38, 72), (30, 78, 122), (58, 110, 158), "rain"
    if any(code in (45, 48) for code in codes):
        return (52, 66, 84), (96, 116, 136), (214, 226, 236), "fog"
    if all(code <= 1 for code in codes):
        return (12, 44, 96), (24, 110, 160), (248, 156, 64), "clear"
    return (10, 32, 74), (13, 84, 128), (240, 140, 60), "cloudy"


def render_weather_card(places: list[dict]) -> bytes:
    from PIL import Image, ImageDraw, ImageFont

    def font(size: int, weight: int = 900):
        return ImageFont.truetype(_font_path(weight), size)

    codes = [int(place["current"]["weather_code"]) for place in places]
    top, mid, bot, mood = _palette(codes)
    img = Image.new("RGB", (CARD_W, CARD_H))
    px = img.load()
    for y in range(CARD_H):
        t = y / CARD_H
        if t < 0.72:
            s = t / 0.72
            color = tuple(int(top[i] + (mid[i] - top[i]) * s) for i in range(3))
        else:
            s = (t - 0.72) / 0.28
            color = tuple(int(mid[i] + (bot[i] - mid[i]) * s) for i in range(3))
        for x in range(0, CARD_W, 4):
            for dx in range(4):
                px[x + dx, y] = color
    img = img.convert("RGBA")
    overlay = Image.new("RGBA", (CARD_W, CARD_H), (0, 0, 0, 0))
    od = ImageDraw.Draw(overlay)
    rng = random.Random(7)
    if mood in ("clear", "cloudy", "storm"):
        for _ in range(90):
            x, y = rng.randint(0, CARD_W), rng.randint(0, 420)
            r = rng.choice((1, 2, 2, 3))
            od.ellipse([x, y, x + r, y + r], fill=(255, 255, 255, rng.randint(60, 170)))
    if mood in ("rain", "storm"):
        for _ in range(130):
            x, y = rng.randint(0, CARD_W), rng.randint(0, CARD_H)
            od.line([x, y, x - 14, y + 44], fill=(170, 220, 255, rng.randint(28, 80)), width=3)
    if mood == "snow":
        for _ in range(160):
            x, y = rng.randint(0, CARD_W), rng.randint(0, CARD_H)
            r = rng.randint(2, 5)
            od.ellipse([x, y, x + r, y + r], fill=(255, 255, 255, rng.randint(70, 180)))
    if mood == "clear":
        od.ellipse([CARD_W - 330, -190, CARD_W + 90, 230], fill=(255, 196, 84, 120))
        od.ellipse([CARD_W - 250, -120, CARD_W + 10, 140], fill=(255, 214, 120, 150))
    img = Image.alpha_composite(img, overlay)
    d = ImageDraw.Draw(img)

    def rtl(xy, text, fnt, fill, anchor="ra"):
        d.text(xy, text, font=fnt, fill=fill, anchor=anchor, direction="rtl", language="ar")

    def icon(cx, cy, code, s=0.92):
        if code in (0, 1, 2):
            r = int(30 * s)
            for a in range(0, 360, 45):
                x1 = cx - 46 * s + math.cos(math.radians(a)) * 44 * s
                y1 = cy - 26 * s + math.sin(math.radians(a)) * 44 * s
                x2 = cx - 46 * s + math.cos(math.radians(a)) * 58 * s
                y2 = cy - 26 * s + math.sin(math.radians(a)) * 58 * s
                d.line([x1, y1, x2, y2], fill=(255, 205, 80), width=max(3, int(6 * s)))
            d.ellipse([cx - 46 * s - r, cy - 26 * s - r, cx - 46 * s + r, cy - 26 * s + r],
                      fill=(255, 205, 80))
        if code != 0:
            cloud = (245, 248, 255)
            d.ellipse([cx - 62 * s, cy - 8 * s, cx + 6 * s, cy + 44 * s], fill=cloud)
            d.ellipse([cx - 30 * s, cy - 34 * s, cx + 48 * s, cy + 44 * s], fill=cloud)
            d.ellipse([cx + 8 * s, cy - 4 * s, cx + 70 * s, cy + 44 * s], fill=cloud)
            d.rounded_rectangle([cx - 58 * s, cy + 18 * s, cx + 66 * s, cy + 46 * s],
                                radius=int(10 * s), fill=cloud)
        if code >= 51:
            for dx in (-42, -8, 26):
                x = cx + dx * s
                d.line([x, cy + 58 * s, x - 12 * s, cy + 92 * s],
                       fill=(120, 205, 255), width=max(3, int(7 * s)))

    now = datetime.now(TZ)
    rtl((CARD_W - 64, 50), "الراصد | طقس الجزائر", font(46), (255, 255, 255))
    rtl((CARD_W - 64, 118), arabic_date(now), font(34, 700), (205, 228, 248))
    d.text((64, 56), "Random ideas", font=font(34), fill=(255, 214, 140), anchor="la")
    rtl((196, 108), "النشرة الذكية", font(30, 700), (205, 228, 248))

    y, card_h, gap = 188, 182, 13
    for (name, _, _), place in zip(CITIES, places, strict=True):
        cur, daily = place["current"], place["daily"]
        code = int(cur["weather_code"])
        rain = daily["precipitation_probability_max"][0] or 0
        card = Image.new("RGBA", (CARD_W - 96, card_h), (8, 24, 48, 118))
        mask = Image.new("L", card.size, 0)
        ImageDraw.Draw(mask).rounded_rectangle([0, 0, card.size[0], card.size[1]], 34, fill=255)
        layer = Image.new("RGBA", (CARD_W, CARD_H), (0, 0, 0, 0))
        layer.paste(card, (48, y), mask)
        img = Image.alpha_composite(img, layer)
        d = ImageDraw.Draw(img)
        d.rounded_rectangle([48, y, CARD_W - 48, y + card_h], 34,
                            outline=(255, 255, 255, 90), width=2)
        icon(168, y + 54, code, 0.84)
        rtl((CARD_W - 92, y + 20), name, font(44), (255, 255, 255))
        rtl((CARD_W - 92, y + 80),
            f"{WEATHER_CODES.get(code, '')} · العظمى {round(daily['temperature_2m_max'][0])}"
            f" · الصغرى {round(daily['temperature_2m_min'][0])}"
            f" · رياح {round(cur['wind_speed_10m'])} كم/س",
            font(28, 700), (220, 236, 250))
        d.text((322, y + 24), f"{round(cur['temperature_2m'])}°", font=font(68),
               fill=(255, 255, 255), anchor="ma")
        bx1, bx2, by = 92, CARD_W - 92, y + card_h - 32
        d.rounded_rectangle([bx1, by, bx2, by + 12], 6, fill=(255, 255, 255, 55))
        if rain > 0:
            fw = int((bx2 - bx1) * min(rain, 100) / 100)
            d.rounded_rectangle([bx1, by, bx1 + fw, by + 12], 6, fill=(96, 200, 255))
        d.text((92, by - 42), f"{round(rain)}%", font=font(28), fill=(150, 215, 255), anchor="la")
        rtl((CARD_W - 92, by - 42), "احتمال المطر", font(26, 700), (170, 220, 252))
        y += card_h + gap

    rtl((CARD_W - 64, y + 4), decision_line(places), font(32),
        (18, 42, 78) if mood in ("snow", "fog") else (255, 255, 255))
    alg = places[0]["daily"]
    rtl((CARD_W - 64, y + 54),
        f"الجزائر العاصمة: الشروق {alg['sunrise'][0][-5:]} · الغروب {alg['sunset'][0][-5:]}"
        " · المصدر: Open-Meteo",
        font(28, 700), (255, 238, 218))
    buffer = io.BytesIO()
    img.convert("RGB").save(buffer, "JPEG", quality=92)
    return buffer.getvalue()


def send_telegram_photo(section: str, channel: str, photo: bytes, caption: str) -> dict:
    token = os.environ.get(BOT_TOKEN_ENV[section], "").strip()
    if not token:
        raise RuntimeError(f"متغير البيئة {BOT_TOKEN_ENV[section]} غير موجود")
    if not channel.startswith("@"):
        raise RuntimeError("اسم القناة المؤكد يجب أن يبدأ بـ @")
    boundary = f"----RandomIdeas{uuid.uuid4().hex}"
    parts = []
    for field, value in (("chat_id", channel), ("caption", caption),
                         ("disable_notification", "true")):
        parts.append(
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"{field}\""
            f"\r\n\r\n{value}\r\n".encode("utf-8"))
    parts.append(
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"photo\"; "
        "filename=\"weather-card.jpg\"\r\nContent-Type: image/jpeg\r\n\r\n".encode("utf-8"))
    parts.append(photo)
    parts.append(f"\r\n--{boundary}--\r\n".encode("utf-8"))
    request = urllib.request.Request(
        f"https://api.telegram.org/bot{token}/sendPhoto",
        data=b"".join(parts),
        headers={"User-Agent": USER_AGENT,
                 "Content-Type": f"multipart/form-data; boundary={boundary}"},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=60) as response:
        result = json.loads(response.read().decode("utf-8"))
    if not result.get("ok"):
        raise RuntimeError(f"Telegram رفض نشر الصورة: {result}")
    return result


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

    if args.section == "weather":
        places = weather_data()
        caption = weather_caption(places)
        print(caption)
        try:
            photo = render_weather_card(places)
        except Exception as error:  # بطاقة اختيارية: النص بديل آمن
            print(f"تعذر رسم البطاقة ({error})، نعود للنص", file=sys.stderr)
            photo = None
        if photo and not args.send:
            Path("weather-card-preview.jpg").write_bytes(photo)
            print("حُفظت البطاقة في weather-card-preview.jpg", file=sys.stderr)
        if args.send:
            if not args.channel:
                raise SystemExit("النشر يحتاج --channel باسم القناة المؤكد")
            if photo:
                result = send_telegram_photo("weather", args.channel, photo, caption)
            else:
                result = send_telegram("weather", args.channel, weather_post(places))
            print(f"\nنُشر في {args.channel}، message_id={result['result']['message_id']}",
                  file=sys.stderr)
        return 0

    builders = {"tech": tech_candidates, "sports": sports_post}
    text = builders[args.section]()
    print(text)
    if args.send:
        if args.section == "tech":
            raise SystemExit("قسم التقنية مرشحون للمراجعة فقط، ولا يُنشر مباشرة")
        if not args.channel:
            raise SystemExit("النشر يحتاج --channel باسم القناة المؤكد")
        result = send_telegram(args.section, args.channel, text)
        print(f"\nنُشر في {args.channel}، message_id={result['result']['message_id']}",
              file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
