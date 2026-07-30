"""Donut geometry.

The invariant these defend is that **the ring tells the truth**: the arcs plus
their gaps close exactly one circumference, in the drawn order, with no slice
overlapping another and none disappearing.

That is not automatic. Two forces pull against each other -- a minimum arc
length so a tiny category stays visible, and a fixed gap so neighbours stay
apart -- and both borrow length the circle does not have. Getting it wrong is
invisible in code review and obvious on screen, so it is pinned here.
"""

import math
from decimal import Decimal

from django.test import SimpleTestCase

from tracker.charts import MIN_ARC, SLICE_GAP, donut


def make_rows(values, slots=None):
    """Rows in the shape analytics.category_totals returns."""
    total = sum(values)
    slots = slots or ['1', '2', '3', '4', '5', '6', '7', None]
    return [
        {
            'name': f'Category {index}',
            'total': Decimal(str(value)),
            'color_slot': slots[index % len(slots)],
            'share': float(value) / float(total) * 100 if total else 0.0,
        }
        for index, value in enumerate(values)
    ]


class DonutGeometryTests(SimpleTestCase):
    def consumed(self, chart):
        """Total arc length the ring actually spends, gaps included."""
        return sum(s['dash'] for s in chart['slices']) + SLICE_GAP * chart['count']

    def test_arcs_and_gaps_close_the_ring(self):
        chart = donut(make_rows([310, 205, 180, 145, 60, 20, 5, 1]))
        self.assertAlmostEqual(
            self.consumed(chart), chart['circumference'], places=1,
        )

    def test_ring_closes_even_when_every_slice_hits_the_floor(self):
        chart = donut(make_rows([1] * 8))
        self.assertAlmostEqual(
            self.consumed(chart), chart['circumference'], places=1,
        )

    def test_ring_closes_when_one_slice_dwarfs_the_rest(self):
        # The case that pays the floor's debt: two arcs are floored and the
        # first has to give back nearly all of it.
        chart = donut(make_rows([100000, 1, 1]))
        self.assertAlmostEqual(
            self.consumed(chart), chart['circumference'], places=1,
        )

    def test_no_slice_overlaps_the_next(self):
        chart = donut(make_rows([310, 205, 180, 145, 60, 20, 5, 1]))
        for earlier, later in zip(chart['slices'], chart['slices'][1:]):
            start_of_earlier = -earlier['offset']
            end_of_earlier = start_of_earlier + earlier['dash']
            start_of_later = -later['offset']
            self.assertLessEqual(
                end_of_earlier, start_of_later + 0.01,
                f'{earlier["name"]} runs into {later["name"]}',
            )

    def test_last_slice_does_not_wrap_past_the_first(self):
        chart = donut(make_rows([310, 205, 180, 145, 60, 20, 5, 1]))
        last = chart['slices'][-1]
        self.assertLessEqual(-last['offset'] + last['dash'], chart['circumference'])

    def test_a_tiny_slice_still_gets_a_visible_arc(self):
        # 0.01% of the total. Without the floor it is a fraction of a pixel and
        # vanishes, while its row is still sitting in the legend.
        chart = donut(make_rows([10000, 1]))
        self.assertGreaterEqual(chart['slices'][-1]['dash'], MIN_ARC)

    def test_dash_and_gap_sum_to_the_circumference_per_slice(self):
        # Each slice is a full circle whose stroke is dashed; if the pair does
        # not sum to the circumference the pattern repeats around the ring.
        chart = donut(make_rows([50, 30, 20]))
        for slice_ in chart['slices']:
            self.assertAlmostEqual(
                slice_['dash'] + slice_['gap'], chart['circumference'], places=1,
            )

    def test_slices_keep_the_order_they_were_given(self):
        chart = donut(make_rows([300, 200, 100]))
        self.assertEqual(
            [s['name'] for s in chart['slices']],
            ['Category 0', 'Category 1', 'Category 2'],
        )
        self.assertEqual([s['index'] for s in chart['slices']], [0, 1, 2])

    def test_offsets_run_backwards(self):
        # SVG counts stroke-dashoffset against the path direction, so every
        # offset after the first must be negative or the slices stack up at
        # twelve o'clock.
        chart = donut(make_rows([50, 30, 20]))
        self.assertEqual(chart['slices'][0]['offset'], 0)
        for slice_ in chart['slices'][1:]:
            self.assertLess(slice_['offset'], 0)

    def test_geometry_matches_the_declared_size(self):
        chart = donut(make_rows([1, 1]), size=200, thickness=20)
        self.assertEqual(chart['radius'], 90)
        self.assertAlmostEqual(
            chart['circumference'], 2 * math.pi * 90, places=1,
        )
        self.assertEqual(chart['center'], 100)


class DonutEdgeCaseTests(SimpleTestCase):
    def test_a_single_slice_is_a_plain_full_ring(self):
        # Dashing a full circle leaves a seam where the dash meets its own
        # start, which reads as a second tiny category that is not there.
        chart = donut(make_rows([500]))
        self.assertTrue(chart['single'])
        self.assertEqual(chart['slices'][0]['dash'], chart['circumference'])

    def test_no_rows_is_empty_not_a_zero_ring(self):
        chart = donut([])
        self.assertTrue(chart['empty'])
        self.assertEqual(chart['slices'], [])

    def test_the_other_rollup_gets_a_neutral_slot(self):
        # It is not a category, so it must not borrow a category's identity
        # colour -- two "Other" rows in different periods would otherwise look
        # like two different named things.
        chart = donut(make_rows([50, 30], slots=['1', None]))
        self.assertEqual(chart['slices'][-1]['color_slot'], 'other')
        self.assertTrue(chart['slices'][-1]['is_other'])


class DonutTotalsTests(SimpleTestCase):
    def test_total_is_the_sum_and_stays_decimal(self):
        chart = donut(make_rows([10, 20, 30]))
        self.assertEqual(chart['total'], Decimal('60'))
        self.assertIsInstance(chart['total'], Decimal)

    def test_totals_are_preformatted_as_dollars(self):
        chart = donut(make_rows([1500, 500]))
        self.assertIn('A$', chart['total_text'])
        self.assertIn('2,000.00', chart['total_text'])
        self.assertEqual(chart['total_compact'], '2k')

    def test_legend_bars_are_relative_to_the_largest_not_the_total(self):
        # The legend track answers "how does this compare to the biggest
        # spend", so the top row is always full width.
        chart = donut(make_rows([300, 150]))
        self.assertEqual(chart['slices'][0]['percent'], 100.0)
        self.assertEqual(chart['slices'][1]['percent'], 50.0)

    def test_a_near_zero_legend_bar_keeps_a_sliver(self):
        chart = donut(make_rows([10000, 1]))
        self.assertGreaterEqual(chart['slices'][-1]['percent'], 1.0)
