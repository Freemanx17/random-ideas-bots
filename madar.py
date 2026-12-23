#!/usr/bin/env python3
"""المدار وحدة مستقلة بمنهج ومضة: بوابة أهمية وعنوان محدد أو صمت موثق.

لا قالب عام أبدًا: العنوان العربي يجب أن يحمل اسمًا أو رقم مهمة من
المصدر حرفيًا (Artemis III، SpaceX، رقمًا)، وإلا انتقلنا للمرشح التالي
ثم الصمت. لا نص داخلي عن آلية الاختيار في البطاقة أو التعليق.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field

import gatekeeper

MIN_SCORE = 8  # بوابة الأهمية الحالية نفسها، فوقها عنوان محدد شرط إضافي

# أسماء لا تصنع عنوانًا محددًا وحدها.
_STOP_NAMES = {"NASA", "ESA", "The", "New", "Space", "Science", "Mission",
               "Agency", "European", "News", "Image", "Day"}


@dataclass
class Candidate:
    title: str
    link: str
    source: str
    published: str = ""
    summary: str = ""
    score: int = 0
    badge: str = "علوم"


@dataclass
class Decision:
    mode: str  # publish | silence
    reason: str = ""
    candidate: Candidate | None = None
    fields: dict | None = None
    log: list[str] = field(default_factory=list)


def specific_tokens(title: str, summary: str = "") -> set[str]:
    """أسماء وأرقام مهمة من المصدر: كلمات مبدوءة بكبير أو أرقام أو رموز مهمة."""
    text = f"{title} {summary}"
    tokens = set(re.findall(r"\b[A-Z][A-Za-z]+(?:\s+(?:[A-Z][A-Za-z]+|"
                            r"I{1,3}|IV|V|VI{1,3}|IX|X|\d+))*\b", title))
    tokens |= set(re.findall(r"\b[A-Z]{2,}\d*\b", text))
    tokens |= set(re.findall(r"\b\d+(?:[.,]\d+)?\b", title))
    return {t.strip() for t in tokens
            if t.strip() and t.strip() not in _STOP_NAMES
            and len(t.strip()) >= 2}


def _numbers(text: str) -> set[str]:
    digits = str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789")
    return {v.replace(",", ".").rstrip(".")
            for v in re.findall(r"\d+(?:[.,]\d+)?", text.translate(digits))}


def validate_fields(fields: dict, candidate: Candidate) -> str | None:
    """سبب الرفض أو None: عنوان محدد، أرقام من المصدر، لا نص داخلي."""
    title = str(fields.get("title", "")).strip()
    lines = [str(x).strip() for x in fields.get("lines", [])]
    why = str(fields.get("why", "")).strip()
    if not title or len(lines) != 3 or not all(lines) or not why:
        return "fields_incomplete"
    try:
        gatekeeper.assert_specific_title(title)
        gatekeeper.assert_clean_text(title, *lines, why)
    except gatekeeper.GateRejected as error:
        return error.reason.lower()
    if re.search(r"https?://|www\.|#|@", " ".join([title, *lines, why])):
        return "links_or_tags"
    tokens = specific_tokens(candidate.title, candidate.summary)
    if not tokens:
        return "no_specific_token_in_source"
    if not any(token.casefold() in title.casefold() for token in tokens):
        return "title_missing_specific_name"
    if not _numbers(" ".join([title, *lines, why])) <= _numbers(
            f"{candidate.title} {candidate.summary}"):
        return "invented_number"
    return None


def _prompt(candidate: Candidate) -> str:
    tokens = "، ".join(sorted(specific_tokens(candidate.title,
                                               candidate.summary))[:8])
    return (
        "أنت محرر قسم علوم وفضاء في نشرة عربية. من العنوان والوصف التاليين "
        "فقط، دون أي حقيقة أو رقم غير موجود فيهما، اكتب JSON فقط بالمفاتيح "
        "title وlines وwhy. title عنوان عربي قصير محدد يذكر حرفيًا واحدًا "
        f"من هذه الأسماء أو الأرقام من المصدر: {tokens}. ممنوع العنوان "
        "العام مثل مهمة فضائية جديدة أو اكتشاف جديد. lines ثلاثة أسطر "
        "عربية قصيرة تلخص الخبر المحدد. why سطر واحد لماذا يهم القارئ "
        "دون مبالغة. لا روابط ولا هاشتاغات ولا ذكر لآلية الاختيار.\n"
        f"المصدر: {candidate.source}\nالعنوان: {candidate.title}\n"
        f"الوصف: {candidate.summary[:1200]}"
    )


def decide(candidates: list[Candidate], llm) -> Decision:
    """أول مرشح يجتاز البوابة والعنوان المحدد، وإلا صمت موثق."""
    log: list[str] = []
    for candidate in candidates:
        if candidate.score < MIN_SCORE:
            log.append(f"rejected:{candidate.link}:below_importance_gate:"
                       f"{candidate.score}")
            continue
        if not specific_tokens(candidate.title, candidate.summary):
            log.append(f"rejected:{candidate.link}:no_specific_token")
            continue
        try:
            fields = json.loads(llm(_prompt(candidate)))
        except Exception as error:  # لا مفتاح أو رد تالف: صمت لا قالب
            log.append(f"rejected:{candidate.link}:llm_failed:"
                       f"{type(error).__name__}")
            continue
        reason = validate_fields(fields, candidate)
        if reason:
            log.append(f"rejected:{candidate.link}:{reason}")
            continue
        log.append(f"accepted:{candidate.link}:{candidate.score}:ok")
        return Decision("publish", "ok", candidate, fields, log)
    return Decision("silence", "no_qualified_candidate", None, None, log)


def build_caption(fields: dict, candidate: Candidate) -> str:
    when = candidate.published[:16].replace("T", " ") or "وقت غير مذكور"
    return "\n".join([
        "🛰️ المدار | علوم وفضاء",
        "",
        str(fields["title"]).strip(),
        f"⁦{candidate.title}⁩",
        "",
        f"المصدر: {candidate.source} · {when} بتوقيت الجزائر",
        candidate.link,
        "#المدار #فضاء",
    ])
