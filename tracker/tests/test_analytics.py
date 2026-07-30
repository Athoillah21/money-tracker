"""Grouping per day, week, and month -- the core feature.

The cases that matter most are the boundaries (a week spanning a month end, a
month with 28 days) and the zero-fill, since an omitted empty bucket makes a
chart misreport the trend.
"""

from datetime import date
from decimal import Decimal

from django.test import TestCase

from tracker import analytics
from tracker.analytics import DAY, MONTH, WEEK
from tracker.models import Budget, Category, Kind, Transaction, Wallet


class DateHelperTests(TestCase):
    def test_week_start_is_monday(self):
        # 2026-07-30 is a Thursday.
        self.assertEqual(analytics.week_start(date(2026, 7, 30)), date(2026, 7, 27))
        # A Monday is its own week start.
        self.assertEqual(analytics.week_start(date(2026, 7, 27)), date(2026, 7, 27))
        # A Sunday belongs to the week that began the previous Monday.
        self.assertEqual(analytics.week_start(date(2026, 8, 2)), date(2026, 7, 27))

    def test_month_end_handles_short_and_leap_months(self):
        self.assertEqual(analytics.month_end(date(2026, 2, 10)), date(2026, 2, 28))
        self.assertEqual(analytics.month_end(date(2024, 2, 10)), date(2024, 2, 29))
        self.assertEqual(analytics.month_end(date(2026, 4, 1)), date(2026, 4, 30))
        self.assertEqual(analytics.month_end(date(2026, 12, 31)), date(2026, 12, 31))

    def test_add_months_clamps_the_day(self):
        # Jan 31 + 1 month has no 31st to land on, so it clamps rather than
        # rolling into March.
        self.assertEqual(analytics.add_months(date(2026, 1, 31), 1), date(2026, 2, 28))
        self.assertEqual(analytics.add_months(date(2026, 3, 15), -3), date(2025, 12, 15))
        self.assertEqual(analytics.add_months(date(2026, 12, 1), 1), date(2027, 1, 1))

    def test_iter_buckets_covers_both_endpoints(self):
        days = list(analytics.iter_buckets(date(2026, 7, 1), date(2026, 7, 3), DAY))
        self.assertEqual(days, [date(2026, 7, 1), date(2026, 7, 2), date(2026, 7, 3)])

        months = list(analytics.iter_buckets(date(2026, 1, 15), date(2026, 3, 2), MONTH))
        self.assertEqual(months, [date(2026, 1, 1), date(2026, 2, 1), date(2026, 3, 1)])

    def test_iter_weeks_starts_from_containing_monday(self):
        weeks = list(analytics.iter_buckets(date(2026, 7, 30), date(2026, 8, 10), WEEK))
        self.assertEqual(
            weeks, [date(2026, 7, 27), date(2026, 8, 3), date(2026, 8, 10)],
        )


class ResolveRangeTests(TestCase):
    today = date(2026, 7, 30)

    def test_this_month(self):
        self.assertEqual(
            analytics.resolve_range('month', today=self.today),
            (date(2026, 7, 1), date(2026, 7, 31)),
        )

    def test_last_month(self):
        self.assertEqual(
            analytics.resolve_range('last_month', today=self.today),
            (date(2026, 6, 1), date(2026, 6, 30)),
        )

    def test_last7_includes_today(self):
        start, end = analytics.resolve_range('last7', today=self.today)
        self.assertEqual((start, end), (date(2026, 7, 24), self.today))
        self.assertEqual((end - start).days + 1, 7)

    def test_unknown_preset_falls_back_to_this_month(self):
        # A stale bookmark should still render a usable page.
        self.assertEqual(
            analytics.resolve_range('nonsense', today=self.today),
            (date(2026, 7, 1), date(2026, 7, 31)),
        )

    def test_backwards_custom_range_is_swapped(self):
        self.assertEqual(
            analytics.resolve_range(
                'custom', today=self.today,
                start=date(2026, 7, 20), end=date(2026, 7, 10),
            ),
            (date(2026, 7, 10), date(2026, 7, 20)),
        )

    def test_suggest_period_matches_span(self):
        self.assertEqual(analytics.suggest_period(date(2026, 7, 1), date(2026, 7, 31)), DAY)
        self.assertEqual(analytics.suggest_period(date(2026, 5, 1), date(2026, 7, 31)), WEEK)
        self.assertEqual(analytics.suggest_period(date(2026, 1, 1), date(2026, 12, 31)), MONTH)


class BucketCountTests(TestCase):
    def test_counts_agree_with_actually_iterating(self):
        # The cheap count and the real generator must never disagree, or the
        # clamp would protect against the wrong number.
        spans = [
            (date(2026, 7, 1), date(2026, 7, 1)),
            (date(2026, 7, 1), date(2026, 7, 31)),
            (date(2026, 7, 30), date(2026, 8, 3)),
            (date(2025, 12, 31), date(2026, 1, 1)),
            (date(2024, 2, 1), date(2026, 3, 15)),
        ]
        for start, end in spans:
            for period in (DAY, WEEK, MONTH):
                with self.subTest(start=start, end=end, period=period):
                    self.assertEqual(
                        analytics.bucket_count(start, end, period),
                        len(list(analytics.iter_buckets(start, end, period))),
                    )

    def test_clamp_leaves_a_legible_grouping_alone(self):
        # A year of daily columns is dense but still under the cap, so an
        # explicit choice is honoured rather than second-guessed.
        self.assertEqual(
            analytics.clamp_period(DAY, date(2026, 1, 1), date(2026, 12, 31)), DAY,
        )
        self.assertEqual(
            analytics.clamp_period(WEEK, date(2026, 1, 1), date(2026, 3, 31)), WEEK,
        )

    def test_clamp_steps_down_one_level_at_a_time(self):
        # Five years of days is ~1800 columns; weeks (~260) already fit, so it
        # stops there instead of jumping straight to months.
        start, end = date(2021, 1, 1), date(2026, 1, 1)
        self.assertEqual(analytics.clamp_period(DAY, start, end), WEEK)

    def test_clamp_falls_all_the_way_to_months_when_it_has_to(self):
        start, end = date(1996, 1, 1), date(2026, 1, 1)   # 30 years
        self.assertEqual(analytics.clamp_period(DAY, start, end), MONTH)
        # Months are the coarsest bucket there is, so they are never clamped.
        self.assertEqual(analytics.clamp_period(MONTH, start, end), MONTH)

    def test_clamp_repairs_a_nonsense_period(self):
        self.assertEqual(
            analytics.clamp_period('fortnight', date(2026, 7, 1), date(2026, 7, 5)),
            MONTH,
        )


class AggregationTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.wallet = Wallet.objects.create(name='Cash', opening_balance=Decimal('100000'))
        cls.salary = Category.objects.create(name='Salary', kind=Kind.INCOME)
        cls.bonus = Category.objects.create(name='Bonus', kind=Kind.INCOME)
        cls.food = Category.objects.create(name='Food', kind=Kind.EXPENSE)
        cls.rent = Category.objects.create(name='Rent', kind=Kind.EXPENSE)

    def add(self, day, category, amount):
        return Transaction.objects.create(
            date=day, category=category, wallet=self.wallet,
            amount=Decimal(amount),
        )

    def test_kpi_totals(self):
        self.add(date(2026, 7, 1), self.salary, '8000000')
        self.add(date(2026, 7, 2), self.food, '50000')
        self.add(date(2026, 7, 3), self.rent, '2000000')

        totals = analytics.kpi_totals(Transaction.objects.all())
        self.assertEqual(totals['income'], Decimal('8000000'))
        self.assertEqual(totals['expense'], Decimal('2050000'))
        self.assertEqual(totals['net'], Decimal('5950000'))
        self.assertEqual(totals['count'], 3)

    def test_kpi_totals_on_empty_queryset_returns_zeros(self):
        totals = analytics.kpi_totals(Transaction.objects.none())
        self.assertEqual(totals['income'], Decimal('0'))
        self.assertEqual(totals['expense'], Decimal('0'))
        self.assertEqual(totals['net'], Decimal('0'))

    def test_daily_buckets_include_empty_days(self):
        # The whole point of zero-filling: a gap must stay visible as a gap,
        # not collapse the axis so two busy days sit side by side.
        self.add(date(2026, 7, 1), self.salary, '1000000')
        self.add(date(2026, 7, 3), self.food, '75000')

        series = analytics.bucket_totals(
            Transaction.objects.all(), DAY, date(2026, 7, 1), date(2026, 7, 4),
        )
        self.assertEqual(len(series), 4)
        self.assertEqual([row['bucket'] for row in series], [
            date(2026, 7, 1), date(2026, 7, 2), date(2026, 7, 3), date(2026, 7, 4),
        ])
        self.assertEqual(series[0]['income'], Decimal('1000000'))
        self.assertEqual(series[1]['income'], Decimal('0'))
        self.assertEqual(series[1]['expense'], Decimal('0'))
        self.assertEqual(series[2]['expense'], Decimal('75000'))
        self.assertEqual(series[3]['net'], Decimal('0'))

    def test_daily_bucket_sums_several_transactions(self):
        self.add(date(2026, 7, 5), self.food, '30000')
        self.add(date(2026, 7, 5), self.food, '20000')
        self.add(date(2026, 7, 5), self.salary, '500000')

        series = analytics.bucket_totals(
            Transaction.objects.all(), DAY, date(2026, 7, 5), date(2026, 7, 5),
        )
        self.assertEqual(len(series), 1)
        self.assertEqual(series[0]['expense'], Decimal('50000'))
        self.assertEqual(series[0]['income'], Decimal('500000'))
        self.assertEqual(series[0]['net'], Decimal('450000'))

    def test_weekly_buckets_group_by_monday(self):
        # Mon 27 Jul and Thu 30 Jul are the same week; Mon 3 Aug is the next.
        self.add(date(2026, 7, 27), self.food, '10000')
        self.add(date(2026, 7, 30), self.food, '20000')
        self.add(date(2026, 8, 3), self.food, '40000')

        series = analytics.bucket_totals(
            Transaction.objects.all(), WEEK, date(2026, 7, 27), date(2026, 8, 3),
        )
        self.assertEqual(len(series), 2)
        self.assertEqual(series[0]['bucket'], date(2026, 7, 27))
        self.assertEqual(series[0]['expense'], Decimal('30000'))
        self.assertEqual(series[1]['bucket'], date(2026, 8, 3))
        self.assertEqual(series[1]['expense'], Decimal('40000'))

    def test_weekly_bucket_spanning_a_month_boundary_stays_one_week(self):
        # 30 Jul (Thu) and 1 Aug (Sat) fall in the same Monday-based week, so
        # they must not be split just because the month changed.
        self.add(date(2026, 7, 30), self.food, '10000')
        self.add(date(2026, 8, 1), self.food, '15000')

        series = analytics.bucket_totals(
            Transaction.objects.all(), WEEK, date(2026, 7, 30), date(2026, 8, 1),
        )
        self.assertEqual(len(series), 1)
        self.assertEqual(series[0]['bucket'], date(2026, 7, 27))
        self.assertEqual(series[0]['expense'], Decimal('25000'))

    def test_monthly_buckets(self):
        self.add(date(2026, 5, 31), self.salary, '5000000')
        self.add(date(2026, 6, 1), self.salary, '6000000')
        self.add(date(2026, 6, 30), self.food, '100000')

        series = analytics.bucket_totals(
            Transaction.objects.all(), MONTH, date(2026, 5, 1), date(2026, 7, 31),
        )
        self.assertEqual(len(series), 3)
        self.assertEqual(series[0]['income'], Decimal('5000000'))
        self.assertEqual(series[1]['income'], Decimal('6000000'))
        self.assertEqual(series[1]['expense'], Decimal('100000'))
        # July is empty but still present.
        self.assertEqual(series[2]['bucket'], date(2026, 7, 1))
        self.assertEqual(series[2]['income'], Decimal('0'))

    def test_bucket_totals_match_kpi_totals(self):
        # The chart and the headline figures must not be able to disagree.
        for day, category, amount in [
            (date(2026, 7, 1), self.salary, '8000000'),
            (date(2026, 7, 9), self.bonus, '1500000'),
            (date(2026, 7, 9), self.food, '65000'),
            (date(2026, 7, 20), self.rent, '3000000'),
            (date(2026, 7, 31), self.food, '120000'),
        ]:
            self.add(day, category, amount)

        qs = Transaction.objects.in_range(date(2026, 7, 1), date(2026, 7, 31))
        kpis = analytics.kpi_totals(qs)
        for period in (DAY, WEEK, MONTH):
            with self.subTest(period=period):
                series = analytics.bucket_totals(
                    qs, period, date(2026, 7, 1), date(2026, 7, 31),
                )
                self.assertEqual(
                    sum(row['income'] for row in series), kpis['income'],
                )
                self.assertEqual(
                    sum(row['expense'] for row in series), kpis['expense'],
                )

    def test_range_filter_excludes_outside_dates_but_includes_endpoints(self):
        self.add(date(2026, 6, 30), self.food, '10000')
        self.add(date(2026, 7, 1), self.food, '20000')
        self.add(date(2026, 7, 31), self.food, '30000')
        self.add(date(2026, 8, 1), self.food, '40000')

        qs = Transaction.objects.in_range(date(2026, 7, 1), date(2026, 7, 31))
        self.assertEqual(
            analytics.kpi_totals(qs)['expense'], Decimal('50000'),
        )

    def test_category_totals_ranked_descending_with_shares(self):
        self.add(date(2026, 7, 1), self.food, '250000')
        self.add(date(2026, 7, 2), self.rent, '750000')

        rows = analytics.category_totals(Transaction.objects.all(), Kind.EXPENSE)
        self.assertEqual([row['name'] for row in rows], ['Rent', 'Food'])
        self.assertEqual(rows[0]['total'], Decimal('750000'))
        self.assertAlmostEqual(rows[0]['share'], 75.0)
        self.assertAlmostEqual(rows[1]['share'], 25.0)

    def test_category_totals_folds_tail_into_other_without_losing_money(self):
        # Truncating the tail would make the parts stop summing to the total,
        # so the overflow is folded into one "Other" row instead of dropped.
        for index in range(5):
            category = Category.objects.create(
                name=f'Cat {index}', kind=Kind.EXPENSE,
            )
            self.add(date(2026, 7, 1), category, str(1000 * (index + 1)))

        rows = analytics.category_totals(
            Transaction.objects.all(), Kind.EXPENSE, limit=2,
        )
        self.assertEqual(len(rows), 3)
        self.assertTrue(rows[-1]['name'].startswith('Other'))
        self.assertEqual(
            sum(row['total'] for row in rows), Decimal('15000'),
        )

    def test_category_totals_separates_income_from_expense(self):
        self.add(date(2026, 7, 1), self.salary, '5000000')
        self.add(date(2026, 7, 1), self.food, '50000')

        income = analytics.category_totals(Transaction.objects.all(), Kind.INCOME)
        expense = analytics.category_totals(Transaction.objects.all(), Kind.EXPENSE)
        self.assertEqual([row['name'] for row in income], ['Salary'])
        self.assertEqual([row['name'] for row in expense], ['Food'])


class BudgetStatusTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.wallet = Wallet.objects.create(name='Cash')
        cls.food = Category.objects.create(name='Food', kind=Kind.EXPENSE)
        cls.rent = Category.objects.create(name='Rent', kind=Kind.EXPENSE)

    def add(self, day, category, amount):
        Transaction.objects.create(
            date=day, category=category, wallet=self.wallet, amount=Decimal(amount),
        )

    def test_month_is_normalised_to_the_first(self):
        budget = Budget.objects.create(
            category=self.food, month=date(2026, 7, 23), amount=Decimal('1000000'),
        )
        budget.refresh_from_db()
        self.assertEqual(budget.month, date(2026, 7, 1))

    def test_states_at_thresholds(self):
        Budget.objects.create(
            category=self.food, month=date(2026, 7, 1), amount=Decimal('1000000'),
        )
        self.add(date(2026, 7, 5), self.food, '500000')
        rows = analytics.budget_status(date(2026, 7, 15))
        self.assertEqual(rows[0]['state'], 'good')
        self.assertEqual(rows[0]['spent'], Decimal('500000'))
        self.assertEqual(rows[0]['remaining'], Decimal('500000'))
        self.assertEqual(rows[0]['over_by'], Decimal('0'))

        self.add(date(2026, 7, 6), self.food, '350000')   # 85%
        rows = analytics.budget_status(date(2026, 7, 15))
        self.assertEqual(rows[0]['state'], 'warning')

        self.add(date(2026, 7, 7), self.food, '250000')   # 110%
        rows = analytics.budget_status(date(2026, 7, 15))
        self.assertEqual(rows[0]['state'], 'over')
        self.assertEqual(rows[0]['over_by'], Decimal('100000'))
        # The drawn bar is capped so an overspend cannot paint outside the
        # track, while the reported percentage stays truthful.
        self.assertEqual(rows[0]['bar_percent'], 100.0)
        self.assertGreater(rows[0]['percent'], 100.0)

    def test_only_counts_spending_inside_the_budget_month(self):
        Budget.objects.create(
            category=self.food, month=date(2026, 7, 1), amount=Decimal('1000000'),
        )
        self.add(date(2026, 6, 30), self.food, '900000')
        self.add(date(2026, 7, 1), self.food, '100000')
        self.add(date(2026, 8, 1), self.food, '900000')

        rows = analytics.budget_status(date(2026, 7, 10))
        self.assertEqual(rows[0]['spent'], Decimal('100000'))

    def test_budget_without_spending_reads_zero(self):
        Budget.objects.create(
            category=self.rent, month=date(2026, 7, 1), amount=Decimal('3000000'),
        )
        rows = analytics.budget_status(date(2026, 7, 10))
        self.assertEqual(rows[0]['spent'], Decimal('0'))
        self.assertEqual(rows[0]['state'], 'good')

    def test_no_budgets_returns_empty(self):
        self.assertEqual(analytics.budget_status(date(2026, 7, 10)), [])


class WalletBalanceTests(TestCase):
    def test_balance_is_opening_plus_income_minus_expense(self):
        wallet = Wallet.objects.create(
            name='BCA', opening_balance=Decimal('1000000'),
        )
        salary = Category.objects.create(name='Salary', kind=Kind.INCOME)
        food = Category.objects.create(name='Food', kind=Kind.EXPENSE)

        Transaction.objects.create(
            date=date(2026, 7, 1), category=salary, wallet=wallet,
            amount=Decimal('5000000'),
        )
        Transaction.objects.create(
            date=date(2026, 7, 2), category=food, wallet=wallet,
            amount=Decimal('250000'),
        )

        self.assertEqual(wallet.balance(), Decimal('5750000'))

    def test_balance_of_empty_wallet_is_its_opening_balance(self):
        wallet = Wallet.objects.create(name='Cash', opening_balance=Decimal('50000'))
        self.assertEqual(wallet.balance(), Decimal('50000'))

    def test_wallet_balances_totals_across_wallets(self):
        Wallet.objects.create(name='Cash', opening_balance=Decimal('100000'))
        Wallet.objects.create(name='BCA', opening_balance=Decimal('900000'))
        rows, total = analytics.wallet_balances()
        self.assertEqual(len(rows), 2)
        self.assertEqual(total, Decimal('1000000'))

    def test_archived_wallets_are_excluded_from_balances(self):
        Wallet.objects.create(name='Cash', opening_balance=Decimal('100000'))
        Wallet.objects.create(
            name='Old', opening_balance=Decimal('500000'), is_archived=True,
        )
        rows, total = analytics.wallet_balances()
        self.assertEqual(len(rows), 1)
        self.assertEqual(total, Decimal('100000'))
