#!/usr/bin/env python3
"""اختبار جاف لتوليد بطاقات الكابتن الحقيقية بأسماء TeamIndex والشعارات السليمة والشارة البديلة دون نشر."""

from __future__ import annotations

import argparse
import tempfile
from datetime import datetime
from pathlib import Path

import bots
import gatekeeper
from test_captain import make_fixture
from test_teams_index import make_valid_crest_png


def _attach_demo_logos(fixtures: list[dict], logo_dir: Path) -> list[dict]:
    """توليد شعارات محلية سليمة وشعار فاسد واحد في مجلد مؤقت (لا حزمة شعارات داخل المستودع)."""
    palettes = [
        ((20, 120, 62), (240, 200, 90)),    # أخضر/ذهبي
        ((185, 28, 42), (255, 255, 255)),   # أحمر/أبيض
        ((18, 72, 150), (240, 200, 90)),    # أزرق/ذهبي
        ((42, 42, 48), (240, 200, 90)),     # أسود/ذهبي
        ((145, 22, 56), (240, 200, 90)),    # عنابي/ذهبي
        ((18, 108, 130), (255, 255, 255)),  # سماوي/أبيض
    ]
    corrupt_path = logo_dir / "corrupt.png"
    corrupt_path.write_bytes(b"corrupt-placeholder")

    for idx, item in enumerate(fixtures):
        for side_idx, side in enumerate(("home", "away")):
            team = item["teams"][side]
            # محاكاة شعار فاسد لطرف واحد لإظهار الشارة البديلة بحرفين بجانب الشعارات السليمة
            if idx == 0 and side == "away":
                team["logo"] = corrupt_path.as_uri()
                continue
            p_color, a_color = palettes[(idx * 2 + side_idx) % len(palettes)]
            crest_path = logo_dir / f"crest_{idx}_{side}.png"
            crest_path.write_bytes(make_valid_crest_png(p_color, a_color))
            team["logo"] = crest_path.as_uri()
    return fixtures


def busy_day_fixtures() -> list[dict]:
    return [
        make_fixture(1001, 39, "Premier League", "England", "Manchester City", "Liverpool", "2026-12-30T17:30:00+01:00"),
        make_fixture(1002, 39, "Premier League", "England", "Arsenal", "Chelsea", "2026-12-30T18:30:00+01:00"),
        make_fixture(1003, 39, "Premier League", "England", "Manchester United", "Tottenham", "2026-12-30T20:00:00+01:00"),
        make_fixture(1004, 140, "La Liga", "Spain", "Real Madrid", "Barcelona", "2026-12-30T21:00:00+01:00"),
        make_fixture(1005, 140, "La Liga", "Spain", "Atletico Madrid", "Sevilla", "2026-12-30T19:00:00+01:00"),
        make_fixture(1006, 78, "Bundesliga", "Germany", "Bayern Munich", "Borussia Dortmund", "2026-12-30T18:30:00+01:00"),
        make_fixture(1007, 135, "Serie A", "Italy", "Inter", "AC Milan", "2026-12-30T20:45:00+01:00"),
        make_fixture(1008, 61, "Ligue 1", "France", "Paris Saint Germain", "Marseille", "2026-12-30T20:45:00+01:00"),
        make_fixture(1009, 186, "Ligue 1", "Algeria", "MC Alger", "USM Alger", "2026-12-30T17:00:00+01:00"),
        make_fixture(1010, 186, "Ligue 1", "Algeria", "CR Belouizdad", "JS Kabylie", "2026-12-30T16:00:00+01:00"),
        make_fixture(1011, 307, "Pro League", "Saudi-Arabia", "Al Hilal", "Al Nassr", "2026-12-30T19:00:00+01:00"),
        make_fixture(1012, 200, "Botola Pro", "Morocco", "Raja Casablanca", "Wydad Casablanca", "2026-12-30T20:00:00+01:00"),
        make_fixture(1013, 202, "Ligue 1", "Tunisia", "Esperance Tunis", "Club Africain", "2026-12-30T16:30:00+01:00"),
    ]


def poor_day_fixtures() -> list[dict]:
    """يوم فقير: مباراتان مؤهلتان فقط (1 جزائرية + 1 احتياطية سعودية بقمة) وسط حشو مرفوض."""
    return [
        make_fixture(2001, 186, "Ligue 1", "Algeria", "JS Saoura", "ASO Chlef", "2026-12-30T16:00:00+01:00"),
        make_fixture(2002, 307, "Pro League", "Saudi-Arabia", "Al Hilal", "Al Nassr", "2026-12-30T19:00:00+01:00"),
        make_fixture(2003, 307, "Pro League", "Saudi-Arabia", "Damac", "Al-Okhdood", "2026-12-30T17:00:00+01:00"),
        make_fixture(2004, 200, "Botola Pro", "Morocco", "FUS Rabat", "UTS Rabat", "2026-12-30T18:00:00+01:00"),
        make_fixture(2005, 202, "Ligue 1", "Tunisia", "Stade Tunisien", "US Monastir", "2026-12-30T15:00:00+01:00"),
        make_fixture(2006, 203, "Super Lig", "Turkey", "Galatasaray", "Fenerbahce", "2026-12-30T18:00:00+01:00"),
        make_fixture(2007, 10, "Friendlies", "World", "France", "Spain", "2026-12-30T20:00:00+01:00"),
    ]


def empty_poor_day_fixtures() -> list[dict]:
    """يوم فقير تمامًا بلا أي مباراة مؤهلة -> صمت موثق."""
    return [
        make_fixture(3001, 203, "Super Lig", "Turkey", "Galatasaray", "Fenerbahce", "2026-12-30T18:00:00+01:00"),
        make_fixture(3002, 307, "Pro League", "Saudi-Arabia", "Damac", "Al-Okhdood", "2026-12-30T17:00:00+01:00"),
        make_fixture(3003, 202, "Ligue 1", "Tunisia", "Stade Tunisien", "US Monastir", "2026-12-30T15:00:00+01:00"),
    ]


def run_dry(out_dir: Path) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    moment = datetime.fromisoformat("2026-12-30T09:57:00+01:00")

    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        logo_dir = tmp_path / "logos"
        logo_dir.mkdir()
        cache_dir = tmp_path / "logo_cache"
        missing_log = tmp_path / "missing_teams.jsonl"
        index = bots.TeamIndex(bots.TEAMS_INDEX_PATH, missing_log)

        busy_state = tmp_path / "busy_state.json"
        busy_chosen = bots.sports_data(
            fixtures=busy_day_fixtures(), now=moment, save_ids=True, state_path=busy_state
        )
        _attach_demo_logos(busy_chosen, logo_dir)
        busy_caption = bots.fixtures_caption(busy_chosen, moment=moment, team_index=index)
        gatekeeper.assert_clean_text(busy_caption)
        busy_card = bots.render_fixtures_card(
            busy_chosen, moment=moment, team_index=index, logo_cache_dir=cache_dir
        )
        busy_path = out_dir / "captain-busy-day-preview.png"
        busy_path.write_bytes(busy_card)

        poor_state = tmp_path / "poor_state.json"
        poor_chosen = bots.sports_data(
            fixtures=poor_day_fixtures(), now=moment, save_ids=True, state_path=poor_state
        )
        _attach_demo_logos(poor_chosen, logo_dir)
        poor_caption = bots.fixtures_caption(poor_chosen, moment=moment, team_index=index)
        gatekeeper.assert_clean_text(poor_caption)
        poor_card = bots.render_fixtures_card(
            poor_chosen, moment=moment, team_index=index, logo_cache_dir=cache_dir
        )
        poor_path = out_dir / "captain-poor-day-preview.png"
        poor_path.write_bytes(poor_card)

        empty_chosen = bots.sports_data(
            fixtures=empty_poor_day_fixtures(), now=moment, save_ids=False
        )
        assert empty_chosen == [], f"تُوقع صمت موثق لكن عادت {len(empty_chosen)} مباريات"
        cached_count = len(list(cache_dir.glob("*.bin")))

    print(f"=== يوم مزدحم ({len(busy_chosen)} مباريات) -> {busy_path} ({len(busy_card)} bytes) ===")
    print(busy_caption)
    print()
    print(f"=== يوم فقير ({len(poor_chosen)} مباراتان) -> {poor_path} ({len(poor_card)} bytes) ===")
    print(poor_caption)
    print()
    print(f"=== يوم فقير بلا مؤهلات: 0 مباريات (صمت موثق) | الشعارات المخبأة في الكاش المحلي: {cached_count} ===")


def main() -> int:
    parser = argparse.ArgumentParser(description="اختبار جاف لبطاقات الكابتن دون نشر")
    parser.add_argument("--out-dir", default=".", help="مجلد حفظ البطاقات التجريبية")
    args = parser.parse_args()
    run_dry(Path(args.out_dir))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
