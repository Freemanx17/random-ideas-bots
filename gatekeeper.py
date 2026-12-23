#!/usr/bin/env python3
"""وحدة حراسة واحدة لكل أقسام النشرة الذكية — حل دائم لا ترقيع.

أربعة أقفال رفض مغلق (fail-closed)، تعمل مهما كان مصدر الإطلاق:
1. حارس قدم: لا نشر بعد حد القسم من موعده المجدول.
2. منع تكرار بخانة: حجز pending قبل الإرسال، تأكيد بعد نجاح Telegram،
   تحرير عند فشل صريح، وانتهاء 10 دقائق عند انقطاع غامض.
3. فلتر نص داخلي: لا معلومة عن آلية الاختيار ولا رموز مكسورة للمتابعين.
4. منع القالب العام: عنوان المدار وومضة محدد باسم أو رقم، وإلا صمت.

force_run اليدوي يتجاوز حارس القدم فقط، لا منع التكرار ولا فلتر النص.
لا أسرار هنا؛ حالة الخانات في ملف حالة GitHub Actions الحالي (state.json)
طبقة ثانية بعد ادعاء Durable Object الذري في Cloudflare.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

STALE_MINUTES = {
    "weather": 45,   # طقس
    "sports": 45,    # مواعيد الكابتن
    "tech": 90,      # ومضة
    "space": 90,     # المدار
    "results": 50,   # حصيلة الكابتن
}
PENDING_TTL = timedelta(minutes=10)

# نصوص داخلية عن آلية الاختيار: ممنوعة في أي بطاقة أو تعليق نهائيًا.
INTERNAL_PATTERNS = [
    r"مختار آليًا", r"نقاط أهمية", r"حواجز أمان", r"منع تكرار",
    r"بوابة منفعة", r"محرك نقاط", r"اخترنا لك", r"اخترناه",
    r"صمت موثق", r"لا نشر هذه الدورة", r"مرشح", r"gatekeeper",
    r"slot_key", r"STALE_RUN", r"DUPLICATE_SLOT",
]
# رموز مكسورة أو ترميز تالف.
BROKEN_PATTERNS = [r"�", r"Ã.", r"â€", r"\{\{", r"\}\}", r"\[object"]

# عناوين قالبية عامة ممنوعة في المدار وومضة مهما كان مصدرها.
GENERIC_TITLES = [
    "مهمة فضائية جديدة", "إطلاق فضائي جديد", "اكتشاف جديد يوسع",
    "رصد جديد من تلسكوبات", "خبر جديد من عالم", "خبر تقني جديد",
    "إطلاق جديد من", "تنبيه أمني مهم من مصدر رسمي",
    "دعم جديد للعربية في أدوات", "صورة اليوم من NASA: الكون في لقطة",
    "أداة مجانية جديدة من", "تحديث جديد", "خبر جديد",
    "آخر مستجدات", "مستجدات المهمة", "خطوة جديدة نحو",
    "خبر رسمي جديد", "جديد من وكالة", "في خبر جديد",
]


class GateRejected(Exception):
    """رفض حراسة موثق بسبب آلي واضح: STALE_RUN أو DUPLICATE_SLOT أو غيرهما."""

    def __init__(self, reason: str, detail: str = ""):
        self.reason = reason
        self.detail = detail
        super().__init__(f"{reason}: {detail}" if detail else reason)


def parse_scheduled_at(value: str | None) -> datetime | None:
    if not value:
        return None
    text = value.strip().replace("Z", "+00:00")
    moment = datetime.fromisoformat(text)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment


def default_slot_key(section: str, scheduled_at: datetime | None,
                     now: datetime) -> str:
    """مفتاح خانة تاريخ:قسم:خانة؛ مواعيد الكابتن وحصيلته قسمان منفصلان أصلًا."""
    base = scheduled_at or now
    slot = base.strftime("%H%M") if scheduled_at else "manual"
    return f"{base.date().isoformat()}:{section}:{slot}"


def check_stale(section: str, scheduled_at: datetime | None,
                now: datetime, force_run: bool = False) -> None:
    """حارس القدم: خارج نافذة القسم تخطٍّ صامت موثق، وforce يتجاوزه وحده."""
    if scheduled_at is None or force_run:
        return
    limit = STALE_MINUTES[section]
    late = now - scheduled_at
    if late > timedelta(minutes=limit):
        raise GateRejected(
            "STALE_RUN",
            f"{section} متأخر {int(late.total_seconds() // 60)} دقيقة "
            f"عن موعده، والحد {limit}")


def assert_clean_text(*texts: str) -> None:
    """فلتر النص الداخلي والرموز المكسورة على كل ما سيراه المتابع."""
    combined = "\n".join(t for t in texts if t)
    for pattern in INTERNAL_PATTERNS + BROKEN_PATTERNS:
        if re.search(pattern, combined, re.IGNORECASE):
            raise GateRejected("INTERNAL_TEXT", f"نص ممنوع يطابق {pattern!r}")


def assert_specific_title(title: str) -> None:
    """منع القالب العام في المدار وومضة: رفض مغلق لا عنوان بديل."""
    clean = (title or "").strip()
    if not clean:
        raise GateRejected("GENERIC_TITLE", "عنوان فارغ")
    for generic in GENERIC_TITLES:
        if generic in clean:
            raise GateRejected("GENERIC_TITLE", clean)


class SlotStore:
    """حجز خانات النشر في ملف حالة Actions الحالي، مع انتهاء pending."""

    def __init__(self, path: Path):
        self.path = Path(path)

    def _load(self) -> dict:
        if not self.path.exists():
            return {}
        try:
            return json.loads(self.path.read_text(encoding="utf-8"))
        except (ValueError, OSError):
            return {}

    def _save(self, state: dict) -> None:
        self.path.write_text(
            json.dumps(state, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8")

    def reserve(self, key: str, now: datetime) -> None:
        """حجز pending قبل الإرسال؛ منشورة أو محجوزة حديثًا = تكرار مرفوض."""
        state = self._load()
        slots = state.setdefault("slots", {})
        existing = slots.get(key)
        if existing:
            if existing.get("status") == "published":
                raise GateRejected("DUPLICATE_SLOT", key)
            if existing.get("status") == "pending":
                reserved_at = parse_scheduled_at(existing.get("reserved_at"))
                if reserved_at and now - reserved_at < PENDING_TTL:
                    raise GateRejected("DUPLICATE_SLOT", f"{key} محجوزة")
                # انقطاع غامض انتهى حجزه: قد يكون المنشور وصل فعلًا،
                # فيُوثَّق التحذير قبل السماح بإعادة المحاولة.
                print(f"تحذير حراسة: حجز {key} انتهى بعد انقطاع غامض؛ "
                      "تحقق من القناة قبل أي إعادة يدوية.")
        slots[key] = {"status": "pending", "reserved_at": now.isoformat()}
        # تنظيف الخانات القديمة حتى لا تنمو الحالة بلا حد.
        cutoff = (now - timedelta(days=14)).date().isoformat()
        state["slots"] = {k: v for k, v in slots.items()
                          if k[:10] >= cutoff or k == key}
        self._save(state)

    def confirm(self, key: str, message_id) -> None:
        state = self._load()
        state.setdefault("slots", {})[key] = {
            "status": "published", "message_id": message_id,
            "confirmed_at": datetime.now(timezone.utc).isoformat(),
        }
        self._save(state)

    def release(self, key: str) -> None:
        """تحرير الحجز عند فشل Telegram الصريح فقط."""
        state = self._load()
        slots = state.setdefault("slots", {})
        if slots.get(key, {}).get("status") == "pending":
            del slots[key]
            self._save(state)
