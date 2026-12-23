"""ومضة — المرحلة الأولى: وحدة مستقلة (بوابة القارئ + محرك المنفعة + صياغة موثقة + بطاقة).

لا تنشر ولا ترسل لأي قناة ولا تقرأ أسرارًا. كل الاعتماديات الخارجية تُحقن:
  llm(prompt: str) -> str   (يُتوقع JSON؛ في الإنتاج غلاف Gemini)
  fetch_page(url: str) -> str  (نص الصفحة الرسمية؛ في الإنتاج fetch_page_text)
"""
from __future__ import annotations

import html
import json
import re
import urllib.request
from dataclasses import dataclass, field
from typing import Callable, Optional

OFFICIAL_SOURCES = ("OpenAI", "Claude", "Google DeepMind", "Google AI", "Meta Engineering", "Hugging Face")
GATE_TOP_N = 5
MIN_QUOTE_CHARS = 20
CAPTION_LIMIT = 1024
GATE_CRITERIA = {"a": "أداة/ميزة لشخص عادي (خاصة الهاتف)", "b": "تغيير في العربية أو الخطة المجانية لمنتج معروف",
                 "c": "تنبيه أمني يطلب فعلًا", "d": "نموذج رئيسي جديد من شركة كبرى"}
EXCLUDED_CATEGORIES = {"research", "infrastructure", "partnership_funding", "enterprise", "event"}
AXES = {"direct_benefit": 30, "change_size": 25, "usability": 20, "tech_importance": 15, "arabic_fit": 10}
BIG_THRESHOLD, TODAY_THRESHOLD = 85, 65
MODE_BIG, MODE_TODAY, MODE_SILENCE = "big_flash", "flash_today", "silence"
AVAILABILITY = ("announced", "available_all", "available_some", "experimental")
OUTPUT_FIELDS = ("arabic_title", "what_happened", "what_is_new", "availability_note",
                 "why_it_matters", "practical_tip", "caption_extra")
REQUIRED_FIELDS = ("arabic_title", "what_happened", "what_is_new", "why_it_matters")
FORBIDDEN_WORDS = ("البوت", "بوت", "اخترنا", "اخترناه", "اخترت", "نختار", "ترشيحنا")
GENERIC_TITLE_RE = re.compile(r"^(خبر|جديد|تحديث|إعلان)\s*(جديد|تقني|اليوم)?(\s+من\s+\S+)?$|خبر تقني جديد|جديد من")


# ---------------------------------------------------------------- نماذج بيانات
@dataclass
class Candidate:
    title: str
    link: str
    source: str
    published: str = ""
    rss_summary: str = ""
    body: str = ""            # نص الصفحة الرسمية (إن نجحت القراءة)
    body_from_page: bool = False

    @property
    def source_text(self) -> str:
        return "\n".join(x for x in (self.title, self.body or self.rss_summary) if x)


@dataclass
class Decision:
    mode: str
    reason: str
    candidate: Optional[Candidate] = None
    score: Optional[int] = None
    article: Optional[dict] = None
    fields: Optional[dict] = None
    log: list = field(default_factory=list)


class SummaryRejected(Exception):
    pass


# ---------------------------------------------------------------- أدوات نص
def _norm(s: str) -> str:
    s = html.unescape(s or "")
    s = s.replace("\u2019", "'").replace("\u2018", "'").replace("\u201c", '"').replace("\u201d", '"')
    s = s.replace("\u2013", "-").replace("\u2014", "-").replace("\u00a0", " ")
    return re.sub(r"\s+", " ", s).strip().lower()


def quote_in_source(quote: str, source_text: str, min_chars: int = MIN_QUOTE_CHARS) -> bool:
    """الجملة الحرفية يجب أن تكون موجودة فعلًا في نص المصدر (بعد توحيد المسافات/علامات الاقتباس)."""
    q = _norm(quote).strip(" .…\"'")
    return len(q) >= min_chars and q in _norm(source_text)


def parse_json(raw: str):
    raw = (raw or "").strip()
    raw = re.sub(r"^```(?:json)?|```$", "", raw, flags=re.M).strip()
    try:
        return json.loads(raw)
    except Exception:
        m = re.search(r"[\[{].*[\]}]", raw, re.S)
        if not m:
            raise ValueError("no JSON in model output")
        return json.loads(m.group(0))


def html_to_text(raw: str) -> str:
    raw = re.sub(r"(?is)<(script|style|noscript|nav|footer|header)\b.*?</\1>", " ", raw)
    raw = re.sub(r"(?s)<[^>]+>", " ", raw)
    return re.sub(r"\s+", " ", html.unescape(raw)).strip()


def fetch_page_text(url: str, timeout: int = 15) -> str:
    """قراءة صفحة الخبر الرسمية (للاستعمال الحي لاحقًا؛ الاختبارات تحقن بديلًا)."""
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (Wamda-reader)"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return html_to_text(r.read(2_000_000).decode("utf-8", "replace"))


def enrich_with_page(c: Candidate, fetch_page: Callable[[str], str], log: list) -> Candidate:
    try:
        text = fetch_page(c.link)
        if text and len(text) > max(200, len(c.rss_summary)):
            c.body, c.body_from_page = text[:12000], True
            return c
        log.append(f"page_too_short:{c.link}")
    except Exception as e:  # noqa: BLE001
        log.append(f"page_fetch_failed:{c.link}:{type(e).__name__}")
    c.body = c.rss_summary
    return c


# ---------------------------------------------------------------- 1) البوابة
def preselect(cands: list, n: int = GATE_TOP_N) -> list:
    """اختيار أفضل n للتقييم بالبوابة: مصدر رسمي + الأحدث. بلا كلمات «مجاني» إطلاقًا."""
    official = [c for c in cands if c.source in OFFICIAL_SOURCES]
    return sorted(official, key=lambda c: c.published, reverse=True)[:n]


def gate_prompt(cands: list) -> str:
    items = [{"id": i, "source": c.source, "title": c.title, "text": c.source_text[:3000]} for i, c in enumerate(cands)]
    return ("TASK:gate\nقيّم كل مرشح: هل يمس القارئ العادي؟ المعايير: a أداة/ميزة لشخص عادي خاصة الهاتف؛ "
            "b تغيير في العربية أو الخطة المجانية لمنتج معروف؛ c تنبيه أمني يطلب فعلًا؛ d نموذج رئيسي جديد من شركة كبرى. "
            "استبعد: research, infrastructure, partnership_funding, enterprise, event. "
            'أعد JSON فقط: [{"id":0,"passes":true|false,"criterion":"a|b|c|d|none","category":"...",'
            '"quote":"جملة حرفية من النص تثبت النعم"}]\n' + json.dumps(items, ensure_ascii=False))


@dataclass
class GateResult:
    passed: bool
    criterion: str = "none"
    quote: str = ""
    reason: str = ""


def evaluate_gate(cands: list, llm: Callable[[str], str]) -> dict:
    """يعيد {index: GateResult}. «نعم» بلا جملة موجودة فعلًا تُرفض."""
    results = {i: GateResult(False, reason="no_model_verdict") for i in range(len(cands))}
    try:
        data = parse_json(llm(gate_prompt(cands)))
    except Exception as e:  # noqa: BLE001
        return {i: GateResult(False, reason=f"gate_model_error:{type(e).__name__}") for i in results}
    for row in data if isinstance(data, list) else []:
        try:
            i = int(row.get("id"))
        except Exception:  # noqa: BLE001
            continue
        if i not in results:
            continue
        crit, cat = str(row.get("criterion", "none")).lower(), str(row.get("category", "")).lower()
        if not row.get("passes"):
            results[i] = GateResult(False, reason=f"gate_no:{cat or 'none'}")
        elif cat in EXCLUDED_CATEGORIES:
            results[i] = GateResult(False, reason=f"excluded_category:{cat}")
        elif crit not in GATE_CRITERIA:
            results[i] = GateResult(False, reason="gate_yes_without_valid_criterion")
        elif not quote_in_source(str(row.get("quote", "")), cands[i].source_text):
            results[i] = GateResult(False, reason="gate_yes_quote_not_in_source")
        else:
            results[i] = GateResult(True, crit, str(row["quote"]).strip())
    return results


# ---------------------------------------------------------------- 2) محرك المنفعة
FREE_RE = re.compile(r"\bfree\b|free tier|free plan|مجاني", re.I)
ARABIC_RE = re.compile(r"\barabic\b|العربي", re.I)
MOBILE_RE = re.compile(r"\b(android|ios|iphone|mobile|app store|google play)\b|الهاتف", re.I)
ALGERIA_RE = re.compile(r"\balgeria\b|الجزائر", re.I)


def utility_prompt(c: Candidate, gate: GateResult) -> str:
    return ("TASK:utility\nقيّم معنى الخبر لا كلماته. محاور (حد أقصى): direct_benefit 30, change_size 25, usability 20, "
            "tech_importance 15, arabic_fit 10. أعد JSON فقط: "
            '{"axes":{...},"specific_change_quote":"جملة حرفية تثبت تطورًا محددًا","what_changed_for_user":"..."}\n'
            f"gate_criterion={gate.criterion}\n" + json.dumps({"title": c.title, "text": c.source_text[:6000]}, ensure_ascii=False))


def deterministic_arab_factor(c: Candidate, gate: GateResult) -> int:
    """عامل الجزائر/العربية/الهاتف (ضمن سقف المحور 10). «مجاني» لا يُحتسب إلا بعد اجتياز البوابة."""
    if not gate.passed:
        return 0
    t, pts = c.source_text, 0
    pts += 4 if ARABIC_RE.search(t) else 0
    pts += 2 if MOBILE_RE.search(t) else 0
    pts += 2 if ALGERIA_RE.search(t) else 0
    pts += 2 if FREE_RE.search(t) and gate.criterion in ("a", "b") else 0
    return pts


def score_candidate(c: Candidate, gate: GateResult, llm: Callable[[str], str]) -> tuple:
    """يعيد (النقاط, تفاصيل). الشرطان: تطور محدد مثبت من المصدر + جواب «ما الذي تغير للمستخدم؟»؛ عند الإخفاق السقف 64."""
    if not gate.passed:
        return 0, {"reason": "gate_not_passed"}
    try:
        d = parse_json(llm(utility_prompt(c, gate)))
        axes = {k: max(0, min(int(float(d["axes"].get(k, 0))), cap)) for k, cap in AXES.items()}
    except Exception as e:  # noqa: BLE001
        return 0, {"reason": f"utility_model_error:{type(e).__name__}"}
    axes["arabic_fit"] = min(AXES["arabic_fit"], max(axes["arabic_fit"], deterministic_arab_factor(c, gate)))
    total = sum(axes.values())
    cond_change = quote_in_source(str(d.get("specific_change_quote", "")), c.source_text)
    cond_answer = len(str(d.get("what_changed_for_user", "")).strip()) >= 10
    capped = False
    if not (cond_change and cond_answer):
        total, capped = min(total, TODAY_THRESHOLD - 1), True
    return total, {"axes": axes, "capped": capped, "specific_change_proven": cond_change,
                   "answers_what_changed": cond_answer, "what_changed_for_user": d.get("what_changed_for_user", "")}


def mode_for(score: int) -> str:
    return MODE_BIG if score >= BIG_THRESHOLD else MODE_TODAY if score >= TODAY_THRESHOLD else MODE_SILENCE


# ---------------------------------------------------------------- 4) الصياغة الموثقة
def build_article(c: Candidate, gate: GateResult, facts: dict) -> dict:
    """بنية الحقائق الموثقة فقط؛ الحقل الفارغ يعني أن المصدر لم يذكره."""
    return {"company": facts.get("company", "") or c.source, "product": facts.get("product", ""),
            "action": facts.get("action", ""), "audience": facts.get("audience", ""),
            "availability_status": facts.get("availability_status", ""),
            "restriction": facts.get("restriction", ""),  # مدفوع/تدريجي/دول معينة/تجريبي
            "regions": facts.get("regions", ""), "source_url": c.link, "source_name": c.source,
            "published": c.published, "gate_criterion": gate.criterion, "gate_quote": gate.quote}


def writer_prompt(c: Candidate, gate: GateResult) -> str:
    return ("TASK:write\nاكتب بالعربية الواضحة. أعد JSON فقط: {\"facts\":{company,product,action,audience,"
            "availability_status(announced|available_all|available_some|experimental|''),restriction,regions},"
            "\"fields\":{الحقول: arabic_title,what_happened,what_is_new,availability_note,why_it_matters,practical_tip,"
            "caption_extra — كل حقل {\"text\":...,\"evidence\":\"جملة حرفية من المصدر\"}}}. "
            "العنوان: من + فعل ماذا + لمن. availability_note سطر القيد، واتركه فارغًا إن لم يذكر المصدر قيدًا. "
            "why_it_matters موقف ملموس بلا وعد زائد. ممنوع ذكر البوت أو «اخترنا»، وممنوع ادعاء التوفر في الجزائر إن لم يذكره المصدر.\n"
            + json.dumps({"source": c.source, "title": c.title, "text": c.source_text[:8000]}, ensure_ascii=False))


def validate_fields(fields: dict, facts: dict, c: Candidate) -> dict:
    """يتحقق آليًا؛ يرفع SummaryRejected عند أي مخالفة، ويعيد {حقل: نص}."""
    src, out = c.source_text, {}
    if not isinstance(fields, dict):
        raise SummaryRejected("fields_not_object")
    status = facts.get("availability_status", "")
    if status not in AVAILABILITY + ("",):
        raise SummaryRejected(f"bad_availability_status:{status}")
    for name in OUTPUT_FIELDS:
        item = fields.get(name) or {}
        text = str(item.get("text", "") if isinstance(item, dict) else item).strip()
        if not text:
            if name in REQUIRED_FIELDS:
                raise SummaryRejected(f"missing_required_field:{name}")
            out[name] = ""
            continue
        if not quote_in_source(str(item.get("evidence", "")) if isinstance(item, dict) else "", src, 12):
            raise SummaryRejected(f"no_source_evidence:{name}")
        for w in FORBIDDEN_WORDS:
            if re.search(r"(?<![\u0621-\u064A])" + w + r"(?![\u0621-\u064A])", text):
                raise SummaryRejected(f"forbidden_word:{w}:{name}")
        if "الجزائر" in text and not ALGERIA_RE.search(src):
            raise SummaryRejected(f"unsourced_algeria_claim:{name}")
        if re.search(r"متاح (للجميع|لكل)|للجميع الآن", text) and status != "available_all":
            raise SummaryRejected(f"unsourced_available_to_all:{name}")
        if status in ("announced", "experimental") and re.search(r"متاح الآن|يمكنك استخدام(ه|ها) الآن|جرّب(ه|ها) الآن", text):
            raise SummaryRejected(f"announced_stated_as_available:{name}")
        out[name] = text
    t = out["arabic_title"]
    if GENERIC_TITLE_RE.search(t) or len(t) < 15 or len(t) > 90:
        raise SummaryRejected("generic_or_badly_sized_title")
    if status in ("available_some", "experimental", "announced") and not out["availability_note"]:
        raise SummaryRejected("restriction_line_missing")
    return out


def summarize(c: Candidate, gate: GateResult, llm: Callable[[str], str]) -> tuple:
    try:
        data = parse_json(llm(writer_prompt(c, gate)))
    except SummaryRejected:
        raise
    except Exception as e:  # noqa: BLE001
        raise SummaryRejected(f"summary_failed:{type(e).__name__}") from e
    facts = data.get("facts", {}) if isinstance(data, dict) else {}
    fields = validate_fields(data.get("fields") if isinstance(data, dict) else None, facts, c)
    return build_article(c, gate, facts), fields


# ---------------------------------------------------------------- 3) خط الاختيار (بلا قالب عام)
def decide(cands: list, llm: Callable[[str], str], fetch_page: Callable[[str], str]) -> Decision:
    log: list = []
    top = [enrich_with_page(c, fetch_page, log) for c in preselect(cands)]
    if not top:
        return Decision(MODE_SILENCE, "no_official_candidates", log=log)
    gates = evaluate_gate(top, llm)
    scored = []
    for i, c in enumerate(top):
        g = gates[i]
        if not g.passed:
            log.append(f"rejected:{c.link}:{g.reason}")
            continue
        s, det = score_candidate(c, g, llm)
        log.append(f"scored:{c.link}:{s}:{det.get('reason', 'capped' if det.get('capped') else 'ok')}")
        scored.append((s, i, c, g))
    if not scored:
        return Decision(MODE_SILENCE, "no_candidate_passed_gate", log=log)
    scored.sort(key=lambda x: (-x[0], x[1]))
    if scored[0][0] < TODAY_THRESHOLD:
        return Decision(MODE_SILENCE, f"best_score_below_threshold:{scored[0][0]}", scored[0][2], scored[0][0], log=log)
    for s, _, c, g in scored:
        if s < TODAY_THRESHOLD:
            break
        try:
            article, fields = summarize(c, g, llm)
        except SummaryRejected as e:
            log.append(f"summary_rejected:{c.link}:{e}")
            continue
        return Decision(mode_for(s), "selected", c, s, article, fields, log)
    return Decision(MODE_SILENCE, "all_summaries_failed", log=log)


# ---------------------------------------------------------------- البطاقة والتعليق
def build_caption(fields: dict, article: dict, limit: int = CAPTION_LIMIT) -> str:
    """تعليق «جرّبها في دقيقة»: يكمل البطاقة (نصائح/تفاصيل/مصدر) ولا يكرر نصوصها."""
    card = {_norm(fields[k]) for k in ("arabic_title", "what_happened", "what_is_new", "availability_note", "why_it_matters") if fields.get(k)}
    parts = ["⚡ جرّبها في دقيقة"]
    for key in ("practical_tip", "caption_extra"):
        t = fields.get(key, "")
        if t and _norm(t) not in card:
            parts.append(("🛠 " if key == "practical_tip" else "➕ ") + t)
    parts.append(f"🔗 المصدر الرسمي ({article['source_name']}): {article['source_url']}")
    parts.append("#ومضة #ذكاء_اصطناعي")
    text = "\n\n".join(parts)
    if len(text) > limit:  # قصّ الإضافة أولًا ثم النصيحة؛ الرابط يبقى
        keep = parts[0], parts[-2], parts[-1]
        body = [p for p in parts[1:-2]]
        while body and len("\n\n".join([keep[0], *body, keep[1], keep[2]])) > limit:
            body.pop()
        text = "\n\n".join([keep[0], *body, keep[1], keep[2]])
    return text[:limit]


def _pick_font(bold=False):
    """Cairo المحلي إن وُجد (نفس خط بطاقات الإنتاج)، وإلا Noto Kufi Arabic، وإلا DejaVu."""
    import os
    candidates = ["/tmp/cairo-var.ttf",
                  "/usr/share/fonts/truetype/noto/NotoKufiArabic-%s.ttf" % ("Bold" if bold else "Regular"),
                  "/usr/share/fonts/truetype/dejavu/DejaVuSans%s.ttf" % ("-Bold" if bold else "")]
    return next((c for c in candidates if os.path.exists(c)), candidates[-1])


FONT_REG = _pick_font()
FONT_BOLD = _pick_font(bold=True)
BACKGROUND_PATH = None  # يُضبط من bots.py: assets/bg-wamda.jpg إن وُجدت
CARD_SIZE = (1080, 1350)


def _wrap(draw, text, font, width):
    lines, cur = [], ""
    for w in text.split():
        t = (cur + " " + w).strip()
        if draw.textlength(t, font=font, direction="rtl", language="ar") <= width or not cur:
            cur = t
        else:
            lines.append(cur)
            cur = w
    return lines + ([cur] if cur else [])


def render_card(path: str, fields: dict, article: dict, mode: str, score: Optional[int] = None) -> str:
    from PIL import Image, ImageDraw, ImageFont
    W, H = CARD_SIZE
    img = Image.new("RGB", CARD_SIZE, "#0B1226")
    bg = None
    if BACKGROUND_PATH:
        try:
            bg = Image.open(BACKGROUND_PATH).convert("RGB")
        except Exception:
            bg = None
    if bg is None:
        try:
            import base64, io as _io
            from wamda_background import BACKGROUND_B64
            bg = Image.open(_io.BytesIO(base64.b64decode(BACKGROUND_B64))).convert("RGB")
        except Exception:
            bg = None
    if bg is not None:
        try:
            scale = max(W / bg.width, H / bg.height)
            bg = bg.resize((int(bg.width * scale) + 1, int(bg.height * scale) + 1))
            x, y0 = (bg.width - W) // 2, (bg.height - H) // 2
            img = bg.crop((x, y0, x + W, y0 + H))
            veil = Image.new("RGB", CARD_SIZE, "#0B1226")
            img = Image.blend(img, veil, 0.78)  # تعتيم يحفظ القراءة
        except Exception:
            pass
    d = ImageDraw.Draw(img)
    big = mode == MODE_BIG
    accent = "#F59E0B" if big else "#38BDF8"
    d.rectangle([0, 0, W, 14], fill=accent)
    M, right = 72, W - 72
    f = lambda p, s: ImageFont.truetype(p, s)  # noqa: E731
    def line(txt, font, y, fill, gap=14, width=W - 2 * M, x_right=None):
        for ln in _wrap(d, txt, font, width):
            d.text((x_right or right, y), ln, font=font, fill=fill, anchor="ra", direction="rtl", language="ar")
            y += font.size + gap
        return y
    tag = "ومضة كبرى" if big else "ومضة اليوم"
    d.rounded_rectangle([right - 330, 56, right, 126], radius=35, fill=accent)
    d.text((right - 165, 91), tag, font=f(FONT_BOLD, 38), fill="#0F172A", anchor="mm", direction="rtl", language="ar")
    d.text((M, 91), article["source_name"], font=f(FONT_REG, 30), fill="#94A3B8", anchor="lm")
    y = line(fields["arabic_title"], f(FONT_BOLD, 64), 180, "#FFFFFF", 30)
    d.line([M, y + 30, right, y + 30], fill=accent, width=3)
    y += 70
    for label, key, col in (("ما الذي صار", "what_happened", "#E2E8F0"), ("ما الجديد", "what_is_new", "#E2E8F0")):
        d.text((right, y), label, font=f(FONT_BOLD, 34), fill=accent, anchor="ra", direction="rtl", language="ar")
        y = line(fields[key], f(FONT_REG, 42), y + 52, col, 14) + 30
    if fields.get("availability_note"):
        h = len(_wrap(d, fields["availability_note"], f(FONT_REG, 36), W - 2 * M - 60)) * 52 + 36
        d.rounded_rectangle([M, y, right, y + h], radius=20, fill="#1E293B", outline=accent, width=2)
        line(fields["availability_note"], f(FONT_REG, 36), y + 18, "#FDE68A", 12, W - 2 * M - 60, right - 30)
        y += h + 30
    d.text((right, y), "لماذا يهمك؟", font=f(FONT_BOLD, 34), fill=accent, anchor="ra", direction="rtl", language="ar")
    line(fields["why_it_matters"], f(FONT_REG, 42), y + 52, "#E2E8F0", 14)
    d.text((W // 2, H - 50), "Random ideas | النشرة الذكية", font=f(FONT_REG, 28), fill="#64748B", anchor="mm", direction="rtl", language="ar")
    img.save(path)
    return path


def render_silence_card(path: str, decision: Decision) -> str:
    """بطاقة قرار داخلية موثقة (ليست للنشر): لماذا صمتت ومضة اليوم."""
    from PIL import Image, ImageDraw, ImageFont
    img = Image.new("RGB", CARD_SIZE, "#111827")
    d = ImageDraw.Draw(img)
    b, r = ImageFont.truetype(FONT_BOLD, 52), ImageFont.truetype(FONT_REG, 30)
    d.text((540, 120), "ومضة — قرار اليوم: صمت", font=b, fill="#F87171", anchor="mm", direction="rtl", language="ar")
    d.text((540, 200), "سجل داخلي — لا يُنشر", font=r, fill="#9CA3AF", anchor="mm", direction="rtl", language="ar")
    d.text((72, 290), f"reason: {decision.reason}", font=r, fill="#FFFFFF")
    y = 350
    for entry in decision.log[:14]:
        for ln in [entry[i:i + 62] for i in range(0, len(entry), 62)]:
            d.text((72, y), ln, font=ImageFont.truetype(FONT_REG, 24), fill="#D1D5DB")
            y += 34
        y += 8
    img.save(path)
    return path
