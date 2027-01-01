#!/usr/bin/env python3
"""اختبارات وحدات منطق اختيار مباريات الكابتن (المرحلة الأولى)."""

from __future__ import annotations

import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

import bots


def make_fixture(
    fixture_id: int,
    league_id: int,
    league_name: str,
    country: str,
    home: str,
    away: str,
    kickoff: str = "2026-12-30T20:00:00+01:00",
    status: str = "NS",
    home_goals: int | None = None,
    away_goals: int | None = None,
) -> dict:
    return {
        "fixture": {
            "id": fixture_id,
            "date": kickoff,
            "status": {"short": status},
        },
        "league": {
            "id": league_id,
            "name": league_name,
            "country": country,
            "round": "Regular Season",
        },
        "teams": {
            "home": {"name": home, "logo": ""},
            "away": {"name": away, "logo": ""},
        },
        "goals": {"home": home_goals, "away": away_goals},
        "score": {"penalty": {"home": None, "away": None}},
    }


class TestCaptainSelection(unittest.TestCase):
    def test_big_clubs_size_and_bonus(self) -> None:
        self.assertGreaterEqual(len(bots.BIG_CLUBS), 30)
        self.assertLessEqual(len(bots.BIG_CLUBS), 40)
        self.assertIs(bots.big_clubs, bots.BIG_CLUBS)

        normal = make_fixture(1, 39, "Premier League", "England", "Fulham", "Brentford")
        one_big = make_fixture(2, 39, "Premier League", "England", "Arsenal", "Brentford")
        two_big = make_fixture(3, 39, "Premier League", "England", "Arsenal", "Liverpool")

        self.assertEqual(bots.captain_score(normal), 72)
        self.assertEqual(bots.captain_score(one_big), 82)
        self.assertEqual(bots.captain_score(two_big), 92)

    def test_big_club_name_normalization(self) -> None:
        # حالة 31 ديسمبر: الاسم في المصدر «Al-Ittihad FC» لا «Al Ittihad»
        ittihad = make_fixture(
            10, 307, "Pro League", "Saudi-Arabia", "Al-Ittihad FC", "Al Taawoun")
        self.assertEqual(bots.captain_score(ittihad), 64)
        self.assertGreaterEqual(bots.captain_score(ittihad), bots.CAPTAIN_MIN_SCORE)

        for variant in ("Al-Ittihad", "AL ITTIHAD FC", "Al Ittihad SC",
                        "Al-Ittihad CF", "al ittihad afc"):
            fixture = make_fixture(
                11, 307, "Pro League", "Saudi-Arabia", variant, "Al Taawoun")
            self.assertEqual(bots.captain_score(fixture), 64, variant)

        # فريق غير قمة لا يأخذ نقاط قمة
        non_big = make_fixture(
            12, 307, "Pro League", "Saudi-Arabia", "Al Taawoun FC", "Damac FC")
        self.assertEqual(bots.captain_score(non_big), 54)

        # الكلمات المميزة تبقى: Al Ahli Saudi لا يساوي Al Ahli
        self.assertNotEqual(bots.normalize_team_name("Al Ahli Saudi"),
                            bots.normalize_team_name("Al Ahli"))
        ahli = make_fixture(
            13, 307, "Pro League", "Saudi-Arabia", "Al Ahli FC", "Damac")
        self.assertEqual(bots.captain_score(ahli), 64)
        ahli_saudi = make_fixture(
            14, 307, "Pro League", "Saudi-Arabia", "Al Ahli Saudi", "Damac")
        self.assertEqual(bots.captain_score(ahli_saudi), 54)

        # الترجمة بالاسم المطبّع أيضًا
        self.assertEqual(bots.team_ar("Al-Ittihad FC"), "الاتحاد")

    def test_priority_tiers_order(self) -> None:
        fixtures = [
            make_fixture(101, 202, "Ligue 1", "Tunisia", "Esperance Tunis", "Stade Tunisien"),
            make_fixture(102, 200, "Botola Pro", "Morocco", "Wydad Casablanca", "FUS Rabat"),
            make_fixture(103, 307, "Pro League", "Saudi-Arabia", "Al Hilal", "Damac"),
            make_fixture(104, 186, "Ligue 1", "Algeria", "JS Saoura", "ASO Chlef"),
            make_fixture(105, 61, "Ligue 1", "France", "Lille", "Nice"),
            make_fixture(106, 135, "Serie A", "Italy", "Bologna", "Torino"),
            make_fixture(107, 78, "Bundesliga", "Germany", "Stuttgart", "Wolfsburg"),
            make_fixture(108, 140, "La Liga", "Spain", "Getafe", "Osasuna"),
            make_fixture(109, 39, "Premier League", "England", "Fulham", "Brentford"),
            make_fixture(110, 12, "CAF Champions League", "World", "Mamelodi Sundowns", "Orlando Pirates"),
            make_fixture(111, 2, "UEFA Champions League", "World", "Benfica", "Celtic"),
            make_fixture(112, 7, "Asian Cup", "World", "Japan", "South Korea"),
            make_fixture(113, 6, "Africa Cup of Nations", "World", "Senegal", "Nigeria"),
            make_fixture(114, 4, "Euro Championship", "World", "France", "Spain"),
            make_fixture(115, 1, "World Cup", "World", "Brazil", "Argentina"),
        ]
        # Verify base scores strictly follow priority order for non-big-club matches
        scores = {
            f["fixture"]["id"]: bots.captain_score(f) for f in fixtures
        }
        self.assertGreater(scores[115], scores[114])  # World Cup > Euro
        self.assertGreater(scores[114], scores[113])  # Euro > AFCON
        self.assertGreater(scores[113], scores[112])  # AFCON > Asian Cup
        self.assertGreater(scores[112], scores[111])  # Asian Cup > UCL
        self.assertGreater(scores[111], scores[110])  # UCL > CAF CL
        self.assertGreater(scores[110], scores[109])  # CAF CL > Premier League
        self.assertGreater(scores[109], scores[108])  # PL > La Liga
        self.assertGreater(scores[108], scores[107])  # La Liga > Bundesliga
        self.assertGreater(scores[107], scores[106])  # Bundesliga > Serie A
        self.assertGreater(scores[106], scores[105])  # Serie A > Ligue 1
        self.assertGreater(scores[105], scores[104])  # Ligue 1 > Algerian Ligue 1
        # Reserve base order (without big-club bonus)
        self.assertGreater(
            bots.CAPTAIN_LEAGUE_SPECS["saudi_pro"]["base"],
            bots.CAPTAIN_LEAGUE_SPECS["morocco_botola"]["base"],
        )
        self.assertGreater(
            bots.CAPTAIN_LEAGUE_SPECS["morocco_botola"]["base"],
            bots.CAPTAIN_LEAGUE_SPECS["tunisia_ligue_1"]["base"],
        )

    def test_busy_day_caps_and_algerian_reservation(self) -> None:
        """يوم مزدحم: سقف صارم (2 للكبرى والجزائري) + حجز مقعد جزائري + استبعاد الاحتياطية."""
        fixtures = [
            # 4 Premier League matches (including 3 big clashes)
            make_fixture(1, 39, "Premier League", "England", "Manchester City", "Liverpool", "2026-12-30T17:30:00+01:00"),
            make_fixture(2, 39, "Premier League", "England", "Arsenal", "Chelsea", "2026-12-30T18:00:00+01:00"),
            make_fixture(3, 39, "Premier League", "England", "Manchester United", "Tottenham", "2026-12-30T19:00:00+01:00"),
            make_fixture(4, 39, "Premier League", "England", "Fulham", "Brentford", "2026-12-30T16:00:00+01:00"),
            # 3 La Liga matches
            make_fixture(5, 140, "La Liga", "Spain", "Real Madrid", "Barcelona", "2026-12-30T21:00:00+01:00"),
            make_fixture(6, 140, "La Liga", "Spain", "Atletico Madrid", "Sevilla", "2026-12-30T19:30:00+01:00"),
            make_fixture(7, 140, "La Liga", "Spain", "Getafe", "Osasuna", "2026-12-30T15:00:00+01:00"),
            # 3 Bundesliga matches
            make_fixture(8, 78, "Bundesliga", "Germany", "Bayern Munich", "Borussia Dortmund", "2026-12-30T18:30:00+01:00"),
            make_fixture(9, 78, "Bundesliga", "Germany", "Bayer Leverkusen", "Stuttgart", "2026-12-30T15:30:00+01:00"),
            make_fixture(10, 78, "Bundesliga", "Germany", "Wolfsburg", "Augsburg", "2026-12-30T15:30:00+01:00"),
            # 2 Serie A matches
            make_fixture(11, 135, "Serie A", "Italy", "Inter", "AC Milan", "2026-12-30T20:45:00+01:00"),
            make_fixture(12, 135, "Serie A", "Italy", "Juventus", "Napoli", "2026-12-30T18:00:00+01:00"),
            # 1 Algerian Ligue 1 match (mid-table, score=62, lower than all European big clashes)
            make_fixture(13, 186, "Ligue 1", "Algeria", "JS Saoura", "ASO Chlef", "2026-12-30T16:00:00+01:00"),
            # Reserve league big clashes that must NOT displace primary leagues
            make_fixture(14, 307, "Pro League", "Saudi-Arabia", "Al Hilal", "Al Nassr", "2026-12-30T19:00:00+01:00"),
            make_fixture(15, 200, "Botola Pro", "Morocco", "Raja Casablanca", "Wydad Casablanca", "2026-12-30T20:00:00+01:00"),
        ]

        chosen = bots.select_captain(fixtures)
        ids = [m["fixture"]["id"] for m in chosen]

        self.assertEqual(len(chosen), 6)
        # Strict cap of 2 per major league
        league_counts: dict[int, int] = {}
        for m in chosen:
            lid = m["league"]["id"]
            league_counts[lid] = league_counts.get(lid, 0) + 1
        for lid in (39, 140, 78, 135, 61, 186):
            self.assertLessEqual(league_counts.get(lid, 0), 2)

        # Guaranteed Algerian match even though its score (62) is lower than European clashes
        self.assertIn(13, ids)
        # Reserve leagues must NOT appear on a full busy day
        self.assertNotIn(14, ids)
        self.assertNotIn(15, ids)

    def test_busy_day_without_algerian_match(self) -> None:
        """غياب مباراة جزائرية: تمتلئ المقاعد الستة طبيعيًا دون خلل مع احترام السقف."""
        fixtures = [
            make_fixture(1, 39, "Premier League", "England", "Manchester City", "Liverpool"),
            make_fixture(2, 39, "Premier League", "England", "Arsenal", "Chelsea"),
            make_fixture(3, 39, "Premier League", "England", "Manchester United", "Tottenham"),
            make_fixture(4, 140, "La Liga", "Spain", "Real Madrid", "Barcelona"),
            make_fixture(5, 140, "La Liga", "Spain", "Atletico Madrid", "Sevilla"),
            make_fixture(6, 78, "Bundesliga", "Germany", "Bayern Munich", "Borussia Dortmund"),
            make_fixture(7, 135, "Serie A", "Italy", "Inter", "AC Milan"),
            make_fixture(8, 61, "Ligue 1", "France", "Paris Saint Germain", "Marseille"),
        ]

        chosen = bots.select_captain(fixtures)
        self.assertEqual(len(chosen), 6)
        self.assertFalse(any(bots._is_algerian_match(m) for m in chosen))
        pl_count = sum(1 for m in chosen if m["league"]["id"] == 39)
        self.assertEqual(pl_count, 2)

    def test_algerian_league_cap_max_two(self) -> None:
        """سقف الدوري الجزائري صارم (مباراتان كحد أقصى) حتى لو لعبت 4 قمم جزائرية."""
        fixtures = [
            make_fixture(1, 186, "Ligue 1", "Algeria", "MC Alger", "USM Alger"),
            make_fixture(2, 186, "Ligue 1", "Algeria", "CR Belouizdad", "JS Kabylie"),
            make_fixture(3, 186, "Ligue 1", "Algeria", "ES Setif", "CS Constantine"),
            make_fixture(4, 186, "Ligue 1", "Algeria", "JS Saoura", "ASO Chlef"),
        ]

        chosen = bots.select_captain(fixtures)
        self.assertEqual(len(chosen), 2)
        for m in chosen:
            self.assertEqual(m["league"]["id"], 186)

    def test_poor_day_strict_threshold_silence(self) -> None:
        """يوم فقير تمامًا: حد النقاط لا يُكسر أبدًا -> صمت موثق بدل الحشو."""
        fixtures = [
            # Non-whitelisted leagues
            make_fixture(1, 203, "Super Lig", "Turkey", "Galatasaray", "Fenerbahce"),
            make_fixture(2, 88, "Eredivisie", "Netherlands", "Ajax", "PSV"),
            make_fixture(3, 71, "Serie A", "Brazil", "Flamengo", "Palmeiras"),
            # Youth and friendlies (excluded)
            make_fixture(4, 39, "Premier League U21", "England", "Arsenal U21", "Chelsea U21"),
            make_fixture(5, 10, "Friendlies", "World", "France", "Germany"),
            # Reserve leagues with NO big clubs (scores 54, 52, 50 < 60 -> rejected!)
            make_fixture(6, 307, "Pro League", "Saudi-Arabia", "Damac", "Al-Okhdood"),
            make_fixture(7, 200, "Botola Pro", "Morocco", "FUS Rabat", "UTS Rabat"),
            make_fixture(8, 202, "Ligue 1", "Tunisia", "Stade Tunisien", "US Monastir"),
        ]

        chosen = bots.select_captain(fixtures)
        self.assertEqual(chosen, [])
        self.assertEqual(bots.fixtures_caption(chosen), "")
        self.assertEqual(bots.results_caption(chosen), "")

    def test_poor_day_with_reserve_leagues_order_and_cap_one(self) -> None:
        """يوم فقير به 1 جزائرية + احتياطية: السعودي فالمغربي فالتونسي، مباراة واحدة لكل دوري احتياطي."""
        fixtures = [
            make_fixture(1, 186, "Ligue 1", "Algeria", "MC Alger", "USM Alger"),
            # 2 Saudi big matches -> cap 1 (Al Hilal vs Al Nassr wins)
            make_fixture(2, 307, "Pro League", "Saudi-Arabia", "Al Hilal", "Al Nassr"),
            make_fixture(3, 307, "Pro League", "Saudi-Arabia", "Al Ittihad", "Al Ahli"),
            # 2 Moroccan big matches -> cap 1
            make_fixture(4, 200, "Botola Pro", "Morocco", "Raja Casablanca", "Wydad Casablanca"),
            make_fixture(5, 200, "Botola Pro", "Morocco", "Wydad Casablanca", "FUS Rabat"),
            # 2 Tunisian big matches -> cap 1
            make_fixture(6, 202, "Ligue 1", "Tunisia", "Esperance Tunis", "Club Africain"),
            make_fixture(7, 202, "Ligue 1", "Tunisia", "Club Africain", "US Monastir"),
            # Non-qualifying filler
            make_fixture(8, 203, "Super Lig", "Turkey", "Galatasaray", "Besiktas"),
        ]

        chosen = bots.select_captain(fixtures)
        ids = [m["fixture"]["id"] for m in chosen]
        self.assertEqual(len(chosen), 4)
        self.assertEqual(ids[0], 1)  # Primary Algerian match first
        # Exactly 1 per reserve league, in Saudi -> Moroccan -> Tunisian order
        self.assertEqual(ids[1:], [2, 4, 6])

    def test_morning_ids_saved_and_reused_at_night(self) -> None:
        """حفظ معرّفات مواعيد الصباح 09:57 لتغطي نتائج الليل 23:10 المباريات نفسها."""
        morning_now = datetime.fromisoformat("2026-12-30T09:57:00+01:00")
        day = "2026-12-30"

        morning_pool = [
            make_fixture(201, 39, "Premier League", "England", "Arsenal", "Liverpool", "2026-12-30T20:00:00+01:00", "NS"),
            make_fixture(202, 140, "La Liga", "Spain", "Real Madrid", "Barcelona", "2026-12-30T21:00:00+01:00", "NS"),
            make_fixture(203, 186, "Ligue 1", "Algeria", "MC Alger", "USM Alger", "2026-12-30T18:00:00+01:00", "NS"),
            # Already started before 09:57+15 -> skipped in morning
            make_fixture(204, 78, "Bundesliga", "Germany", "Bayern Munich", "Borussia Dortmund", "2026-12-30T10:00:00+01:00", "NS"),
        ]

        with tempfile.TemporaryDirectory() as tmp:
            state_path = Path(tmp) / "state.json"
            state_path.write_text(json.dumps({"seen": ["keep-me"]}), encoding="utf-8")

            morning_chosen = bots.sports_data(
                fixtures=morning_pool, now=morning_now, save_ids=True, state_path=state_path
            )
            self.assertEqual([m["fixture"]["id"] for m in morning_chosen], [203, 201, 202])

            saved_ids = bots.load_captain_morning_ids(day=day, state_path=state_path)
            self.assertEqual(saved_ids, [203, 201, 202])
            # Existing state keys must be preserved
            raw_state = json.loads(state_path.read_text(encoding="utf-8"))
            self.assertEqual(raw_state["seen"], ["keep-me"])

            # Night 23:10: 201 & 203 finished, 202 still live (2H), plus an extra finished match 204
            night_pool = [
                make_fixture(201, 39, "Premier League", "England", "Arsenal", "Liverpool", "2026-12-30T20:00:00+01:00", "FT", 2, 1),
                make_fixture(202, 140, "La Liga", "Spain", "Real Madrid", "Barcelona", "2026-12-30T21:00:00+01:00", "2H", 1, 1),
                make_fixture(203, 186, "Ligue 1", "Algeria", "MC Alger", "USM Alger", "2026-12-30T18:00:00+01:00", "FT", 1, 0),
                make_fixture(204, 78, "Bundesliga", "Germany", "Bayern Munich", "Borussia Dortmund", "2026-12-30T10:00:00+01:00", "FT", 3, 2),
            ]
            night_chosen = bots.sports_results_data(
                fixtures=night_pool, day=day, state_path=state_path
            )
            # Only finished matches from the morning saved IDs (201 and 203), NOT 204 and NOT live 202
            self.assertEqual([m["fixture"]["id"] for m in night_chosen], [201, 203])

    def test_algeria_national_team_always_included(self) -> None:
        """منتخب الجزائر يدخل دائمًا حتى في الوديات، مع احترام استبعاد بقية الوديات."""
        fixtures = [
            make_fixture(301, 10, "Friendlies", "World", "Algeria", "Senegal"),
            make_fixture(302, 10, "Friendlies", "World", "France", "Spain"),
        ]
        chosen = bots.select_captain(fixtures)
        self.assertEqual([m["fixture"]["id"] for m in chosen], [301])


if __name__ == "__main__":
    unittest.main(verbosity=2)
