"""Unit-тесты для логики выравнивания точек резки и расчёта сегментов."""

from __future__ import annotations

import unittest

from adl import align_cut_to_silence, chapter_segments, nonsilent_segments


class AlignCutToSilenceTest(unittest.TestCase):
    def test_no_silence_returns_unchanged(self):
        self.assertEqual(align_cut_to_silence(100.0, [], 3.0, 0.1), 100.0)

    def test_far_from_silence_returns_unchanged(self):
        silences = [(50.0, 51.0)]
        self.assertEqual(align_cut_to_silence(100.0, silences, 3.0, 0.1), 100.0)

    def test_cut_inside_silence_snaps_to_tail(self):
        silences = [(99.0, 101.0)]
        self.assertAlmostEqual(
            align_cut_to_silence(100.0, silences, 3.0, 0.1), 100.9
        )

    def test_cut_before_silence_within_window_snaps_to_tail(self):
        silences = [(99.5, 102.0)]
        self.assertAlmostEqual(
            align_cut_to_silence(99.0, silences, 3.0, 0.1), 101.9
        )

    def test_cut_after_silence_within_window_snaps_to_tail(self):
        silences = [(99.0, 100.0)]
        self.assertAlmostEqual(
            align_cut_to_silence(101.0, silences, 3.0, 0.1), 99.9
        )

    def test_cut_outside_search_window_unchanged(self):
        silences = [(50.0, 51.0)]
        self.assertEqual(align_cut_to_silence(60.0, silences, 3.0, 0.1), 60.0)

    def test_short_silence_clamps_to_start(self):
        # tail_pad больше длительности интервала тишины — cut не должен уйти раньше ss
        silences = [(100.0, 100.05)]
        self.assertAlmostEqual(
            align_cut_to_silence(100.0, silences, 3.0, 0.1), 100.0
        )

    def test_picks_closest_silence_when_multiple_in_window(self):
        # cut=100; (95,96) — расстояние 4; (101,103) — расстояние 1; берём вторую
        silences = [(95.0, 96.0), (101.0, 103.0)]
        self.assertAlmostEqual(
            align_cut_to_silence(100.0, silences, 5.0, 0.1), 102.9
        )


class NonsilentSegmentsTest(unittest.TestCase):
    def test_no_silence_single_segment(self):
        self.assertEqual(
            nonsilent_segments([], 200.0, tail_pad=0.1), [(0.0, 200.0)]
        )

    def test_single_silence_cut_at_tail(self):
        segs = nonsilent_segments([(100.0, 102.0)], 200.0, tail_pad=0.1)
        self.assertEqual(len(segs), 2)
        self.assertAlmostEqual(segs[0][1], 101.9)
        self.assertAlmostEqual(segs[1][0], 101.9)
        self.assertAlmostEqual(segs[1][1], 200.0)

    def test_short_silence_cut_at_start(self):
        segs = nonsilent_segments([(100.0, 100.05)], 200.0, tail_pad=0.1)
        self.assertEqual(len(segs), 2)
        self.assertAlmostEqual(segs[0][1], 100.0)

    def test_overlapping_silences_merged_then_aligned(self):
        segs = nonsilent_segments(
            [(10.0, 12.0), (11.0, 15.0)], 100.0, tail_pad=0.1
        )
        self.assertEqual(len(segs), 2)
        self.assertAlmostEqual(segs[0][1], 14.9)
        self.assertAlmostEqual(segs[1][0], 14.9)


class ChapterSegmentsTest(unittest.TestCase):
    def test_aligns_internal_boundaries_to_silence(self):
        # Имитация реальных границ из файла пользователя:
        # chapters сходятся ровно в 227.008 и 478.024,
        # а тишина — в 227.104..229.029 и 477.833..480.090.
        chapters = [
            {"start_time": 0.0, "end_time": 227.008, "title": "Track 1"},
            {"start_time": 227.008, "end_time": 478.024, "title": "Track 2"},
            {"start_time": 478.024, "end_time": 700.0, "title": "Track 3"},
        ]
        silences = [(227.104, 229.029), (477.833, 480.090)]
        segments, titles = chapter_segments(
            chapters, silences, search_window=3.0, tail_pad=0.1
        )
        self.assertEqual(titles, ["Track 1", "Track 2", "Track 3"])
        self.assertEqual(len(segments), 3)
        # Первый старт и последний конец сохранены
        self.assertEqual(segments[0][0], 0.0)
        self.assertEqual(segments[-1][1], 700.0)
        # Внутренние границы сдвинуты к (silence_end - tail_pad)
        self.assertAlmostEqual(segments[0][1], 228.929)
        self.assertAlmostEqual(segments[1][0], 228.929)
        self.assertAlmostEqual(segments[1][1], 479.990)
        self.assertAlmostEqual(segments[2][0], 479.990)

    def test_keeps_chapter_boundary_when_no_silence_nearby(self):
        chapters = [
            {"start_time": 0.0, "end_time": 100.0, "title": "A"},
            {"start_time": 100.0, "end_time": 200.0, "title": "B"},
        ]
        # Тишина далеко от метки 100 (вне окна 3.0)
        silences = [(50.0, 51.0)]
        segments, _ = chapter_segments(
            chapters, silences, search_window=3.0, tail_pad=0.1
        )
        self.assertEqual(segments, [(0.0, 100.0), (100.0, 200.0)])

    def test_skips_snap_that_would_go_backwards(self):
        # Соседние главы очень короткие, силенс снапнул бы вторую границу
        # ДО первой — тогда оставляем границу как было.
        chapters = [
            {"start_time": 0.0, "end_time": 10.0, "title": "A"},
            {"start_time": 10.0, "end_time": 11.0, "title": "B"},
            {"start_time": 11.0, "end_time": 50.0, "title": "C"},
        ]
        # Тишина 9..15 захватит обе метки 10 и 11; вторая снапнется к 14.9
        # — это ОК (после первого). Но если бы вторая снапнулась раньше первой,
        # должны откатиться. Симуляция этого: единственный силенс 9..10.5
        # рядом с обеими метками 10 и 11.
        silences = [(9.0, 10.5)]
        segments, _ = chapter_segments(
            chapters, silences, search_window=3.0, tail_pad=0.1
        )
        # Первая граница: snap к 10.4 (10.5 - 0.1)
        # Вторая граница: snap к 10.4 — но это <= prev_cut, оставляем 11.0
        self.assertAlmostEqual(segments[0][1], 10.4)
        self.assertAlmostEqual(segments[1][0], 10.4)
        self.assertAlmostEqual(segments[1][1], 11.0)


if __name__ == "__main__":
    unittest.main()
