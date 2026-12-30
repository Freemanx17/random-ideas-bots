#!/usr/bin/env python3
"""اختبارات وحدات فهرس الفرق TeamIndex وكشف الشعار الفاسد والشارة البديلة."""

from __future__ import annotations

import hashlib
import io
import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from PIL import Image, ImageDraw

import bots


def make_valid_crest_png(primary=(180, 24, 36), accent=(245, 200, 60)) -> bytes:
    """توليد شعار PNG سليم متعدد الألوان والتفاصيل (> 512 بايت) للاختبار المحلي."""
    img = Image.new("RGBA", (128, 128), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.ellipse([8, 8, 120, 120], fill=primary + (255,), outline=accent + (255,), width=6)
    draw.polygon([(64, 24), (96, 64), (64, 104), (32, 64)], fill=accent + (255,))
    draw.ellipse([48, 48, 80, 80], fill=(255, 255, 255, 255))
    # إضافة تفاصيل خفيفة لضمان حجم > 512 بايت مثل الشعارات الحقيقية
    for i in range(16, 112, 8):
        draw.line([(i, 62), (i + 3, 66)], fill=(20, 20, 20, 255), width=2)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    data = buf.getvalue()
    assert len(data) >= bots.LOGO_MIN_BYTES, f"crest too small: {len(data)}"
    return data


def make_solid_square_png(size=(96, 96), color=(200, 200, 200, 255)) -> bytes:
    img = Image.new("RGBA", size, color)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


class TestTeamsIndex(unittest.TestCase):
    def test_seed_file_schema_and_coverage(self) -> None:
        path = Path(__file__).with_name("teams_index.json")
        self.assertTrue(path.exists())
        payload = json.loads(path.read_text(encoding="utf-8"))
        teams = payload["teams"]
        self.assertGreaterEqual(len(teams), 200)

        countries = set()
        types = set()
        for t in teams:
            self.assertIn("ar", t)
            self.assertIn("en", t)
            self.assertIn("type", t)
            self.assertIn("country", t)
            self.assertIn("logo", t)
            self.assertIn("override_url", t["logo"])
            self.assertIsNone(t["logo"]["override_url"])
            self.assertIn(t["type"], ("club", "national"))
            # لا معرّفات مخترعة غير مؤكدة من API-Football
            self.assertIsNone(t.get("id"))
            countries.add(t["country"])
            types.add(t["type"])

        self.assertEqual(types, {"club", "national"})
        for required_country in (
            "Algeria", "England", "Spain", "Germany", "Italy", "France",
            "Saudi-Arabia", "Morocco", "Tunisia", "Egypt", "Japan", "Brazil",
        ):
            self.assertIn(required_country, countries)

    def test_primary_id_and_normalized_name_resolution(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            idx_path = Path(tmp) / "teams_index.json"
            log_path = Path(tmp) / "logs" / "missing_teams.jsonl"
            idx_path.write_text(
                json.dumps(
                    {
                        "version": 1,
                        "teams": [
                            {
                                "id": 42,
                                "en": "Arsenal",
                                "ar": "أرسنال",
                                "type": "club",
                                "country": "England",
                                "logo": {"override_url": "https://cdn.example/arsenal-fixed.png"},
                            },
                            {
                                "id": None,
                                "en": "Atletico Madrid",
                                "ar": "أتلتيكو مدريد",
                                "short_ar": "أتلتيكو",
                                "type": "club",
                                "country": "Spain",
                                "logo": {"override_url": None},
                            },
                        ],
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            index = bots.TeamIndex(idx_path, log_path)

            # 1) المطابقة الأساسية بالمعرّف الرقمي حتى لو تغيّر الاسم الإنجليزي، مع override_url
            ar, logo = index.resolve({
                "id": 42,
                "name": "Arsenal FC (Renamed)",
                "logo": "https://api.example/corrupt.png",
            })
            self.assertEqual(ar, "أرسنال")
            self.assertEqual(logo, "https://cdn.example/arsenal-fixed.png")

            # 2) المطابقة الاحتياطية بالاسم الإنجليزي المطبّع (تشكيل وحالة أحرف)
            ar2, logo2 = index.resolve({
                "id": 530,
                "name": "Atlético-Madrid",
                "logo": "https://api.example/atleti.png",
            })
            self.assertEqual(ar2, "أتلتيكو مدريد")
            self.assertEqual(logo2, "https://api.example/atleti.png")

            # 3) short_ar عند الطلب
            short_name, _ = index.resolve(
                {"id": 530, "name": "Atlético Madrid", "logo": ""},
                prefer_short=True,
            )
            self.assertEqual(short_name, "أتلتيكو")

            # 4) تسجيل المعرّف غير المؤكد مرة واحدة فقط في التشغيل
            lines = [json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines()]
            self.assertEqual(len(lines), 1)
            self.assertEqual(lines[0]["reason"], "unconfirmed_id")
            self.assertEqual(lines[0]["id"], 530)

    def test_missing_team_logged_once_per_run(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            log_path = Path(tmp) / "logs" / "missing_teams.jsonl"
            index = bots.TeamIndex(bots.TEAMS_INDEX_PATH, log_path)

            team = {"id": 99999, "name": "FC Mystery Town", "logo": "https://api.example/99999.png"}
            ar1, logo1 = index.resolve(team, context={"league": "Test Cup"})
            ar2, logo2 = index.resolve(team, context={"league": "Test Cup"})

            self.assertEqual(ar1, "FC Mystery Town")
            self.assertEqual(logo1, "https://api.example/99999.png")
            self.assertEqual((ar1, logo1), (ar2, logo2))

            self.assertTrue(log_path.exists())
            records = [json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines()]
            self.assertEqual(len(records), 1)
            self.assertEqual(records[0]["reason"], "missing_team")
            self.assertEqual(records[0]["id"], 99999)
            self.assertEqual(records[0]["en"], "FC Mystery Town")

    def test_is_placeholder_bytes_detection(self) -> None:
        # 1) فارغ وصغير الحجم
        self.assertTrue(bots.is_placeholder_bytes(b""))
        self.assertTrue(bots.is_placeholder_bytes(b"tiny" * 20))
        # 2) نص غير صورة (مثل صفحة خطأ HTML)
        self.assertTrue(bots.is_placeholder_bytes(b"<html><body>404 Not Found</body></html>" * 30))
        # 3) صورة مربعة مصمتة بلون واحد أو شفافة
        self.assertTrue(bots.is_placeholder_bytes(make_solid_square_png(color=(0, 0, 0, 0))))
        self.assertTrue(bots.is_placeholder_bytes(make_solid_square_png(color=(220, 220, 220, 255))))

        # 4) شعار سليم يمر، لكنه يُرفض فورًا إذا طابقت بصمته SHA-256 القائمة السوداء
        valid_crest = make_valid_crest_png()
        self.assertFalse(bots.is_placeholder_bytes(valid_crest))
        digest = hashlib.sha256(valid_crest).hexdigest()
        self.assertTrue(bots.is_placeholder_bytes(valid_crest, extra_hashes={digest}))

    def test_logo_cache_and_fallback_badge_rendering(self) -> None:
        self.assertEqual(bots._team_monogram("Arsenal"), "AR")
        self.assertEqual(bots._team_monogram("MC Alger"), "MA")
        self.assertEqual(bots._team_monogram("Real Madrid"), "RM")
        self.assertEqual(bots._team_monogram(""), "FC")

        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            cache_dir = tmp_dir / "logo_cache"
            log_path = tmp_dir / "missing.jsonl"

            valid_logo_file = tmp_dir / "valid_crest.png"
            valid_logo_file.write_bytes(make_valid_crest_png())
            corrupt_logo_file = tmp_dir / "corrupt_logo.png"
            corrupt_logo_file.write_bytes(b"not-a-valid-png" * 5)

            # الشعار السليم يُحمّل ويُحفظ في الكاش المحلي
            img_ok = bots._download_logo(valid_logo_file.as_uri(), cache_dir=cache_dir)
            self.assertIsNotNone(img_ok)
            self.assertEqual(len(list(cache_dir.glob("*.bin"))), 1)

            # الشعار الفاسد يُرفض ولا يُحفظ في الكاش
            img_bad = bots._download_logo(corrupt_logo_file.as_uri(), cache_dir=cache_dir)
            self.assertIsNone(img_bad)
            self.assertEqual(len(list(cache_dir.glob("*.bin"))), 1)

            # توليد بطاقة تجمع شعارًا سليمًا (للمضيف) وشعارًا فاسدًا (للضيف -> شارة بديلة بحرفين)
            fixture = {
                "fixture": {"id": 5001, "date": "2026-12-30T20:00:00+01:00", "status": {"short": "NS"}},
                "league": {"id": 186, "name": "Ligue 1", "country": "Algeria"},
                "teams": {
                    "home": {"id": None, "name": "MC Alger", "logo": valid_logo_file.as_uri()},
                    "away": {"id": None, "name": "USM Alger", "logo": corrupt_logo_file.as_uri()},
                },
                "goals": {"home": None, "away": None},
            }
            index = bots.TeamIndex(bots.TEAMS_INDEX_PATH, log_path)
            card_bytes = bots.render_fixtures_card(
                [fixture],
                moment=datetime.fromisoformat("2026-12-30T09:57:00+01:00"),
                team_index=index,
                logo_cache_dir=cache_dir,
            )
            card_img = Image.open(io.BytesIO(card_bytes))
            self.assertEqual(card_img.size[0], 1080)
            # تحقق أن موقع الشارة البديلة للضيف (يسار: cx=130, cy=292) ليس مربعًا أبيض فارغًا
            center_px = card_img.getpixel((130, 292))
            self.assertNotEqual(center_px, (255, 255, 255))


if __name__ == "__main__":
    unittest.main(verbosity=2)
