#!/usr/bin/env python3
"""بوتات قناة النشرة الذكية.

الافتراضي: جلب وتنسيق وطباعة ما سيُنشر، دون نشر.
النشر الآلي لا يحدث إلا بخيار --send مع توكن البوت في متغير بيئة
واسم قناة مؤكد صراحة في سطر الأوامر. ومضة والمدار ينشر كل منهما
منشورًا واحدًا كحد أقصى لكل تشغيل، من مصادر رسمية فقط وبحواجز أمان.
"""

from __future__ import annotations

import argparse
import gzip
import html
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
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
import xml.etree.ElementTree as ET
from pathlib import Path
from zoneinfo import ZoneInfo

import gatekeeper
import madar
import rasid
import wamda

TZ = ZoneInfo("Africa/Algiers")
STATE_PATH = Path(os.environ.get("BOTS_STATE_PATH") or Path(__file__).with_name("state.json"))
RSS_FEEDS_PATH = Path(__file__).with_name("rss_feeds.json")
USER_AGENT = "RandomIdeasSmartBulletin/0.1 (trial; contact via channel)"

CITIES = [(c.name, c.lat, c.lon) for c in rasid.CITIES]
WEATHER_CODES = rasid.WEATHER_CODES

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


# ---------- النشر المحروس: حراسة واحدة لكل الأقسام ----------
# سياق الخانة يمرره Cloudflare عبر workflow_dispatch؛ اليدوي بلا موعد
# يأخذ خانة manual لليوم فلا يتكرر، وforce يتجاوز القدم فقط.
GATE = {"scheduled_at": None, "slot_key": None, "force_run": False}


def publish(section: str, channel: str, photo: bytes | None,
            caption: str, text: str | None = None,
            card_texts: tuple[str, ...] = ()) -> dict:
    """نشر واحد محروس: فلتر نص، حجز خانة، إرسال، تأكيد أو تحرير."""
    gatekeeper.assert_clean_text(caption, text or "", *card_texts)
    if section in ("tech", "space") and card_texts:
        gatekeeper.assert_specific_title(card_texts[0])
    now = datetime.now(timezone.utc)
    scheduled_at = GATE["scheduled_at"]
    gatekeeper.check_stale(section, scheduled_at, now, GATE["force_run"])
    slot_key = GATE["slot_key"] or gatekeeper.default_slot_key(
        section, scheduled_at, now)
    store = gatekeeper.SlotStore(STATE_PATH)
    store.reserve(slot_key, now)
    try:
        if photo:
            result = send_telegram_photo(section, channel, photo, caption)
        else:
            result = send_telegram(section, channel, text or caption)
    except Exception:
        store.release(slot_key)  # فشل صريح: تحرير الحجز
        raise
    store.confirm(slot_key, result["result"]["message_id"])
    return result


# رفض منطقي يخص هذا المرشح وحده: يُتخطى ويُجرَّب التالي.
# أما القدم والخانة المكررة فيخصان الدورة كلها: صمت موثق فورًا.
CANDIDATE_GATE_REASONS = {"INTERNAL_TEXT", "GENERIC_TITLE"}


def try_publish(section: str, channel: str, photo: bytes | None,
                caption: str, text: str | None = None,
                card_texts: tuple[str, ...] = ()):
    """publish دون انهيار عند رفض الحراسة المنطقي.

    يرجع (النتيجة، None) عند النجاح أو (None، GateRejected) عند الرفض.
    العطل التقني الحقيقي (فشل إرسال تليغرام مثلًا) يبقى استثناءً ظاهرًا.
    ملاحظة الخانة: الفحوص المنطقية في publish قبل حجز pending أصلًا،
    فلا حجز يُحرَّر عندها؛ ورفض DUPLICATE_SLOT لا يحرر حجز غيرنا؛
    والحجز الذي أخذناه نحن يُحرَّر عند فشل الإرسال الصريح داخل publish.
    """
    try:
        return publish(section, channel, photo, caption, text=text,
                       card_texts=card_texts), None
    except gatekeeper.GateRejected as error:
        return None, error


def gate_silence(section: str) -> bool:
    """فحص قدم مبكر قبل أي جلب: True يعني تخطيًا صامتًا موثقًا."""
    try:
        gatekeeper.check_stale(section, GATE["scheduled_at"],
                               datetime.now(timezone.utc), GATE["force_run"])
        return False
    except gatekeeper.GateRejected as error:
        print(f"حراسة: {error.reason} {error.detail}، لا نشر هذه الدورة.")
        return True


def weather_data() -> list[dict]:
    return rasid.fetch_places()


def decision_line(places: list[dict], moment: datetime | None = None) -> str:
    report = rasid.analyze(places, moment=moment)
    return " ".join(report.decision)


def weather_caption(places: list[dict], moment: datetime | None = None) -> str:
    return rasid.build_caption(rasid.analyze(places, moment=moment))


def weather_post(places: list[dict] | None = None,
                 moment: datetime | None = None) -> str:
    places = places or weather_data()
    return rasid.build_caption(rasid.analyze(places, moment=moment), limit=4096)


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


TRACKING_PARAMS = {"fbclid", "gclid", "dclid", "msclkid", "ref", "ref_src",
                   "source", "campaign", "mc_cid", "mc_eid", "igshid"}


def _normalize_url(url: str) -> str:
    """توحيد الرابط لمنع التكرار: https وwww والجزء ومعاملات التتبع لا تصنع خبرًا جديدًا."""
    parts = urllib.parse.urlsplit((url or "").strip())
    host = (parts.hostname or "").casefold()
    if host.startswith("www."):
        host = host[4:]
    if parts.port and parts.port not in (80, 443):
        host = f"{host}:{parts.port}"
    path = re.sub(r"/{2,}", "/", parts.path or "/").rstrip("/") or "/"
    query = [(k, v) for k, v in urllib.parse.parse_qsl(parts.query)
             if not k.casefold().startswith("utm_")
             and k.casefold() not in TRACKING_PARAMS]
    query.sort()
    return urllib.parse.urlunsplit(
        ("https", host, path, urllib.parse.urlencode(query), ""))


def _clip_text(text: str, limit: int) -> str:
    """قص عند حد كلمة مع علامة حذف، لا قطع في وسط كلمة."""
    text = re.sub(r"\s+", " ", str(text)).strip()
    if len(text) <= limit:
        return text
    cut = text[:max(1, limit - 1)].rsplit(" ", 1)[0].rstrip(" ،؛:.-")
    return f"{cut or text[:limit - 1]}…"


KEYWORD_SCORES = {
    "launch": 3, "release": 3, "introducing": 3, "new model": 3,
    "free": 2, "open source": 2, "open-source": 2, "arabic": 3,
    "security": 2, "vulnerability": 3, "agent": 2, "gemini": 2,
    "gpt": 2, "claude": 2, "llama": 2, "smartphone": 1, "android": 1,
    "rumor": -3, "leak": -3, "reportedly": -2,
}
BADGE_HINTS = [
    ("أداة مجانية", ("free", "open source", "open-source")),
    ("إطلاق", ("launch", "release", "introducing", "announcing", "new model")),
    ("خبر", ()),
]


def _fetch_bytes(url: str) -> bytes:
    request = urllib.request.Request(
        url, headers={"User-Agent": USER_AGENT, "Accept-Encoding": "gzip"})
    with urllib.request.urlopen(request, timeout=30) as response:
        raw = response.read()
        if response.headers.get("Content-Encoding") == "gzip" or raw[:2] == b"\x1f\x8b":
            raw = gzip.decompress(raw)
        return raw


def _clean_html(text: str) -> str:
    text = html.unescape(re.sub(r"<[^>]+>", " ", text or ""))
    return re.sub(r"\s+", " ", text).strip()


def _parse_feed_date(text: str) -> datetime | None:
    text = (text or "").strip()
    if not text:
        return None
    try:
        moment = parsedate_to_datetime(text)
    except (TypeError, ValueError):
        try:
            moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(TZ)


def _feed_items(feed: dict) -> list[dict]:
    root = ET.fromstring(_fetch_bytes(feed["url"]))
    atom = "{http://www.w3.org/2005/Atom}"
    items = []
    for node in root.findall(".//item") + root.findall(f".//{atom}entry"):
        def text_of(*tags: str) -> str:
            for tag in tags:
                el = node.find(tag)
                if el is not None and el.text:
                    return el.text.strip()
            return ""
        link = text_of("link")
        if not link:
            link_el = node.find(f"{atom}link")
            link = link_el.get("href", "") if link_el is not None else ""
        title = _clean_html(text_of("title", f"{atom}title"))
        if not title or not link:
            continue
        moment = _parse_feed_date(text_of(
            "pubDate", f"{atom}published", f"{atom}updated"))
        summary = _clean_html(text_of("description", f"{atom}summary"))[:280]
        items.append({"title": title, "url": link, "source": feed["name"],
                      "base": int(feed.get("base_score", 2)),
                      "moment": moment, "summary": summary})
    return items


def _score_candidate(item: dict, now: datetime) -> int:
    haystack = f"{item['title']} {item.get('summary', '')}".casefold()
    score = item.get("base", 2)
    score += sum(points for word, points in KEYWORD_SCORES.items() if word in haystack)
    moment = item.get("moment")
    if moment is not None:
        age = now - moment
        if age <= timedelta(hours=24):
            score += 2
        elif age <= timedelta(hours=72):
            score += 1
        elif age > timedelta(days=7):
            score -= 4
    return score


def _badge_for(item: dict) -> str:
    haystack = item["title"].casefold()
    for badge, hints in BADGE_HINTS:
        if hints and any(hint in haystack for hint in hints):
            return badge
    return "خبر"


def _title_similar(a: str, b: str) -> bool:
    words_a = set(re.findall(r"\w+", a.casefold()))
    words_b = set(re.findall(r"\w+", b.casefold()))
    if not words_a or not words_b:
        return False
    return len(words_a & words_b) / len(words_a | words_b) > 0.75


def _gdelt_candidates() -> tuple[list[dict], str]:
    query = ('("artificial intelligence" OR "AI model" OR cybersecurity OR smartphone) '
             "sourcelang:english")
    params = urllib.parse.urlencode({"query": query, "mode": "artlist",
                                     "maxrecords": 30, "timespan": "1d",
                                     "sort": "datedesc", "format": "json"})
    try:
        data = fetch_json(f"https://api.gdeltproject.org/api/v2/doc/doc?{params}")
    except urllib.error.HTTPError as error:
        if error.code == 429:
            return [], "GDELT رد بـ429، لا إعادة فورية؛ نكتفي بـRSS هذه الدورة."
        return [], f"GDELT فشل ({error.code})، نكتفي بـRSS هذه الدورة."
    except Exception as error:
        return [], f"GDELT تعذر ({error})، نكتفي بـRSS هذه الدورة."
    items = []
    for article in (data.get("articles", []) if isinstance(data, dict) else []):
        title = (article.get("title") or "").strip()
        url = (article.get("url") or "").strip()
        if title and url:
            items.append({"title": title, "url": url,
                          "source": article.get("domain") or "GDELT",
                          "base": 1, "moment": None, "summary": ""})
    return items, ""


# ---------- النشر الآلي الآمن: ومضة والمدار ----------
# قرار Free في 20 ديسمبر 2026: البوتات تجلب وتنشر تلقائيًا حتى لا يزيد
# الضغط عليه وعلى welly. الحواجز: مصادر رسمية فقط، منشور واحد لكل تشغيل،
# نقاط دنيا وإلا لا نشر، منع تكرار، رفض مواضيع حساسة، وإشعار صامت.
MIN_AUTO_SCORE = {"tech": 8, "space": 8}
BLOCKED_PATTERNS = [
    r"\brumou?rs?\b", r"\bleaks?\b", r"\bleaked\b", r"\bscandal\b",
    r"\bwar\b", r"\bkill(s|ed|ing)?\b", r"\bmurder\b", r"\bsuicide\b",
    r"\bbetting\b", r"\bgambling\b", r"\bodds\b", r"\bcrypto\b",
    r"\bbitcoin\b", r"\bethereum\b", r"guaranteed profit",
    "إشاعة", "تسريب", "فضيحة", "حرب", "قتل", "انتحار", "مراهنة",
    "عملات واعدة", "ربح مضمون",
]


def _is_blocked(item: dict) -> bool:
    haystack = f"{item['title']} {item.get('summary', '')}".casefold()
    return any(re.search(pattern, haystack) for pattern in BLOCKED_PATTERNS)


def _tech_pool() -> tuple[list[dict], list[str]]:
    """مرشحو ومضة من RSS رسمي فقط، مرتبين بالنقاط، دون GDELT في النشر الآلي."""
    now = datetime.now(TZ)
    notes: list[str] = []
    pool: list[dict] = []
    try:
        feeds = json.loads(RSS_FEEDS_PATH.read_text(encoding="utf-8"))["feeds"]
    except Exception as error:
        feeds = []
        notes.append(f"تعذر قراءة rss_feeds.json ({error})")
    for feed in feeds:
        try:
            pool.extend(_feed_items(feed)[:15])
        except Exception as error:
            notes.append(f"خلاصة {feed.get('name', '?')} تعذرت: {error}")
    fresh = [item for item in pool
             if item["moment"] is not None
             and timedelta(days=-1) <= now - item["moment"] <= timedelta(days=7)]
    for item in fresh:
        item["score"] = _score_candidate(item, now)
        item["badge"] = _badge_for(item)
    fresh.sort(key=lambda item: item["score"], reverse=True)
    return fresh, notes


def _space_pool() -> tuple[list[dict], list[str]]:
    now = datetime.now(TZ)
    notes: list[str] = []
    pool: list[dict] = []
    for feed in SPACE_FEEDS:
        try:
            pool.extend(_feed_items(feed)[:20])
        except Exception as error:
            notes.append(f"خلاصة {feed['name']} تعذرت: {error}")
    fresh = [item for item in pool
             if item["moment"] is not None
             and timedelta(days=-1) <= now - item["moment"] <= timedelta(days=14)]
    for item in fresh:
        item["score"] = _space_score(item, now)
        item["badge"] = _space_badge(item)
    fresh.sort(key=lambda item: item["score"], reverse=True)
    return fresh, notes


def _pick_auto(section: str) -> tuple[dict | None, list[str]]:
    """أفضل مرشح واحد آمن وغير مكرر وفوق النقاط الدنيا، أو None بهدوء."""
    pool, notes = _tech_pool() if section == "tech" else _space_pool()
    state = load_state()
    seen_key = "seen" if section == "tech" else "seen_space"
    seen = set(state.get(seen_key, []))
    titles_key = "seen_titles" if section == "tech" else "seen_space_titles"
    published_titles = [str(t) for t in state.get(titles_key, [])][-100:]
    kept_titles: list[str] = []
    for item in pool:
        mark = fingerprint(_normalize_url(item["url"]))
        legacy_mark = fingerprint(item["url"].split("?")[0].rstrip("/"))
        if mark in seen or legacy_mark in seen or _is_blocked(item):
            continue
        if any(_title_similar(item["title"], kept)
               for kept in published_titles + kept_titles):
            continue
        kept_titles.append(item["title"])
        if item["score"] < MIN_AUTO_SCORE[section]:
            notes.append(
                f"أفضل مرشح آمن نقاطه {item['score']} دون الحد "
                f"{MIN_AUTO_SCORE[section]}، لا نشر هذه الدورة.")
            return None, notes
        item["mark"] = mark
        item["legacy_mark"] = legacy_mark
        return item, notes
    notes.append("لا مرشح جديد آمن بعد منع التكرار والحواجز، لا نشر هذه الدورة.")
    return None, notes


def _arabic_title(section: str, item: dict) -> str:
    """عنوان عربي قالبـي صادق لا يخترع حقائق؛ الأصلي يبقى في التعليق."""
    haystack = item["title"].casefold()
    source, badge = item["source"], item["badge"]
    if section == "tech":
        if "arabic" in haystack:
            return "دعم جديد للعربية في أدوات الذكاء الاصطناعي"
        if "vulnerability" in haystack or "security" in haystack:
            return "تنبيه أمني مهم من مصدر رسمي"
        if badge == "أداة مجانية":
            return f"أداة مجانية جديدة من {source} تستحق التجربة"
        if badge == "إطلاق":
            return f"إطلاق جديد من {source} في التقنية والذكاء الاصطناعي"
        return f"خبر تقني جديد من {source}"
    if "apod" in haystack or "picture of the day" in haystack:
        return "صورة اليوم من NASA: الكون في لقطة واحدة"
    if badge == "إطلاق":
        return "إطلاق فضائي جديد ترصده الوكالات الرسمية"
    if badge == "اكتشاف":
        return "اكتشاف جديد يوسع فهمنا للكون"
    if badge == "مهمة":
        return "مهمة فضائية جديدة من وكالة رسمية"
    if badge == "رصد":
        return "رصد جديد من تلسكوبات الفضاء"
    return f"خبر جديد من عالم العلوم والفضاء عبر {source}"


def _numbers_in(text: str) -> set[str]:
    digits = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")
    found = re.findall(r"\d+(?:[.,]\d+)?", str(text).translate(digits))
    return {value.replace(",", ".").rstrip(".") for value in found}


def _gemini_output_ok(title: str, lines: list[str], why: str, item: dict) -> bool:
    """رفض أي مخرج مشكوك فيه والرجوع للقالب: روابط، هاشتاغات، محظورات، أرقام مخترعة."""
    combined = " ".join([title, *lines, why])
    if re.search(r"https?://|www\.|#|@", combined, re.IGNORECASE):
        return False
    if any(re.search(pattern, combined.casefold()) for pattern in BLOCKED_PATTERNS):
        return False
    source_numbers = _numbers_in(f"{item['title']} {item.get('summary', '')}")
    return _numbers_in(combined) <= source_numbers


def _gemini_card_text(section: str, item: dict) -> tuple[str, list[str], str] | None:
    """تلخيص عربي صادق بـGemini من نص المصدر فقط؛ None عند أي فشل."""
    key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not key:
        return None
    prompt = (
        "أنت محرر نشرة عربية. من العنوان والوصف التاليين فقط، دون أي حقيقة "
        "أو رقم غير موجود فيهما، اكتب JSON فقط بالمفاتيح title وlines وwhy. "
        "title عنوان عربي قصير صادق لا يتجاوز 70 حرفًا. lines قائمة ثلاثة "
        "أسطر عربية قصيرة تلخص الخبر. why سطر واحد يشرح لماذا يهم القارئ "
        "في الجزائر دون مبالغة أو وعود. لا روابط ولا هاشتاغات.\n"
        f"المصدر: {item['source']}\nالعنوان: {item['title']}\n"
        f"الوصف: {item.get('summary', '')[:1200]}"
    )
    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"responseMimeType": "application/json",
                             "temperature": 0.2, "maxOutputTokens": 600},
    }
    request = urllib.request.Request(
        "https://generativelanguage.googleapis.com/v1beta/models/"
        "gemini-3.5-flash-lite:generateContent",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "x-goog-api-key": key},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            data = json.loads(response.read().decode("utf-8"))
        text = "".join(part.get("text", "") for part in
                       data["candidates"][0]["content"]["parts"])
        parsed = json.loads(text)
        title = _clip_text(parsed["title"], 90)
        lines = [_clip_text(line, 110) for line in parsed["lines"]][:3]
        why = _clip_text(parsed["why"], 180)
        if not title or len(lines) != 3 or not all(lines) or not why:
            return None
        if not _gemini_output_ok(title, lines, why, item):
            print("رُفض تلخيص Gemini عند فحص الأمان، نستعمل القالب",
                  file=sys.stderr)
            return None
        return title, lines, why
    except Exception as error:
        print(f"تعذر تلخيص Gemini ({type(error).__name__})، نستعمل القالب",
              file=sys.stderr)
        return None


def _auto_card_text(section: str, item: dict) -> tuple[str, list[str], str]:
    gemini = _gemini_card_text(section, item)
    if gemini:
        return gemini
    when = (item["moment"].strftime("%Y-%m-%d") if item.get("moment")
            else "تاريخ غير مذكور")
    if section == "tech":
        lines = [
            f"المصدر الرسمي: {item['source']} · {when}",
            "العنوان الأصلي والرابط الكامل في التعليق أسفل البطاقة",
            "التفاصيل الكاملة عند المصدر الرسمي في الرابط أسفل البطاقة",
        ]
        why = ("أدوات الذكاء الاصطناعي تتطور بسرعة، ومتابعة المصدر "
               "الرسمي تختصر عليك الضجيج والإشاعات.")
    else:
        lines = [
            f"المصدر الرسمي: {item['source']} · {when}",
            "العنوان الأصلي والرابط الكامل في التعليق أسفل البطاقة",
            "التفاصيل الكاملة عند المصدر الرسمي في الرابط أسفل البطاقة",
        ]
        why = ("كل رصد أو مهمة جديدة توسع فهمنا للكون والأرض، "
               "والمصدر الرسمي يضمن الدقة.")
    return _arabic_title(section, item), lines, why


def _auto_caption(section: str, item: dict, arabic_title: str) -> str:
    when = (item["moment"].strftime("%Y-%m-%d %H:%M") if item.get("moment")
            else "وقت غير مذكور")
    if section == "tech":
        head, tag = "⚡ ومضة | تقنية وذكاء اصطناعي", "#ومضة #تقنية"
    else:
        head, tag = "🛰️ المدار | علوم وفضاء", "#المدار #فضاء"
    return "\n".join([
        head,
        "",
        arabic_title,
        f"\u2066{item['title']}\u2069",
        "",
        f"المصدر: {item['source']} · {when} بتوقيت الجزائر",
        item["url"],
        tag,
    ])


def _mark_seen(section: str, item: dict) -> None:
    state = load_state()
    seen_key = "seen" if section == "tech" else "seen_space"
    seen = set(state.get(seen_key, []))
    seen.add(item["mark"])
    if item.get("legacy_mark"):
        seen.add(item["legacy_mark"])
    state[seen_key] = sorted(seen)[-500:]
    titles_key = "seen_titles" if section == "tech" else "seen_space_titles"
    titles = [str(t) for t in state.get(titles_key, [])]
    if item["title"] not in titles:
        titles.append(item["title"])
    state[titles_key] = titles[-100:]
    save_state(state)



# ---------- ومضة الجديدة: بوابة منفعة + محرك نقاط + صياغة موثقة ----------
# مرحلة أولى معتمدة 23 ديسمبر 2026: لا قالب عام أبدًا؛ مرشح تالٍ أو صمت.
_WAMDA_SOURCE_NAMES = {"Claude (Anthropic)": "Claude"}


def _wamda_llm(prompt: str) -> str:
    """غلاف Gemini بصيغة وحدة ومضة: prompt -> نص JSON. يرفع عند غياب المفتاح."""
    key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not key:
        raise RuntimeError("GEMINI_API_KEY غير موجود")
    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"responseMimeType": "application/json",
                             "temperature": 0.2, "maxOutputTokens": 1500},
    }
    request = urllib.request.Request(
        "https://generativelanguage.googleapis.com/v1beta/models/"
        "gemini-3.5-flash-lite:generateContent",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "x-goog-api-key": key},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=60) as response:
        data = json.loads(response.read().decode("utf-8"))
    return "".join(part.get("text", "") for part in
                   data["candidates"][0]["content"]["parts"])


def _wamda_candidates() -> tuple[list, dict, list[str]]:
    """مرشحو RSS الرسمي بعد منع التكرار والحواجز، بصيغة وحدة ومضة."""
    pool, notes = _tech_pool()
    state = load_state()
    seen = set(state.get("seen", []))
    published_titles = [str(t) for t in state.get("seen_titles", [])][-100:]
    cands, items_by_url, kept_titles = [], {}, []
    for item in pool:
        mark = fingerprint(_normalize_url(item["url"]))
        legacy_mark = fingerprint(item["url"].split("?")[0].rstrip("/"))
        if mark in seen or legacy_mark in seen or _is_blocked(item):
            continue
        if any(_title_similar(item["title"], kept)
               for kept in published_titles + kept_titles):
            continue
        kept_titles.append(item["title"])
        item["mark"], item["legacy_mark"] = mark, legacy_mark
        items_by_url[item["url"]] = item
        cands.append(wamda.Candidate(
            title=item["title"], link=item["url"],
            source=_WAMDA_SOURCE_NAMES.get(item["source"], item["source"]),
            published=item["moment"].isoformat() if item.get("moment") else "",
            rss_summary=item.get("summary", "")))
    return cands, items_by_url, notes


def run_wamda_section(send: bool, channel: str | None) -> int:
    """ومضة: قرار بوابة ونقاط، بطاقة هوية، نشر صامت عند --send فقط، أو صمت موثق.

    رفض الحراسة المنطقي لمرشح (نص داخلي في أي سطر بطاقة أو عنوان عام)
    يتخطاه إلى المرشح التالي، وإن رُفض الكل فصمت موثق ناجح لا انهيار.
    """
    cands, items_by_url, notes = _wamda_candidates()
    for note in notes:
        print(f"ملاحظة: {note}", file=sys.stderr)
    remaining = list(cands)
    while remaining:
        decision = wamda.decide(remaining, _wamda_llm, wamda.fetch_page_text)
        for entry in decision.log:
            print(f"ومضة: {entry}", file=sys.stderr)
        if decision.mode == wamda.MODE_SILENCE or decision.fields is None:
            print(f"ومضة: صمت تحريري ({decision.reason})، لا نشر هذه الدورة.")
            return 0
        caption = wamda.build_caption(decision.fields, decision.article)
        # فلتر النص الداخلي على كل نصوص البطاقة لا العنوان وحده، كالمدار.
        card_texts = tuple(str(decision.fields.get(key, ""))
                           for key in wamda.OUTPUT_FIELDS
                           if decision.fields.get(key))
        try:
            gatekeeper.assert_clean_text(caption, *card_texts)
            gatekeeper.assert_specific_title(card_texts[0])
        except gatekeeper.GateRejected as error:
            print(f"ومضة: مرشح مرفوض بالحراسة ({error.reason}: "
                  f"{error.detail})، نجرب التالي.", file=sys.stderr)
            remaining = [c for c in remaining
                         if c.link != decision.candidate.link]
            continue
        print(f"[{decision.mode}] نقاط {decision.score} — ما سيُنشر:")
        print(caption)
        bg = Path(__file__).with_name("assets") / "bg-wamda.jpg"
        wamda.BACKGROUND_PATH = str(bg) if bg.exists() else None
        try:
            _font_path()  # تجهيز Cairo المحلي لبطاقة ومضة
        except Exception:
            pass
        photo = None
        try:
            import tempfile
            with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tmp:
                card_path = tmp.name
            wamda.render_card(card_path, decision.fields, decision.article,
                              decision.mode, decision.score)
            photo = Path(card_path).read_bytes()
        except Exception as error:
            print(f"تعذر رسم بطاقة ومضة ({error})، ننشر نصًا مرتبًا بدل التعطل",
                  file=sys.stderr)
        if not send:
            if photo:
                Path("tech-auto-preview.png").write_bytes(photo)
                print("حُفظت معاينة البطاقة في tech-auto-preview.png (اختبار جاف، لا نشر)",
                      file=sys.stderr)
            return 0
        if not channel:
            raise SystemExit("النشر يحتاج --channel باسم القناة المؤكد")
        result, gate_error = try_publish("tech", channel, photo, caption,
                                         card_texts=card_texts)
        if gate_error is not None:
            if gate_error.reason in CANDIDATE_GATE_REASONS:
                print(f"ومضة: مرشح مرفوض بالحراسة ({gate_error.reason}: "
                      f"{gate_error.detail})، نجرب التالي.", file=sys.stderr)
                remaining = [c for c in remaining
                             if c.link != decision.candidate.link]
                continue
            print(f"ومضة: صمت حراسة ({gate_error.reason}: "
                  f"{gate_error.detail})، لا نشر هذه الدورة.")
            return 0
        _mark_seen("tech", items_by_url[decision.candidate.link])
        print(f"\nنُشر آليًا في {channel}، message_id={result['result']['message_id']}",
              file=sys.stderr)
        return 0
    print("ومضة: صمت حراسة (all_candidates_gate_rejected)، لا نشر هذه الدورة.")
    return 0


def run_madar_section(send: bool, channel: str | None) -> int:
    """المدار: بوابة أهمية وعنوان محدد باسم أو رقم، أو صمت موثق.

    رفض الحراسة المنطقي لمرشح يتخطاه إلى التالي، وإن رُفض الكل
    فصمت موثق ناجح لا انهيار أحمر.
    """
    pool, notes = _space_pool()
    for note in notes:
        print(f"ملاحظة: {note}", file=sys.stderr)
    state = load_state()
    seen = set(state.get("seen_space", []))
    published_titles = [str(t) for t in state.get("seen_space_titles", [])][-100:]
    cands, items_by_url, kept_titles = [], {}, []
    for item in pool:
        mark = fingerprint(_normalize_url(item["url"]))
        legacy_mark = fingerprint(item["url"].split("?")[0].rstrip("/"))
        if mark in seen or legacy_mark in seen or _is_blocked(item):
            continue
        if any(_title_similar(item["title"], kept)
               for kept in published_titles + kept_titles):
            continue
        kept_titles.append(item["title"])
        item["mark"], item["legacy_mark"] = mark, legacy_mark
        items_by_url[item["url"]] = item
        cands.append(madar.Candidate(
            title=item["title"], link=item["url"], source=item["source"],
            published=item["moment"].isoformat() if item.get("moment") else "",
            summary=item.get("summary", ""), score=item["score"],
            badge=item["badge"]))
    remaining = list(cands)
    while remaining:
        decision = madar.decide(remaining, _wamda_llm)
        for entry in decision.log:
            print(f"المدار: {entry}", file=sys.stderr)
        if decision.mode == "silence" or decision.fields is None:
            print(f"المدار: صمت تحريري ({decision.reason})، لا نشر هذه الدورة.")
            return 0
        item = items_by_url[decision.candidate.link]
        fields = decision.fields
        caption = madar.build_caption(fields, decision.candidate)
        card_texts = (fields["title"], *fields["lines"], fields["why"])
        try:
            gatekeeper.assert_clean_text(caption, *card_texts)
            gatekeeper.assert_specific_title(card_texts[0])
        except gatekeeper.GateRejected as error:
            print(f"المدار: مرشح مرفوض بالحراسة ({error.reason}: "
                  f"{error.detail})، نجرب التالي.", file=sys.stderr)
            remaining = [c for c in remaining
                         if c.link != decision.candidate.link]
            continue
        date_text = (item["moment"].strftime("%Y-%m-%d") if item.get("moment")
                     else "تاريخ غير مذكور")
        print(f"[{item['badge']}] نقاط {item['score']} — ما سيُنشر:")
        print(caption)
        try:
            photo = render_madar_card(fields["title"], item["badge"],
                                      fields["lines"], fields["why"],
                                      item["source"], date_text)
        except Exception as error:
            print(f"تعذر رسم بطاقة المدار ({error})، ننشر نصًا مرتبًا بدل التعطل",
                  file=sys.stderr)
            photo = None
        if not send:
            if photo:
                Path("space-auto-preview.jpg").write_bytes(photo)
                print("حُفظت معاينة البطاقة في space-auto-preview.jpg "
                      "(اختبار جاف، لا نشر)", file=sys.stderr)
            return 0
        if not channel:
            raise SystemExit("النشر يحتاج --channel باسم القناة المؤكد")
        result, gate_error = try_publish("space", channel, photo, caption,
                                         card_texts=card_texts)
        if gate_error is not None:
            if gate_error.reason in CANDIDATE_GATE_REASONS:
                print(f"المدار: مرشح مرفوض بالحراسة ({gate_error.reason}: "
                      f"{gate_error.detail})، نجرب التالي.", file=sys.stderr)
                remaining = [c for c in remaining
                             if c.link != decision.candidate.link]
                continue
            print(f"المدار: صمت حراسة ({gate_error.reason}: "
                  f"{gate_error.detail})، لا نشر هذه الدورة.")
            return 0
        _mark_seen("space", item)
        print(f"\nنُشر آليًا في {channel}، message_id={result['result']['message_id']}",
              file=sys.stderr)
        return 0
    print("المدار: صمت حراسة (all_candidates_gate_rejected)، لا نشر هذه الدورة.")
    return 0


def run_auto_section(section: str, send: bool, channel: str | None) -> int:
    """تشغيل آلي واحد: اختيار، بطاقة أو نص بديل، نشر صامت عند --send فقط."""
    if section == "tech":
        return run_wamda_section(send, channel)
    if section == "space":
        return run_madar_section(send, channel)
    item, notes = _pick_auto(section)
    for note in notes:
        print(f"ملاحظة: {note}", file=sys.stderr)
    if item is None:
        print("لا نشر هذه الدورة بهدوء.")
        return 0
    title, lines, why = _auto_card_text(section, item)
    caption = _auto_caption(section, item, title)
    date_text = (item["moment"].strftime("%Y-%m-%d") if item.get("moment")
                 else "تاريخ غير مذكور")
    print(f"[{item['badge']}] نقاط {item['score']} — ما سيُنشر:")
    print(caption)
    try:
        render = render_wamda_card if section == "tech" else render_madar_card
        photo = render(title, item["badge"], lines, why, item["source"], date_text)
    except Exception as error:
        print(f"تعذر رسم البطاقة ({error})، ننشر نصًا مرتبًا بدل التعطل",
              file=sys.stderr)
        photo = None
    if not send:
        if photo:
            preview = f"{section}-auto-preview.jpg"
            Path(preview).write_bytes(photo)
            print(f"حُفظت معاينة البطاقة في {preview} (اختبار جاف، لا نشر)",
                  file=sys.stderr)
        return 0
    if not channel:
        raise SystemExit("النشر يحتاج --channel باسم القناة المؤكد")
    if photo:
        result = send_telegram_photo(section, channel, photo, caption)
    else:
        result = send_telegram(section, channel, caption)
    _mark_seen(section, item)  # لا يُعلَّم مكررًا إلا بعد نجاح النشر فعلًا
    print(f"\nنُشر آليًا في {channel}، message_id={result['result']['message_id']}",
          file=sys.stderr)
    return 0


# ---------- بطاقة الطقس البصرية ----------
CARD_W, CARD_H = 1080, 1350
CAIRO_VAR_URL = "https://github.com/google/fonts/raw/main/ofl/cairo/Cairo%5Bslnt%2Cwght%5D.ttf"


def _font_path() -> str:
    cached = Path("/tmp/cairo-var.ttf")
    if not cached.exists():
        request = urllib.request.Request(CAIRO_VAR_URL, headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(request, timeout=30) as response:
            cached.write_bytes(response.read())
    return str(cached)


def render_weather_card(places: list[dict],
                        moment: datetime | None = None,
                        allow_download: bool = False) -> bytes:
    report = rasid.analyze(places, moment=moment)
    return rasid.render_card(report, allow_download=allow_download)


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


TEAM_AR = {
    "USM Alger": "اتحاد العاصمة", "MC Alger": "مولودية الجزائر",
    "CR Belouizdad": "شباب بلوزداد", "JS Kabylie": "شبيبة القبائل",
    "ES Setif": "وفاق سطيف", "CS Constantine": "شباب قسنطينة",
    "MC Oran": "مولودية وهران", "Paradou AC": "نادي بارادو",
    "Hussein Dey": "نصر حسين داي", "WA Mostaganem": "وداد مستغانم",
    "Al Ahly": "الأهلي", "Raja Casablanca": "الرجاء البيضاوي",
    "Wydad Casablanca": "الوداد البيضاوي", "CS Sfaxien": "النادي الصفاقسي",
    "Club Africain": "النادي الإفريقي", "Esperance Tunis": "الترجي التونسي",
    "Orlando Pirates": "أورلاندو بايرتس", "Mamelodi Sundowns": "ماميلودي صنداونز",
    "Arsenal": "أرسنال", "Chelsea": "تشيلسي", "Liverpool": "ليفربول",
    "Manchester City": "مانشستر سيتي", "Manchester United": "مانشستر يونايتد",
    "Tottenham": "توتنهام", "Newcastle": "نيوكاسل", "Real Madrid": "ريال مدريد",
    "Barcelona": "برشلونة", "Atletico Madrid": "أتلتيكو مدريد",
    "Bayern Munich": "بايرن ميونيخ", "Borussia Dortmund": "بوروسيا دورتموند",
    "Paris Saint Germain": "باريس سان جيرمان", "Inter": "إنتر",
    "AC Milan": "ميلان", "Juventus": "يوفنتوس", "Napoli": "نابولي",
    "Algeria": "الجزائر", "Morocco": "المغرب", "Tunisia": "تونس", "Egypt": "مصر",
    "Aston Villa": "أستون فيلا", "Real Betis": "ريال بيتيس",
    "Getafe": "خيتافي", "Osasuna": "أوساسونا", "Celta Vigo": "سلتا فيغو",
    "Mallorca": "مايوركا", "Girona": "جيرونا", "Bologna": "بولونيا",
    "Como": "كومو", "Torino": "تورينو", "Udinese": "أودينيزي",
    "Stuttgart": "شتوتغارت", "Wolfsburg": "فولفسبورغ",
    "Bournemouth": "بورنموث", "Crystal Palace": "كريستال بالاس",
    "Nottingham Forest": "نوتنغهام فورست", "Wolverhampton": "ولفرهامبتون", "Brighton": "برايتون", "West Ham": "وست هام",
    "Fulham": "فولهام", "Brentford": "برينتفورد", "Everton": "إيفرتون",
    "Leeds": "ليدز يونايتد", "Sevilla": "إشبيلية", "Valencia": "فالنسيا",
    "Athletic Club": "أتلتيك بلباو", "Real Sociedad": "ريال سوسيداد",
    "Villarreal": "فياريال", "Roma": "روما", "Atalanta": "أتالانتا",
    "Lazio": "لاتسيو", "Fiorentina": "فيورنتينا",
    "Bayer Leverkusen": "باير ليفركوزن", "RB Leipzig": "لايبزيغ",
    "Eintracht Frankfurt": "آينتراخت فرانكفورت", "Marseille": "مارسيليا",
    "Monaco": "موناكو", "Lille": "ليل", "Lyon": "ليون",
    "Al Hilal": "الهلال", "Al Nassr": "النصر", "Al Ittihad": "الاتحاد",
    "Zamalek": "الزمالك", "Pyramids": "بيراميدز", "AS FAR": "الجيش الملكي",
    "JS Saoura": "شبيبة الساورة", "ASO Chlef": "أولمبي الشلف",
    "US Biskra": "اتحاد بسكرة", "MC El Bayadh": "مولودية البيض",
    "Olympique Akbou": "أولمبي أقبو", "ES Mostaganem": "ترجي مستغانم",
    "France": "فرنسا", "Spain": "إسبانيا", "Argentina": "الأرجنتين",
    "Brazil": "البرازيل", "Senegal": "السنغال", "Nigeria": "نيجيريا",
    "Cameroon": "الكاميرون", "Ghana": "غانا", "Mali": "مالي",
    "Ivory Coast": "كوت ديفوار",
}
LEAGUE_AR = {
    "Ligue Professionnelle 1": "الدوري الجزائري", "Ligue 2": "القسم الثاني الجزائري",
    "Algeria Cup": "كأس الجزائر", "CAF Champions League": "دوري أبطال إفريقيا",
    "CAF Confederation Cup": "كأس الكونفدرالية الإفريقية",
    "Africa Cup of Nations": "كأس أمم إفريقيا", "World Cup": "كأس العالم",
    "UEFA Champions League": "دوري أبطال أوروبا", "UEFA Europa League": "الدوري الأوروبي",
    "Premier League": "الدوري الإنجليزي", "La Liga": "الدوري الإسباني",
    "Serie A": "الدوري الإيطالي", "Bundesliga": "الدوري الألماني",
    "Ligue 1": "الدوري الفرنسي", "FA Cup": "كأس الاتحاد الإنجليزي",
    "Copa del Rey": "كأس الملك", "UEFA Conference League": "دوري المؤتمر الأوروبي",
    "Saudi Pro League": "الدوري السعودي", "Pro League": "الدوري السعودي",
    "Coupe Nationale": "كأس الجزائر", "UEFA Europa Conference League": "دوري المؤتمر الأوروبي",
    "Botola Pro": "الدوري المغربي",
    "Egypt Premier League": "الدوري المصري",
}
ALGERIAN_CLUBS = {"USM Alger", "MC Alger", "CR Belouizdad", "JS Kabylie",
                  "ES Setif", "CS Constantine", "MC Oran", "Paradou AC"}


def team_ar(name: str) -> str:
    return TEAM_AR.get(name, name)


LEAGUE_AR_BY_COUNTRY = {
    ("Ligue 1", "Algeria"): "الدوري الجزائري",
    ("Premier League", "Egypt"): "الدوري المصري",
}


def league_ar(name: str, country: str = "") -> str:
    return LEAGUE_AR_BY_COUNTRY.get((name, country), LEAGUE_AR.get(name, name))


# ---------- الكابتن: محرك الاختيار (المرحلة الأولى، مواصفة 22 ديسمبر 2026) ----------
# قائمة بيضاء بمعرّفات API-Football أساسًا، مع مطابقة اسم+بلد احتياطًا
# للبطولات المعروفة حتى تُتحقق المعرّفات كلها من API قبل الدمج الإنتاجي.
# القيمة: نقاط أهمية البطولة من 30.
LEAGUE_WHITELIST_IDS = {
    1: 30,    # كأس العالم
    2: 30,    # دوري أبطال أوروبا
    3: 26,    # الدوري الأوروبي
    6: 29,    # كأس أمم إفريقيا
    12: 27,   # دوري أبطال إفريقيا
    20: 24,   # كأس الكونفدرالية الإفريقية
    39: 30,   # الدوري الإنجليزي
    45: 24,   # كأس الاتحاد الإنجليزي
    61: 28,   # الدوري الفرنسي
    78: 29,   # الدوري الألماني
    135: 29,  # الدوري الإيطالي
    140: 30,  # الدوري الإسباني
    143: 24,  # كأس الملك
    186: 26,  # الدوري الجزائري
    514: 24,  # كأس الجزائر (Coupe Nationale) — صُحح 22 ديسمبر 2026، 187 هو القسم الثاني
    200: 20,  # الدوري المغربي
    233: 20,  # الدوري المصري
    307: 21,  # الدوري السعودي
    848: 23,  # دوري المؤتمر الأوروبي
}
LEAGUE_WHITELIST_NAMES = {
    ("World Cup", "World"): 30,
    ("UEFA Champions League", "World"): 30,
    ("UEFA Europa League", "World"): 26,
    ("UEFA Conference League", "World"): 23,
    ("Africa Cup of Nations", "World"): 29,
    ("CAF Champions League", "World"): 27,
    ("CAF Confederation Cup", "World"): 24,
    ("Premier League", "England"): 30,
    ("FA Cup", "England"): 24,
    ("La Liga", "Spain"): 30,
    ("Copa del Rey", "Spain"): 24,
    ("Serie A", "Italy"): 29,
    ("Bundesliga", "Germany"): 29,
    ("Ligue 1", "France"): 28,
    ("Ligue Professionnelle 1", "Algeria"): 26,
    ("Algeria Cup", "Algeria"): 24,
    ("Botola Pro", "Morocco"): 20,
    ("Egypt Premier League", "Egypt"): 20,
    ("Saudi Pro League", "Saudi-Arabia"): 21,
    ("Pro League", "Saudi-Arabia"): 21,
    ("Ligue 1", "Algeria"): 26,
    ("Coupe Nationale", "Algeria"): 24,
    ("UEFA Europa Conference League", "World"): 23,
    ("Premier League", "Egypt"): 20,
}
ARAB_NATIONAL_TEAMS = {"Algeria", "Morocco", "Tunisia", "Egypt", "Saudi Arabia",
                       "Qatar", "Iraq", "Jordan", "Palestine", "Libya", "Sudan",
                       "Mauritania", "Comoros", "Syria", "Lebanon", "Oman",
                       "UAE", "Kuwait", "Bahrain", "Yemen", "Djibouti", "Somalia"}
ARAB_CLUBS = {"Al Ahly", "Zamalek", "Pyramids", "Raja Casablanca",
              "Wydad Casablanca", "AS FAR", "Esperance Tunis", "Club Africain",
              "CS Sfaxien", "Al Hilal", "Al Nassr", "Al Ittihad", "Al Ahli",
              "Al Sadd", "Al Duhail"}
BIG_CLUBS = {  # شهرة الفريق من 10
    "Real Madrid": 10, "Barcelona": 10, "Manchester City": 10, "Liverpool": 10,
    "Arsenal": 9, "Chelsea": 9, "Manchester United": 9, "Bayern Munich": 9,
    "Paris Saint Germain": 9, "Inter": 8, "AC Milan": 8, "Juventus": 8,
    "Atletico Madrid": 8, "Borussia Dortmund": 8, "Tottenham": 8,
    "Newcastle": 8, "Napoli": 8, "Al Ahly": 8, "Al Hilal": 8, "Al Nassr": 8,
    "MC Alger": 8, "USM Alger": 8, "CR Belouizdad": 8, "JS Kabylie": 8,
    "Raja Casablanca": 7, "Wydad Casablanca": 7, "Esperance Tunis": 7,
    "Aston Villa": 7, "Athletic Club": 7, "Real Betis": 7, "Roma": 7,
    "Sevilla": 7, "Valencia": 7, "Marseille": 7, "Lyon": 7, "Monaco": 7,
    "Bayer Leverkusen": 7, "RB Leipzig": 7, "ES Setif": 7, "CS Constantine": 7,
    "MC Oran": 7, "Zamalek": 7,
}
DERBIES = [
    {"Real Madrid", "Barcelona"}, {"Inter", "AC Milan"},
    {"Manchester United", "Manchester City"}, {"Arsenal", "Tottenham"},
    {"Liverpool", "Everton"}, {"MC Alger", "USM Alger"},
    {"Raja Casablanca", "Wydad Casablanca"}, {"Al Ahly", "Zamalek"},
    {"Athletic Club", "Real Sociedad"}, {"Lazio", "Roma"},
    {"Borussia Dortmund", "Bayern Munich"}, {"Al Hilal", "Al Nassr"},
]
_YOUTH_RE = re.compile(
    r"\bU\s?(?:17|19|20|21|23)\b|Primavera|Youth|Reserves?\b|\bII\b|B Team",
    re.IGNORECASE)
CAPTAIN_MAX_MATCHES = 6
CAPTAIN_SHOWCASE_MIN = 70
CAPTAIN_INCLUDE_MIN = 50
CAPTAIN_SECONDARY_MIN = 40


def _fixture_names(item: dict) -> tuple[str, str]:
    teams = item.get("teams", {})
    return (teams.get("home", {}).get("name", ""),
            teams.get("away", {}).get("name", ""))


def _is_algeria_nt(item: dict) -> bool:
    return "Algeria" in _fixture_names(item)


def _captain_excluded(item: dict) -> bool:
    """استبعاد صارم قبل النقاط: شباب/رديف دائمًا، ووديات وسيدات إلا استثناءً."""
    league = item.get("league", {})
    league_name = league.get("name", "")
    home, away = _fixture_names(item)
    haystack = f"{league_name} {home} {away}"
    if _YOUTH_RE.search(haystack):
        return True
    names = {home, away}
    arab_nt = bool(names & ARAB_NATIONAL_TEAMS)
    if "friendl" in league_name.casefold():
        return not _is_algeria_nt(item)
    if "women" in haystack.casefold():
        return not arab_nt
    return False


def _league_points(item: dict) -> int | None:
    league = item.get("league", {})
    points = LEAGUE_WHITELIST_IDS.get(league.get("id"))
    if points is not None:
        return points
    return LEAGUE_WHITELIST_NAMES.get(
        (league.get("name", ""), league.get("country", "")))


def captain_score(item: dict) -> int:
    """نقاط 100: بطولة 30، ارتباط جزائري/عربي 20، سياق 20، شهرة 20، حدث 10."""
    league_pts = _league_points(item)
    if league_pts is None:
        return 0
    home, away = _fixture_names(item)
    names = {home, away}
    league = item.get("league", {})

    if _is_algeria_nt(item):
        link = 20
    elif names & ALGERIAN_CLUBS:
        link = 18
    elif names & ARAB_NATIONAL_TEAMS:
        link = 14
    elif names & ARAB_CLUBS or league.get("country") in (
            "Morocco", "Egypt", "Saudi-Arabia", "Tunisia", "Qatar"):
        link = 10
    else:
        link = 0

    round_name = str(league.get("round", "")).casefold()
    if "final" in round_name and "semi" not in round_name and "quarter" not in round_name:
        context = 20
    elif "semi" in round_name:
        context = 16
    elif any(names == pair for pair in DERBIES):
        context = 16
    elif "quarter" in round_name or "round of" in round_name:
        context = 12
    else:
        context = 8

    fame = min(20, BIG_CLUBS.get(home, 5) + BIG_CLUBS.get(away, 5))
    if _is_algeria_nt(item):
        fame = max(fame, 14)

    goals = item.get("goals", {})
    event = 0
    if goals.get("home") is not None and goals.get("away") is not None:
        total = goals["home"] + goals["away"]
        diff = abs(goals["home"] - goals["away"])
        event = min(10, total + (3 if diff >= 3 else 0)
                    + (2 if _penalty_score(item) else 0))
    return league_pts + link + context + fame + event


def _captain_tier(item: dict) -> int:
    """طبقة الترتيب: جزائر، إفريقيا/عرب، أوروبا، بقية."""
    home, away = _fixture_names(item)
    names = {home, away}
    if _is_algeria_nt(item):
        return -1  # المنتخب أولًا دائمًا مهما علت نقاط ديربي محلي
    if names & ALGERIAN_CLUBS:
        return 0
    league = item.get("league", {})
    if (names & ARAB_NATIONAL_TEAMS or names & ARAB_CLUBS
            or league.get("country") in ("Morocco", "Egypt", "Saudi-Arabia",
                                         "Tunisia", "Qatar", "World")
            and league.get("name", "").startswith(("CAF", "Africa"))):
        return 1
    return 2


def select_captain(fixtures: list[dict]) -> list[dict]:
    """اختيار الكابتن: استبعاد صارم، قائمة بيضاء، نقاط، حد أعلى 6، صمت بلا مؤهلة.

    منتخب الجزائر يُدرج دائمًا. الثانوية 40-49 لا تدخل إلا إذا قلّت
    المؤهلات عن 3 وكانت جزائرية/عربية.
    """
    scored = []
    for item in fixtures:
        if _captain_excluded(item):
            continue
        if _league_points(item) is None and not _is_algeria_nt(item):
            continue
        scored.append((captain_score(item), item))
    qualified = [(s, i) for s, i in scored
                 if s >= CAPTAIN_INCLUDE_MIN or _is_algeria_nt(i)]
    if len(qualified) < 3:
        for score, item in scored:
            if (CAPTAIN_SECONDARY_MIN <= score < CAPTAIN_INCLUDE_MIN
                    and _captain_tier(item) <= 1
                    and item not in [q for _, q in qualified]):
                qualified.append((score, item))
    qualified.sort(key=lambda pair: (_captain_tier(pair[1]), -pair[0],
                                     pair[1].get("fixture", {}).get("date", "")))
    return [item for _, item in qualified[:CAPTAIN_MAX_MATCHES]]


def _today_fixtures() -> list[dict]:
    """طلب واحد فقط يجلب كل مباريات اليوم من API-Football."""
    key = os.environ.get("API_FOOTBALL_KEY", "").strip()
    if not key:
        raise RuntimeError("مفتاح API_FOOTBALL_KEY غير موجود في Secrets")
    today = datetime.now(TZ).date().isoformat()
    params = urllib.parse.urlencode({"date": today, "timezone": "Africa/Algiers"})
    data = fetch_json(
        f"https://v3.football.api-sports.io/fixtures?{params}",
        headers={"x-apisports-key": key},
    )
    if isinstance(data, dict) and data.get("errors"):
        raise RuntimeError(f"API-Football رد بأخطاء: {data['errors']}")
    return data.get("response", []) if isinstance(data, dict) else []


def upcoming_only(fixtures: list[dict],
                  now: datetime | None = None) -> list[dict]:
    """مواعيد الكابتن لمباريات تبدأ بعد الآن+15 دقيقة على الأقل."""
    moment = now or datetime.now(TZ)
    kept = []
    for item in fixtures:
        fixture = item.get("fixture", {})
        if fixture.get("status", {}).get("short") not in ("NS", "TBD"):
            continue
        try:
            kickoff = datetime.fromisoformat(
                str(fixture.get("date", "")).replace("Z", "+00:00"))
        except ValueError:
            continue
        if kickoff.tzinfo is None:
            kickoff = kickoff.replace(tzinfo=TZ)
        if kickoff > moment + timedelta(minutes=15):
            kept.append(item)
    return kept


def sports_data() -> list[dict]:
    """مواعيد اليوم: قادمة بعد الآن+15 فقط، مرتبة زمنيًا؛ فراغها صمت."""
    chosen = select_captain(upcoming_only(_today_fixtures()))
    return sorted(chosen, key=lambda i: i.get("fixture", {}).get("date", ""))


def sports_results_data() -> list[dict]:
    """حصيلة الليل: المنتهية فقط FT/AET/PEN بنتيجة مكتملة، بنفس المحرك."""
    finished = [
        item for item in _today_fixtures()
        if item.get("fixture", {}).get("status", {}).get("short") in ("FT", "AET", "PEN")
        and item.get("goals", {}).get("home") is not None
        and item.get("goals", {}).get("away") is not None
    ]
    return select_captain(finished)


def _penalty_score(item: dict) -> tuple[int, int] | None:
    if item.get("fixture", {}).get("status", {}).get("short") != "PEN":
        return None
    penalty = item.get("score", {}).get("penalty", {})
    if penalty.get("home") is None or penalty.get("away") is None:
        return None
    return int(penalty["home"]), int(penalty["away"])


def _score_text(item: dict) -> str:
    goals = item.get("goals", {})
    text = f"{goals['home']}-{goals['away']}"
    penalty = _penalty_score(item)
    return f"{text} ({penalty[0]}-{penalty[1]})" if penalty else text


def _show_team(name: str) -> str:
    text = team_ar(name)
    if any("\u0600" <= ch <= "\u06ff" for ch in text):
        return text
    return f"\u2066{text}\u2069"  # عزل لاتيني حتى لا ينكسر الترتيب


def _headline(item: dict) -> str:
    """عنوان حدثي بسيط من البيانات؛ مكتبة الصيغ الكاملة في المرحلة 3."""
    home, away = _fixture_names(item)
    home_ar, away_ar = team_ar(home), team_ar(away)
    goals = item.get("goals", {})
    penalty = _penalty_score(item)
    if penalty and penalty[0] != penalty[1]:
        winner = home_ar if penalty[0] > penalty[1] else away_ar
        return f"{winner} يحسمها بركلات الترجيح"
    if goals.get("home") == goals.get("away"):
        return f"تعادل {home_ar} و{away_ar} في أبرز مباريات السهرة"
    winner = home_ar if (goals.get("home") or 0) > (goals.get("away") or 0) else away_ar
    loser = away_ar if winner == home_ar else home_ar
    diff = abs((goals.get("home") or 0) - (goals.get("away") or 0))
    if diff >= 3:
        return f"{winner} يكتسح {loser} في سهرة الأهداف"
    return f"{winner} يُسقط {loser} في أبرز مباريات السهرة"


def results_caption(fixtures: list[dict],
                    moment: datetime | None = None) -> str:
    """تعليق حصيلة RTL سليم: عنوان، الأهم أولًا، دوري مستقل، نتيجة ملتصقة."""
    moment = moment or datetime.now(TZ)
    if not fixtures:
        return ""  # صمت صريح: لا مؤهلة، فلا منشور
    lines = [f"⚽ الكابتن | حصيلة السهرة — {arabic_date(moment)}",
             _headline(fixtures[0]), ""]
    current_league = None
    for item in fixtures[:CAPTAIN_MAX_MATCHES]:
        league_name = league_ar(item.get("league", {}).get("name", ""),
                           item.get("league", {}).get("country", ""))
        if league_name != current_league:
            lines.append(f"🏆 {league_name}")
            current_league = league_name
        home, away = _fixture_names(item)
        penalty = _penalty_score(item)
        suffix = f" (ركلات الترجيح {penalty[0]}-{penalty[1]})" if penalty else ""
        lines.append(f"{_show_team(home)} {_score_text(item).split(' (')[0]} "
                     f"{_show_team(away)}{suffix}")
    lines.extend(["", "المصدر: API-Football", "#الكابتن #رياضة"])
    return "\n".join(lines)[:1024]


def fixtures_caption(fixtures: list[dict],
                     moment: datetime | None = None) -> str:
    """تعليق «مواعيد اليوم» 09:57: مرتب زمنيًا بتوقيت الجزائر."""
    moment = moment or datetime.now(TZ)
    if not fixtures:
        return ""  # صمت صريح
    ordered = sorted(fixtures, key=lambda i: i.get("fixture", {}).get("date", ""))
    lines = [f"⚽ الكابتن - مواعيد اليوم — {arabic_date(moment)}",
             "أهم مباريات اليوم بتوقيت الجزائر، والحصيلة الليلة بعد صافرة النهاية.",
             ""]
    for item in ordered[:CAPTAIN_MAX_MATCHES]:
        kickoff = item.get("fixture", {}).get("date", "")[11:16]
        home, away = _fixture_names(item)
        league_name = league_ar(item.get("league", {}).get("name", ""),
                           item.get("league", {}).get("country", ""))
        lines.append(f"🕐 {kickoff} — {_show_team(home)} × {_show_team(away)}")
        lines.append(f"🏆 {league_name}")
    lines.extend(["", "المصدر: API-Football", "#الكابتن #مواعيد_اليوم"])
    return "\n".join(lines)[:1024]


def sports_caption(fixtures: list[dict]) -> str:
    return fixtures_caption(fixtures)


def sports_post(fixtures: list[dict] | None = None) -> str:
    return fixtures_caption(fixtures if fixtures is not None else sports_data())


def _download_image(url: str):
    from PIL import Image

    if not url:
        return None
    try:
        request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(request, timeout=20) as response:
            return Image.open(io.BytesIO(response.read())).convert("RGBA")
    except Exception:
        return None


def render_sports_card(fixtures: list[dict], title: str = "الكابتن | مباريات اليوم",
                       featured_label: str = "مباراة اليوم", sample: bool = False) -> bytes:
    from PIL import Image, ImageDraw, ImageFont

    def font(size: int, weight: int = 900):
        face = ImageFont.truetype(_font_path(), size)
        face.set_variation_by_axes([weight, 0])
        return face

    top, mid, bot = (6, 42, 30), (10, 92, 58), (16, 140, 84)
    img = Image.new("RGB", (CARD_W, CARD_H))
    px = img.load()
    for y in range(CARD_H):
        t = y / CARD_H
        if t < 0.7:
            s = t / 0.7
            color = tuple(int(top[i] + (mid[i] - top[i]) * s) for i in range(3))
        else:
            s = (t - 0.7) / 0.3
            color = tuple(int(mid[i] + (bot[i] - mid[i]) * s) for i in range(3))
        for x in range(0, CARD_W, 4):
            for dx in range(4):
                px[x + dx, y] = color
    img = img.convert("RGBA")
    overlay = Image.new("RGBA", (CARD_W, CARD_H), (0, 0, 0, 0))
    od = ImageDraw.Draw(overlay)
    # خطوط ملعب خفيفة
    od.ellipse([CARD_W // 2 - 260, CARD_H - 330, CARD_W // 2 + 260, CARD_H + 190],
               outline=(255, 255, 255, 46), width=5)
    od.line([0, CARD_H - 70, CARD_W, CARD_H - 70], fill=(255, 255, 255, 36), width=4)
    img = Image.alpha_composite(img, overlay)
    d = ImageDraw.Draw(img)

    def rtl(xy, text, fnt, fill, anchor="ra"):
        d.text(xy, text, font=fnt, fill=fill, anchor=anchor, direction="rtl", language="ar")

    def logo_circle(cx: int, cy: int, r: int, url: str, fallback: str) -> None:
        d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=(241, 245, 249, 255),
                  outline=(255, 255, 255, 160), width=3)
        logo = _download_image(url)
        if logo is None:
            d.text((cx, cy), fallback[:2].upper(), font=font(int(r * 0.72)),
                   fill=(10, 92, 58), anchor="mm")
            return
        box = int(r * 1.52)
        logo.thumbnail((box, box))
        img.paste(logo, (cx - logo.width // 2, cy - logo.height // 2), logo)

    now = datetime.now(TZ)
    rtl((CARD_W - 64, 50), title, font(46), (255, 255, 255))
    rtl((CARD_W - 64, 118), arabic_date(now), font(34, 700), (196, 240, 214))
    d.text((64, 56), "Random ideas", font=font(34), fill=(255, 214, 140), anchor="la")
    rtl((196, 108), "النشرة الذكية", font(30, 700), (196, 240, 214))

    if not fixtures:
        rtl((CARD_W - 64, 420), "لا مباريات كبرى أو جزائرية اليوم", font(44), (255, 255, 255))
        rtl((CARD_W - 64, 500), "نعود غدًا بمواعيد جديدة", font(34, 700), (196, 240, 214))
    else:
        featured = fixtures[0]
        f_fixture, f_league, f_teams = (featured.get("fixture", {}), featured.get("league", {}),
                                        featured.get("teams", {}))
        home, away = f_teams.get("home", {}), f_teams.get("away", {})
        goals = featured.get("goals", {})
        card = Image.new("RGBA", (CARD_W - 96, 400), (4, 30, 20, 132))
        venue_id = f_fixture.get("venue", {}).get("id")
        if venue_id:
            venue_img = _download_image(
                f"https://media.api-sports.io/football/venues/{venue_id}.png")
            if venue_img is not None:
                venue_img = venue_img.convert("RGB").resize(card.size)
                dark = Image.new("RGB", card.size, (4, 26, 18))
                venue_img = Image.blend(venue_img, dark, 0.58).convert("RGBA")
                venue_img.putalpha(235)
                card = venue_img
        mask = Image.new("L", card.size, 0)
        ImageDraw.Draw(mask).rounded_rectangle([0, 0, card.size[0], card.size[1]], 38, fill=255)
        layer = Image.new("RGBA", (CARD_W, CARD_H), (0, 0, 0, 0))
        layer.paste(card, (48, 196), mask)
        img = Image.alpha_composite(img, layer)
        d = ImageDraw.Draw(img)
        d.rounded_rectangle([48, 196, CARD_W - 48, 596], 38,
                            outline=(255, 255, 255, 100), width=2)
        rtl((CARD_W - 92, 222), f"{featured_label} · {league_ar(f_league.get('name', ''), f_league.get('country', ''))}",
            font(34), (255, 214, 140))
        logo_circle(250, 400, 104, home.get("logo", ""), home.get("name", "?"))
        logo_circle(CARD_W - 250, 400, 104, away.get("logo", ""), away.get("name", "?"))
        d = ImageDraw.Draw(img)
        if goals.get("home") is not None and goals.get("away") is not None:
            center = _score_text(featured)
        else:
            center = f_fixture.get("date", "")[11:16]
        d.text((CARD_W // 2, 372), center, font=font(72), fill=(255, 255, 255), anchor="ma")
        rtl((250, 522), _clip_text(team_ar(home.get("name", "?")), 24), font(32, 700),
               (255, 255, 255), anchor="ma")
        rtl((CARD_W - 250, 522), _clip_text(team_ar(away.get("name", "?")), 24), font(32, 700),
               (255, 255, 255), anchor="ma")

        y = 640
        for item in fixtures[1:7]:
            fixture, league, teams = item.get("fixture", {}), item.get("league", {}), item.get("teams", {})
            h, a = teams.get("home", {}), teams.get("away", {})
            g = item.get("goals", {})
            row = Image.new("RGBA", (CARD_W - 96, 88), (4, 30, 20, 104))
            rmask = Image.new("L", row.size, 0)
            ImageDraw.Draw(rmask).rounded_rectangle([0, 0, row.size[0], row.size[1]], 26, fill=255)
            layer = Image.new("RGBA", (CARD_W, CARD_H), (0, 0, 0, 0))
            layer.paste(row, (48, y), rmask)
            img = Image.alpha_composite(img, layer)
            d = ImageDraw.Draw(img)
            logo_circle(150, y + 44, 34, h.get("logo", ""), h.get("name", "?"))
            logo_circle(CARD_W - 150, y + 44, 34, a.get("logo", ""), a.get("name", "?"))
            d = ImageDraw.Draw(img)
            center = (_score_text(item)
                      if g.get("home") is not None and g.get("away") is not None
                      else fixture.get("date", "")[11:16])
            d.text((CARD_W // 2, y + 12), center, font=font(36), fill=(255, 214, 140), anchor="ma")
            rtl((300, y + 27), _clip_text(team_ar(h.get("name", "?")), 20), font(27, 700),
                   (255, 255, 255), anchor="ma")
            rtl((CARD_W - 300, y + 27), _clip_text(team_ar(a.get("name", "?")), 20), font(27, 700),
                   (255, 255, 255), anchor="ma")
            y += 100

    rtl((CARD_W - 64, CARD_H - 58), "المصدر: API-Football · @RandomIdeasLiveDz",
        font(28, 700), (220, 248, 232))
    if sample:
        d.rounded_rectangle([48, CARD_H - 126, 330, CARD_H - 64], 24, fill=(240, 170, 60))
        rtl((306, CARD_H - 118), "نموذج تجريبي", font(30), (40, 26, 4))
    buffer = io.BytesIO()
    img.convert("RGB").save(buffer, "JPEG", quality=92)
    return buffer.getvalue()



def render_wamda_card(title: str, badge: str, lines: list[str], why: str,
                      source: str, date_text: str, sample: bool = False) -> bytes:
    """بطاقة ومضة البنفسجية: شارة وعنوان عربي وثلاثة أسطر و«لماذا يهمك؟»."""
    from PIL import Image, ImageDraw, ImageFont

    def font(size: int, weight: int = 900):
        face = ImageFont.truetype(_font_path(), size)
        face.set_variation_by_axes([weight, 0])
        return face

    top, mid, bot = (15, 10, 30), (76, 29, 149), (124, 58, 237)
    img = Image.new("RGB", (CARD_W, CARD_H))
    px = img.load()
    for y in range(CARD_H):
        t = y / CARD_H
        if t < 0.65:
            k = t / 0.65
            color = tuple(int(top[i] + (mid[i] - top[i]) * k) for i in range(3))
        else:
            k = (t - 0.65) / 0.35
            color = tuple(int(mid[i] + (bot[i] - mid[i]) * k) for i in range(3))
        for x in range(0, CARD_W, 4):
            for dx in range(4):
                px[x + dx, y] = color
    img = img.convert("RGBA")
    overlay = Image.new("RGBA", (CARD_W, CARD_H), (0, 0, 0, 0))
    od = ImageDraw.Draw(overlay)
    rng = random.Random(11)
    for _ in range(110):  # نجوم/عقد شبكة عصبية خفيفة
        x, y = rng.randint(0, CARD_W), rng.randint(0, CARD_H)
        r = rng.choice((2, 3, 3, 5))
        od.ellipse([x, y, x + r, y + r], fill=(216, 180, 254, rng.randint(40, 130)))
    for _ in range(26):
        x1, y1 = rng.randint(0, CARD_W), rng.randint(0, 520)
        x2, y2 = x1 + rng.randint(-190, 190), y1 + rng.randint(-90, 150)
        od.line([x1, y1, x2, y2], fill=(196, 141, 253, 46), width=2)
    img = Image.alpha_composite(img, overlay)
    d = ImageDraw.Draw(img)

    def rtl(xy, text, fnt, fill, anchor="ra"):
        d.text(xy, text, font=fnt, fill=fill, anchor=anchor, direction="rtl", language="ar")

    def wrap(text: str, fnt, max_width: int, max_lines: int) -> list[str]:
        words, out, current = text.split(), [], ""
        for index, word in enumerate(words):
            trial = f"{current} {word}".strip()
            if d.textlength(trial, font=fnt, direction="rtl", language="ar") <= max_width:
                current = trial
            else:
                if current:
                    out.append(current)
                current = word
                if len(out) >= max_lines:
                    current = ""
                    if index < len(words):
                        out[-1] = out[-1].rstrip(" ،؛:.") + "…"
                    break
        if current and len(out) < max_lines:
            out.append(current)
        elif current and out:
            out[-1] = out[-1].rstrip(" ،؛:.") + "…"
        return out[:max_lines]

    rtl((CARD_W - 64, 50), "ومضة | تقنية وذكاء اصطناعي", font(42), (255, 255, 255))
    d.text((64, 56), "Random ideas", font=font(34), fill=(255, 214, 140), anchor="la")
    rtl((196, 108), "النشرة الذكية", font(30, 700), (233, 213, 255))

    # شارة التصنيف
    badge_w = int(d.textlength(badge, font=font(36), direction="rtl", language="ar")) + 64
    d.rounded_rectangle([CARD_W - 64 - badge_w, 176, CARD_W - 64, 244], 34,
                        fill=(255, 214, 140))
    rtl((CARD_W - 96, 188), badge, font(36), (59, 20, 110))

    y = 300
    for line in wrap(title, font(64), CARD_W - 128, 3):
        rtl((CARD_W - 64, y), line, font(64), (255, 255, 255))
        y += 92

    y += 26
    for entry in lines[:3]:
        d.ellipse([CARD_W - 96, y + 18, CARD_W - 72, y + 42], fill=(255, 214, 140))
        for line in wrap(entry, font(38, 700), CARD_W - 220, 2):
            rtl((CARD_W - 124, y), line, font(38, 700), (243, 232, 255))
            y += 56
        y += 22

    box_y = max(y + 18, 980)
    d.rounded_rectangle([48, box_y, CARD_W - 48, box_y + 196], 34,
                        fill=(38, 16, 84), outline=(255, 255, 255, 110), width=2)
    rtl((CARD_W - 92, box_y + 22), "لماذا يهمك؟", font(40), (255, 214, 140))
    wy = box_y + 86
    for line in wrap(why, font(36, 700), CARD_W - 184, 2):
        rtl((CARD_W - 92, wy), line, font(36, 700), (255, 255, 255))
        wy += 52

    rtl((CARD_W - 64, CARD_H - 58), f"المصدر: {source} · {date_text}",
        font(28, 700), (243, 232, 255))
    d.text((64, CARD_H - 58), "@RandomIdeasLiveDz", font=font(28, 700),
           fill=(255, 214, 140), anchor="la")
    if sample:
        d.rounded_rectangle([48, 176, 330, 238], 24, fill=(240, 170, 60))
        rtl((306, 184), "نموذج تجريبي", font(30), (40, 26, 4))
    buffer = io.BytesIO()
    img.convert("RGB").save(buffer, "JPEG", quality=92)
    return buffer.getvalue()


def render_results_card(fixtures: list[dict], sample: bool = False) -> bytes:
    return render_sports_card(fixtures, title="الكابتن | حصيلة السهرة",
                              featured_label="نتيجة السهرة", sample=sample)


def _arabic_font_path() -> str:
    for candidate in ("/usr/share/fonts/truetype/noto/NotoKufiArabic-Bold.ttf",
                      "/usr/share/fonts/truetype/noto/NotoNaskhArabic-Bold.ttf"):
        if Path(candidate).exists():
            return candidate
    return _font_path()


def render_fixtures_card(fixtures: list[dict],
                         moment: datetime | None = None) -> bytes:
    """بطاقة «مواعيد اليوم» بارتفاع متغير، المضيف يمينًا، عناصر منفصلة.

    الشعار من API إن توفر رابطه، وإلا درع أحرف. لا فراغ ثابت.
    """
    from PIL import Image, ImageDraw, ImageFont

    moment = moment or datetime.now(TZ)
    ordered = sorted(fixtures, key=lambda i: i.get("fixture", {}).get("date", ""))
    ordered = ordered[:CAPTAIN_MAX_MATCHES]
    width = 1080
    header_h, row_h, footer_h = 230, 175, 90
    height = header_h + row_h * max(1, len(ordered)) + footer_h
    img = Image.new("RGB", (width, height), (8, 58, 38))
    draw = ImageDraw.Draw(img)
    for y in range(height):  # تدرج أخضر ملعب
        shade = int(58 + 30 * y / max(1, height))
        draw.line([(0, y), (width, y)], fill=(8, shade, 38))

    def font(size: int):
        return ImageFont.truetype(_arabic_font_path(), size)

    def latin_font(size: int):
        for candidate in ("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",):
            if Path(candidate).exists():
                return ImageFont.truetype(candidate, size)
        return font(size)

    def text_right(x: int, y: int, value: str, size: int, fill) -> None:
        draw.text((x, y), value, font=font(size), fill=fill,
                  anchor="ra", direction="rtl", language="ar")

    def text_center(x: int, y: int, value: str, size: int, fill) -> None:
        draw.text((x, y), value, font=font(size), fill=fill,
                  anchor="ma", direction="rtl", language="ar")

    text_right(width - 60, 48, "الكابتن - مواعيد اليوم", 54, (255, 255, 255))
    text_right(width - 60, 122, arabic_date(moment), 34, (190, 230, 205))
    text_right(width - 60, 168, "ملعب اليوم في حصيلة واحدة", 30, (240, 200, 90))
    draw.line([(60, header_h - 18), (width - 60, header_h - 18)],
              fill=(240, 200, 90), width=3)

    def shield(cx: int, cy: int, team: dict) -> None:
        r = 52
        draw.ellipse([cx - r, cy - r, cx + r, cy + r],
                     fill=(255, 255, 255), outline=(240, 200, 90), width=3)
        logo = _download_image(team.get("logo", "")) if team.get("logo") else None
        if logo is not None:
            logo = logo.resize((84, 84))
            img.paste(logo, (cx - 42, cy - 42), logo)
        else:
            initials = "".join(w[0] for w in team.get("name", "?").split()[:2]).upper()
            draw.text((cx, cy), initials, font=latin_font(34), fill=(8, 58, 38),
                      anchor="mm")

    y = header_h
    for item in ordered:
        teams = item.get("teams", {})
        home, away = teams.get("home", {}), teams.get("away", {})
        kickoff = item.get("fixture", {}).get("date", "")[11:16]
        league_name = league_ar(item.get("league", {}).get("name", ""),
                           item.get("league", {}).get("country", ""))
        cy = y + 62
        shield(width - 130, cy, home)   # المضيف يمينًا
        shield(130, cy, away)           # الضيف يسارًا
        draw.text((width // 2, y + 18), kickoff, font=latin_font(44),
                  fill=(240, 200, 90), anchor="ma")
        text_center(width // 2, y + 78,
                    f"{team_ar(home.get('name', ''))} ضد {team_ar(away.get('name', ''))}",
                    34, (255, 255, 255))
        text_center(width // 2, y + 124, league_name, 26, (190, 230, 205))
        y += row_h
        if item is not ordered[-1]:
            draw.line([(90, y - 6), (width - 90, y - 6)],
                      fill=(255, 255, 255), width=1)

    text_right(width - 60, height - 68, "المصدر", 26, (190, 230, 205))
    draw.text((width - 150, height - 64), "API-Football", font=latin_font(24),
              fill=(190, 230, 205), anchor="ra")
    draw.text((60, height - 68), "@RandomIdeasLiveDz", font=latin_font(26),
              fill=(190, 230, 205), anchor="la")
    buffer = io.BytesIO()
    img.save(buffer, format="PNG")
    return buffer.getvalue()



# ---------- المدار | علوم وفضاء ----------
SPACE_FEEDS = [
    {"name": "NASA", "url": "https://www.nasa.gov/rss/dyn/breaking_news.rss",
     "base_score": 4},
    {"name": "ESA Space Science",
     "url": "https://www.esa.int/rssfeed/Our_Activities/Space_Science",
     "base_score": 4},
]
SPACE_KEYWORDS = {
    "launch": 3, "mission": 3, "telescope": 3, "discovery": 3,
    "discovers": 3, "mars": 2, "moon": 2, "planet": 2, "galaxy": 2,
    "black hole": 3, "asteroid": 2, "satellite": 2, "crew": 2,
    "artemis": 3, "eclipse": 3, "comet": 2, "exoplanet": 3,
}
SPACE_BADGES = [
    ("إطلاق", ("launch", "liftoff", "crew")),
    ("اكتشاف", ("discovery", "discovers", "found", "detected")),
    ("مهمة", ("mission", "artemis", "probe", "rover")),
    ("رصد", ("telescope", "eclipse", "comet", "asteroid")),
]


def _space_score(item: dict, now: datetime) -> int:
    haystack = f"{item['title']} {item.get('summary', '')}".casefold()
    score = item.get("base", 4)
    score += sum(points for word, points in SPACE_KEYWORDS.items()
                 if word in haystack)
    moment = item.get("moment")
    if moment is not None:
        age = now - moment
        if age <= timedelta(hours=24):
            score += 2
        elif age <= timedelta(hours=72):
            score += 1
        elif age > timedelta(days=14):
            score -= 4
    return score


def _space_badge(item: dict) -> str:
    haystack = item["title"].casefold()
    for badge, hints in SPACE_BADGES:
        if any(hint in haystack for hint in hints):
            return badge
    return "علوم"


def render_madar_card(title: str, badge: str, lines: list[str], why: str,
                      source: str, date_text: str, sample: bool = False) -> bytes:
    """بطاقة المدار الكحلية السماوية: شارة وعنوان وثلاثة أسطر و«لماذا يهمك؟»."""
    from PIL import Image, ImageDraw, ImageFont

    def font(size: int, weight: int = 900):
        face = ImageFont.truetype(_font_path(), size)
        face.set_variation_by_axes([weight, 0])
        return face

    top, mid, bot = (4, 12, 36), (8, 47, 92), (14, 116, 144)
    img = Image.new("RGB", (CARD_W, CARD_H))
    px = img.load()
    for y in range(CARD_H):
        t = y / CARD_H
        if t < 0.65:
            k = t / 0.65
            color = tuple(int(top[i] + (mid[i] - top[i]) * k) for i in range(3))
        else:
            k = (t - 0.65) / 0.35
            color = tuple(int(mid[i] + (bot[i] - mid[i]) * k) for i in range(3))
        for x in range(0, CARD_W, 4):
            for dx in range(4):
                px[x + dx, y] = color
    img = img.convert("RGBA")
    overlay = Image.new("RGBA", (CARD_W, CARD_H), (0, 0, 0, 0))
    od = ImageDraw.Draw(overlay)
    rng = random.Random(29)
    for _ in range(220):  # نجوم
        x, y = rng.randint(0, CARD_W), rng.randint(0, CARD_H)
        r = rng.choice((2, 2, 3, 3, 5))
        od.ellipse([x, y, x + r, y + r],
                   fill=(186, 230, 253, rng.randint(50, 170)))
    # كوكب وحلقة مدار في الزاوية السفلية اليسرى
    cx, cy, pr = 170, 1120, 120
    od.ellipse([cx - pr, cy - pr, cx + pr, cy + pr], fill=(14, 116, 144, 210),
               outline=(125, 211, 252, 220), width=4)
    od.ellipse([cx - 70, cy - 88, cx + 10, cy - 8], fill=(56, 189, 248, 150))
    for ring_w, alpha in ((330, 200), (400, 110)):
        od.arc([cx - ring_w // 2, cy - 62, cx + ring_w // 2, cy + 62],
               start=8, end=172, fill=(165, 243, 252, alpha), width=7)
        od.arc([cx - ring_w // 2, cy - 62, cx + ring_w // 2, cy + 62],
               start=188, end=352, fill=(165, 243, 252, alpha), width=7)
    od.ellipse([cx + 150, cy - 58, cx + 172, cy - 36], fill=(254, 240, 138, 255))
    img = Image.alpha_composite(img, overlay)
    d = ImageDraw.Draw(img)

    def rtl(xy, text, fnt, fill, anchor="ra"):
        d.text(xy, text, font=fnt, fill=fill, anchor=anchor, direction="rtl", language="ar")

    def wrap(text: str, fnt, max_width: int, max_lines: int) -> list[str]:
        words, out, current = text.split(), [], ""
        for index, word in enumerate(words):
            trial = f"{current} {word}".strip()
            if d.textlength(trial, font=fnt, direction="rtl", language="ar") <= max_width:
                current = trial
            else:
                if current:
                    out.append(current)
                current = word
                if len(out) >= max_lines:
                    current = ""
                    if index < len(words):
                        out[-1] = out[-1].rstrip(" ،؛:.") + "…"
                    break
        if current and len(out) < max_lines:
            out.append(current)
        elif current and out:
            out[-1] = out[-1].rstrip(" ،؛:.") + "…"
        return out[:max_lines]

    rtl((CARD_W - 64, 50), "المدار | علوم وفضاء", font(44), (255, 255, 255))
    d.text((64, 56), "Random ideas", font=font(34), fill=(254, 240, 138), anchor="la")
    rtl((196, 108), "النشرة الذكية", font(30, 700), (186, 230, 253))

    badge_w = int(d.textlength(badge, font=font(36), direction="rtl", language="ar")) + 64
    d.rounded_rectangle([CARD_W - 64 - badge_w, 176, CARD_W - 64, 244], 34,
                        fill=(125, 211, 252))
    rtl((CARD_W - 96, 188), badge, font(36), (8, 47, 73))

    y = 300
    for line in wrap(title, font(64), CARD_W - 128, 3):
        rtl((CARD_W - 64, y), line, font(64), (255, 255, 255))
        y += 92
    y += 26
    for entry in lines[:3]:
        d.ellipse([CARD_W - 96, y + 18, CARD_W - 72, y + 42], fill=(125, 211, 252))
        for line in wrap(entry, font(38, 700), CARD_W - 220, 2):
            rtl((CARD_W - 124, y), line, font(38, 700), (224, 242, 254))
            y += 56
        y += 22

    box_y = max(y + 18, 940)
    d.rounded_rectangle([48, box_y, CARD_W - 48, box_y + 196], 34,
                        fill=(4, 24, 54), outline=(125, 211, 252, 140), width=2)
    rtl((CARD_W - 92, box_y + 22), "لماذا يهمك؟", font(40), (254, 240, 138))
    wy = box_y + 86
    for line in wrap(why, font(36, 700), CARD_W - 184, 2):
        rtl((CARD_W - 92, wy), line, font(36, 700), (255, 255, 255))
        wy += 52

    rtl((CARD_W - 64, CARD_H - 58), f"المصدر: {source} · {date_text}",
        font(28, 700), (224, 242, 254))
    d.text((64, CARD_H - 58), "@RandomIdeasLiveDz", font=font(28, 700),
           fill=(254, 240, 138), anchor="la")
    if sample:
        d.rounded_rectangle([48, 176, 330, 238], 24, fill=(254, 240, 138))
        rtl((306, 184), "نموذج تجريبي", font(30), (66, 52, 4))
    buffer = io.BytesIO()
    img.convert("RGB").save(buffer, "JPEG", quality=92)
    return buffer.getvalue()


BOT_TOKEN_ENV = {
    "weather": "WEATHER_BOT_TOKEN",
    "tech": "WAMDATECHDZBOT",
    "sports": "SPORTS_BOT_TOKEN",
    "results": "SPORTS_BOT_TOKEN",
    "space": "MADARSPACEDZBOT",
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
    parser.add_argument("section", choices=["weather", "tech", "sports", "results", "space"])
    parser.add_argument("--send", action="store_true", help="انشر فعليًا بدل الطباعة")
    parser.add_argument("--channel", help="اسم القناة المؤكد، مثل @RandomIdeasLiveDz")
    parser.add_argument("--sample", help="ملف عينة JSON للتشغيل التجريبي للراصد دون شبكة")
    parser.add_argument("--out", default="weather-card-preview.jpg",
                        help="مسار حفظ معاينة بطاقة الطقس في الوضع الجاف")
    parser.add_argument("--scheduled-at",
                        help="موعد الإطلاق المجدول UTC من Cloudflare")
    parser.add_argument("--slot-key", help="مفتاح خانة منع التكرار")
    parser.add_argument("--force-run", action="store_true",
                        help="يدوي: تجاوز حارس القدم فقط")
    args = parser.parse_args()
    GATE["scheduled_at"] = gatekeeper.parse_scheduled_at(args.scheduled_at)
    GATE["slot_key"] = args.slot_key
    GATE["force_run"] = args.force_run
    if args.send and gate_silence(args.section):
        return 0

    if args.section == "weather":
        if args.sample:
            if args.send:
                raise SystemExit("لا يُسمح بـ --send مع --sample (تجربة معزولة)")
            places, moment = rasid.load_sample(args.sample)
            allow_download = False
        else:
            places, moment = weather_data(), None
            allow_download = True
        caption = weather_caption(places, moment=moment)
        print(caption)
        try:
            photo = render_weather_card(places, moment=moment, allow_download=allow_download)
        except Exception as error:  # بطاقة اختيارية: النص بديل آمن
            print(f"تعذر رسم البطاقة ({error})، نعود للنص", file=sys.stderr)
            photo = None
        if photo and not args.send:
            Path(args.out).write_bytes(photo)
            print(f"حُفظت البطاقة في {args.out}", file=sys.stderr)
        if args.send:
            if not args.channel:
                raise SystemExit("النشر يحتاج --channel باسم القناة المؤكد")
            result, gate_error = try_publish(
                "weather", args.channel, photo, caption,
                text=weather_post(places, moment=moment))
            if gate_error is not None:
                print(f"الراصد: صمت حراسة ({gate_error.reason}: "
                      f"{gate_error.detail})، لا نشر هذه الدورة.")
                return 0
            print(f"\nنُشر في {args.channel}، message_id={result['result']['message_id']}",
                  file=sys.stderr)
        return 0

    if args.section in ("sports", "results"):
        fixtures = sports_data() if args.section == "sports" else sports_results_data()
        if not fixtures:
            print("لا مباريات/نتائج ذات أولوية، لا نشر هذه الدورة بهدوء.")
            return 0
        caption = sports_caption(fixtures) if args.section == "sports" else results_caption(fixtures)
        print(caption)
        try:
            photo = (render_fixtures_card(fixtures) if args.section == "sports"
                     else render_results_card(fixtures))
        except Exception as error:
            print(f"تعذر رسم بطاقة الرياضة ({error})، نعود للنص", file=sys.stderr)
            photo = None
        if photo and not args.send:
            preview = ("sports-card-preview.png" if args.section == "sports"
                       else "results-card-preview.jpg")
            Path(preview).write_bytes(photo)
            print(f"حُفظت البطاقة في {preview}", file=sys.stderr)
        if args.send:
            if not args.channel:
                raise SystemExit("النشر يحتاج --channel باسم القناة المؤكد")
            result, gate_error = try_publish(args.section, args.channel,
                                             photo, caption)
            if gate_error is not None:
                print(f"الكابتن: صمت حراسة ({gate_error.reason}: "
                      f"{gate_error.detail})، لا نشر هذه الدورة.")
                return 0
            print(f"\nنُشر في {args.channel}، message_id={result['result']['message_id']}",
                  file=sys.stderr)
        return 0

    if args.section in ("tech", "space"):
        return run_auto_section(args.section, args.send, args.channel)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
