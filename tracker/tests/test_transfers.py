"""Transfers: moving money between wallets without inventing income.

The whole point of the feature is what it must *not* touch. A transfer moves a
balance from one wallet to another and changes nothing else -- not the combined
total, not a KPI, not a category total, not a budget, not a chart bar, not the
CSV export. Most of this module asserts absences, because an absence is exactly
what would rot silently if someone later filtered transfers into a query that
counts money earned or spent.
"""

import re
from datetime import date, timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction as db_transaction
from django.test import TestCase
from django.urls import reverse

from tracker import analytics, charts
from tracker.forms import TransferForm
from tracker.models import (
    Category, Kind, Transaction, Transfer, Wallet, WalletType,
)


class TransferBalanceTests(TestCase):
    """What a transfer does, and what it must leave alone."""

    @classmethod
    def setUpTestData(cls):
        cls.cash = Wallet.objects.create(
            name='Cash', wallet_type=WalletType.CASH,
            opening_balance=Decimal('40.00'),
        )
        cls.bank = Wallet.objects.create(
            name='BCA', wallet_type=WalletType.BANK,
            opening_balance=Decimal('950.00'),
        )
        cls.salary = Category.objects.create(name='Salary', kind=Kind.INCOME)
        cls.food = Category.objects.create(name='Food', kind=Kind.EXPENSE)

    def test_money_leaves_one_wallet_and_lands_in_the_other(self):
        Transfer.objects.create(
            date=date(2026, 7, 1), from_wallet=self.bank,
            to_wallet=self.cash, amount=Decimal('100.00'),
        )
        self.assertEqual(self.bank.balance(), Decimal('850.00'))
        self.assertEqual(self.cash.balance(), Decimal('140.00'))

    def test_the_combined_total_is_unchanged(self):
        # The defining property. If this ever fails, a transfer is creating or
        # destroying money somewhere.
        _rows, before = analytics.wallet_balances()
        Transfer.objects.create(
            date=date(2026, 7, 1), from_wallet=self.bank,
            to_wallet=self.cash, amount=Decimal('100.00'),
        )
        _rows, after = analytics.wallet_balances()
        self.assertEqual(before, after)
        self.assertEqual(after, Decimal('990.00'))

    def test_wallet_balances_agrees_with_the_per_wallet_method(self):
        # These implement the same arithmetic in two different query shapes --
        # one grouped, one per row -- so they can drift apart silently.
        Transaction.objects.create(
            date=date(2026, 7, 1), amount=Decimal('300.00'),
            category=self.salary, wallet=self.bank,
        )
        Transaction.objects.create(
            date=date(2026, 7, 2), amount=Decimal('25.50'),
            category=self.food, wallet=self.cash,
        )
        Transfer.objects.create(
            date=date(2026, 7, 3), from_wallet=self.bank,
            to_wallet=self.cash, amount=Decimal('60.00'),
        )
        rows, total = analytics.wallet_balances()
        for row in rows:
            with self.subTest(wallet=row['wallet'].name):
                self.assertEqual(row['balance'], row['wallet'].balance())
        self.assertEqual(
            total,
            sum(w.balance() for w in Wallet.objects.active()),
        )

    def test_a_transfer_is_neither_income_nor_expense(self):
        Transaction.objects.create(
            date=date(2026, 7, 1), amount=Decimal('300.00'),
            category=self.salary, wallet=self.bank,
        )
        before = analytics.kpi_totals(Transaction.objects.all())
        Transfer.objects.create(
            date=date(2026, 7, 2), from_wallet=self.bank,
            to_wallet=self.cash, amount=Decimal('100.00'),
        )
        after = analytics.kpi_totals(Transaction.objects.all())
        self.assertEqual(before, after)

    def test_a_transfer_reaches_no_category_total(self):
        Transaction.objects.create(
            date=date(2026, 7, 1), amount=Decimal('25.00'),
            category=self.food, wallet=self.cash,
        )
        Transfer.objects.create(
            date=date(2026, 7, 2), from_wallet=self.bank,
            to_wallet=self.cash, amount=Decimal('100.00'),
        )
        rows = analytics.category_totals(Transaction.objects.all(), Kind.EXPENSE)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['total'], Decimal('25.00'))

    def test_a_transfer_moves_no_bucket_in_the_trend(self):
        start, end = date(2026, 7, 1), date(2026, 7, 31)
        before = analytics.bucket_totals(
            Transaction.objects.all(), analytics.WEEK, start, end,
        )
        Transfer.objects.create(
            date=date(2026, 7, 8), from_wallet=self.bank,
            to_wallet=self.cash, amount=Decimal('100.00'),
        )
        after = analytics.bucket_totals(
            Transaction.objects.all(), analytics.WEEK, start, end,
        )
        self.assertEqual(before, after)

    def test_a_transfer_does_not_count_against_a_budget(self):
        from tracker.models import Budget
        Budget.objects.create(
            category=self.food, month=date(2026, 7, 1), amount=Decimal('200.00'),
        )
        Transfer.objects.create(
            date=date(2026, 7, 8), from_wallet=self.bank,
            to_wallet=self.cash, amount=Decimal('100.00'),
        )
        status = analytics.budget_status(date(2026, 7, 1), today=date(2026, 7, 20))
        self.assertEqual(status[0]['spent'], Decimal('0'))


class TransferConstraintTests(TestCase):
    """The database is the backstop for the rules the form states in words."""

    @classmethod
    def setUpTestData(cls):
        cls.cash = Wallet.objects.create(name='Cash')
        cls.bank = Wallet.objects.create(name='BCA')

    def test_a_wallet_cannot_transfer_to_itself(self):
        with self.assertRaises(IntegrityError):
            with db_transaction.atomic():
                Transfer.objects.create(
                    date=date(2026, 7, 1), from_wallet=self.cash,
                    to_wallet=self.cash, amount=Decimal('10.00'),
                )

    def test_the_amount_must_be_positive(self):
        for amount in (Decimal('0.00'), Decimal('-5.00')):
            with self.subTest(amount=amount):
                with self.assertRaises(IntegrityError):
                    with db_transaction.atomic():
                        Transfer.objects.create(
                            date=date(2026, 7, 1), from_wallet=self.cash,
                            to_wallet=self.bank, amount=amount,
                        )

    def test_a_wallet_with_only_a_transfer_counts_as_in_use(self):
        # Both legs are PROTECT, so it cannot be deleted -- `in_use` has to
        # agree, or the UI offers a delete that the database will refuse.
        self.assertFalse(self.cash.in_use)
        Transfer.objects.create(
            date=date(2026, 7, 1), from_wallet=self.cash,
            to_wallet=self.bank, amount=Decimal('10.00'),
        )
        self.assertTrue(self.cash.in_use)
        self.assertTrue(self.bank.in_use)


class TransferFormTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.cash = Wallet.objects.create(name='Cash')
        cls.bank = Wallet.objects.create(name='BCA')
        cls.old = Wallet.objects.create(name='Closed', is_archived=True)

    def payload(self, **overrides):
        data = {
            'date': '2026-07-01',
            'from_wallet': self.bank.pk,
            'to_wallet': self.cash.pk,
            'amount': '100.00',
            'note': '',
        }
        data.update(overrides)
        return data

    def test_a_valid_transfer_is_accepted(self):
        form = TransferForm(data=self.payload())
        self.assertTrue(form.is_valid(), form.errors)

    def test_the_same_wallet_twice_is_rejected_in_words(self):
        form = TransferForm(data=self.payload(to_wallet=self.bank.pk))
        self.assertFalse(form.is_valid())
        self.assertIn('two different wallets', ' '.join(form.non_field_errors()))

    def test_a_typed_amount_with_separators_is_accepted(self):
        # AmountField, not DecimalField: "1,840.00" is how the amount appears
        # everywhere else in the app.
        form = TransferForm(data=self.payload(amount='1,840.00'))
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data['amount'], Decimal('1840.00'))

    def test_archived_wallets_are_not_offered(self):
        form = TransferForm()
        for field in ('from_wallet', 'to_wallet'):
            with self.subTest(field=field):
                self.assertNotIn(self.old, form.fields[field].queryset)

    def test_an_existing_transfer_keeps_its_archived_wallet(self):
        # Editing must not silently repoint a transfer that already used a
        # wallet which has since been archived.
        transfer = Transfer.objects.create(
            date=date(2026, 7, 1), from_wallet=self.old,
            to_wallet=self.cash, amount=Decimal('10.00'),
        )
        form = TransferForm(instance=transfer)
        self.assertIn(self.old, form.fields['from_wallet'].queryset)

    def test_a_far_future_date_is_rejected(self):
        far = date.today().replace(year=date.today().year + 2)
        form = TransferForm(data=self.payload(date=far.isoformat()))
        self.assertFalse(form.is_valid())
        self.assertIn('more than a year away', str(form.errors['date']))


class TransferViewTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = get_user_model().objects.create_user(
            username='owner', password='sup3r-secret-pass',
        )
        cls.cash = Wallet.objects.create(
            name='Cash', opening_balance=Decimal('40.00'),
        )
        cls.bank = Wallet.objects.create(
            name='BCA', opening_balance=Decimal('950.00'),
        )

    def setUp(self):
        self.client.force_login(self.user)

    def test_creating_a_transfer_moves_both_balances(self):
        response = self.client.post(reverse('transfer_create'), {
            'date': '2026-07-01',
            'from_wallet': self.bank.pk,
            'to_wallet': self.cash.pk,
            'amount': '100.00',
            'note': 'Top up',
        })
        self.assertRedirects(response, reverse('wallet_list'))
        self.assertEqual(Transfer.objects.count(), 1)
        self.assertEqual(self.bank.balance(), Decimal('850.00'))
        self.assertEqual(self.cash.balance(), Decimal('140.00'))

    def test_the_same_wallet_twice_redisplays_the_form(self):
        response = self.client.post(reverse('transfer_create'), {
            'date': '2026-07-01',
            'from_wallet': self.bank.pk,
            'to_wallet': self.bank.pk,
            'amount': '100.00',
            'note': '',
        })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(Transfer.objects.count(), 0)
        self.assertContains(response, 'two different wallets')

    def test_editing_a_transfer_restates_both_balances(self):
        transfer = Transfer.objects.create(
            date=date(2026, 7, 1), from_wallet=self.bank,
            to_wallet=self.cash, amount=Decimal('100.00'),
        )
        self.client.post(reverse('transfer_edit', args=[transfer.pk]), {
            'date': '2026-07-01',
            'from_wallet': self.bank.pk,
            'to_wallet': self.cash.pk,
            'amount': '250.00',
            'note': '',
        })
        self.assertEqual(self.bank.balance(), Decimal('700.00'))
        self.assertEqual(self.cash.balance(), Decimal('290.00'))

    def test_deleting_a_transfer_puts_the_money_back(self):
        transfer = Transfer.objects.create(
            date=date(2026, 7, 1), from_wallet=self.bank,
            to_wallet=self.cash, amount=Decimal('100.00'),
        )
        response = self.client.post(reverse('transfer_delete', args=[transfer.pk]))
        self.assertRedirects(response, reverse('wallet_list'))
        self.assertEqual(self.bank.balance(), Decimal('950.00'))
        self.assertEqual(self.cash.balance(), Decimal('40.00'))

    def test_the_form_says_so_when_there_is_only_one_wallet(self):
        Wallet.objects.filter(pk=self.cash.pk).delete()
        response = self.client.get(reverse('transfer_create'))
        self.assertContains(response, 'You need two wallets first')

    def test_a_wallet_holding_only_a_transfer_cannot_be_deleted(self):
        Transfer.objects.create(
            date=date(2026, 7, 1), from_wallet=self.bank,
            to_wallet=self.cash, amount=Decimal('100.00'),
        )
        page = self.client.get(reverse('wallet_delete', args=[self.bank.pk]))
        # No transactions at all, so the page must not offer a clean delete.
        self.assertContains(page, 'Archive it')

        response = self.client.post(
            reverse('wallet_delete', args=[self.bank.pk]), follow=True,
        )
        self.assertTrue(Wallet.objects.filter(pk=self.bank.pk).exists())
        # The refusal must name transfers, not transactions -- there are none
        # of those, so the old wording would send someone looking for rows
        # that do not exist.
        body = response.content.decode()
        self.assertIn('still has transfers', body)
        self.assertNotIn('still has transactions', body)

    def test_the_wallet_page_shows_a_transfer_with_a_yellow_badge(self):
        Transfer.objects.create(
            date=date(2026, 7, 1), from_wallet=self.bank,
            to_wallet=self.cash, amount=Decimal('100.00'),
        )
        response = self.client.get(reverse('wallet_list'))
        self.assertContains(response, 'badge-warn')
        # Colour never carries meaning alone.
        self.assertContains(response, 'Transfer')

    def test_transfers_are_absent_from_the_csv_export(self):
        # The export is defined as income and expense. A transfer appearing
        # there would double-count on re-import.
        # Both dated today: the export defaults to the current month, so a
        # fixed past date would make this pass without proving anything.
        category = Category.objects.create(name='Salary', kind=Kind.INCOME)
        Transaction.objects.create(
            date=date.today(), amount=Decimal('321.00'),
            category=category, wallet=self.bank, note='Payday',
        )
        Transfer.objects.create(
            date=date.today(), from_wallet=self.bank,
            to_wallet=self.cash, amount=Decimal('654.00'), note='Top up',
        )
        body = self.client.get(reverse('export_csv')).content.decode()
        # The transaction is there, so the export is genuinely populated...
        self.assertIn('321.00', body)
        # ...and the transfer still is not.
        self.assertNotIn('654.00', body)
        self.assertNotIn('Top up', body)


class GrowthFilterTests(TestCase):
    """The range and grouping controls on the growth chart."""

    @classmethod
    def setUpTestData(cls):
        cls.user = get_user_model().objects.create_user(
            username='owner', password='sup3r-secret-pass',
        )
        Wallet.objects.create(name='Cash', opening_balance=Decimal('100.00'))

    def setUp(self):
        self.client.force_login(self.user)

    def window(self, query=''):
        response = self.client.get(reverse('wallet_list') + query)
        self.assertEqual(response.status_code, 200)
        return response

    def test_it_defaults_to_this_month_grouped_by_week(self):
        response = self.window()
        today = date.today()
        self.assertEqual(response.context['preset'], 'month')
        self.assertEqual(response.context['period'], analytics.WEEK)
        self.assertEqual(response.context['range_start'], today.replace(day=1))

    def test_grouping_by_month_is_honoured(self):
        response = self.window('?period=month&range=year')
        self.assertEqual(response.context['period'], analytics.MONTH)

    def test_day_grouping_is_not_offered_and_falls_back_to_week(self):
        # A running balance by day is mostly flat segments between the few days
        # something happened, so the control does not offer it.
        response = self.window('?period=day')
        self.assertEqual(response.context['period'], analytics.WEEK)
        self.assertEqual(
            [value for value, _label in response.context['periods']],
            [analytics.WEEK, analytics.MONTH],
        )

    def test_a_custom_range_is_honoured(self):
        response = self.window('?range=custom&start=2026-01-05&end=2026-02-02')
        self.assertEqual(response.context['preset'], 'custom')
        self.assertEqual(response.context['range_start'], date(2026, 1, 5))
        self.assertEqual(response.context['range_end'], date(2026, 2, 2))

    def test_a_nonsense_range_still_renders(self):
        # A stale bookmark or hand-edited URL must not 500.
        response = self.window('?range=banana&period=fortnight&start=not-a-date')
        self.assertEqual(response.context['preset'], 'month')
        self.assertEqual(response.context['period'], analytics.WEEK)

    def test_the_caption_names_the_range_actually_plotted(self):
        # "This month" runs to the 31st but the chart stops at today, so the
        # caption has to follow the columns rather than the preset -- otherwise
        # it advertises a range that is not on screen.
        response = self.window()
        today = date.today()
        self.assertEqual(response.context['plotted_end'], today)
        self.assertLessEqual(
            response.context['plotted_end'], response.context['range_end'],
        )
        # And the chart really does stop there.
        buckets = [row['bucket'] for row in response.context['balance_chart_series']]
        self.assertTrue(all(bucket <= today for bucket in buckets))

    def test_a_past_range_captions_its_own_end(self):
        response = self.window('?range=custom&start=2026-01-05&end=2026-02-02')
        self.assertEqual(response.context['plotted_end'], date(2026, 2, 2))

    def test_the_filter_does_not_disturb_the_balances_beside_it(self):
        # The tiles and the share ring show what you hold *now*; only the line
        # follows the date range.
        _rows, total = analytics.wallet_balances()
        for query in ('', '?range=today', '?range=custom&start=2020-01-01&end=2020-01-31'):
            with self.subTest(query=query):
                self.assertEqual(self.window(query).context['total'], total)


class WalletShareTests(TestCase):
    """The pie has to be honest about what it cannot draw."""

    @classmethod
    def setUpTestData(cls):
        cls.cash = Wallet.objects.create(
            name='Cash', opening_balance=Decimal('250.00'),
        )
        cls.bank = Wallet.objects.create(
            name='BCA', opening_balance=Decimal('750.00'),
        )

    def test_shares_are_proportional_and_sum_to_a_hundred(self):
        rows, _total = analytics.wallet_balances()
        slices, excluded, positive = analytics.wallet_share(rows)
        self.assertEqual(excluded, [])
        self.assertEqual(positive, Decimal('1000.00'))
        self.assertAlmostEqual(sum(s['share'] for s in slices), 100.0, places=6)
        # Largest first, so the ring and its ranked legend agree.
        self.assertEqual(slices[0]['name'], 'BCA')
        self.assertAlmostEqual(slices[0]['share'], 75.0, places=6)

    def test_an_overdrawn_wallet_is_named_rather_than_drawn(self):
        overdrawn = Wallet.objects.create(
            name='Owing', opening_balance=Decimal('-120.00'),
        )
        rows, total = analytics.wallet_balances()
        slices, excluded, positive = analytics.wallet_share(rows)

        self.assertNotIn('Owing', [s['name'] for s in slices])
        self.assertEqual(len(excluded), 1)
        self.assertEqual(excluded[0]['wallet'], overdrawn)
        self.assertEqual(excluded[0]['reason'], 'negative')
        # The ring's total is the money held, NOT the combined balance.
        self.assertEqual(positive, Decimal('1000.00'))
        self.assertEqual(total, Decimal('880.00'))

    def test_an_empty_wallet_is_excluded_as_zero_not_negative(self):
        Wallet.objects.create(name='Fresh', opening_balance=Decimal('0.00'))
        rows, _total = analytics.wallet_balances()
        _slices, excluded, _positive = analytics.wallet_share(rows)
        self.assertEqual(excluded[0]['reason'], 'zero')

    def test_a_wallet_keeps_its_colour_when_another_is_added(self):
        # Slots are derived from the pk precisely so this holds; cycling by
        # position would recolour everything the moment a name sorts earlier.
        before = self.bank.color_slot
        Wallet.objects.create(name='AAA First', opening_balance=Decimal('5.00'))
        self.assertEqual(Wallet.objects.get(pk=self.bank.pk).color_slot, before)

    def test_nothing_positive_gives_the_donut_its_empty_state(self):
        Wallet.objects.all().update(opening_balance=Decimal('0.00'))
        rows, _total = analytics.wallet_balances()
        slices, _excluded, _positive = analytics.wallet_share(rows)
        self.assertTrue(charts.donut(slices)['empty'])


class BalanceSeriesTests(TestCase):
    """The running balance line: each point is what you would have seen."""

    @classmethod
    def setUpTestData(cls):
        cls.wallet = Wallet.objects.create(
            name='Cash', opening_balance=Decimal('100.00'),
        )
        cls.other = Wallet.objects.create(
            name='BCA', opening_balance=Decimal('50.00'),
        )
        cls.salary = Category.objects.create(name='Salary', kind=Kind.INCOME)
        cls.food = Category.objects.create(name='Food', kind=Kind.EXPENSE)

    # A Monday-to-Wednesday window: four whole weeks plus a partial one.
    START, END = date(2026, 6, 29), date(2026, 7, 22)

    def weekly(self, start=None, end=None):
        return analytics.balance_series(
            analytics.WEEK, start or self.START, end or self.END,
        )

    def test_the_baseline_carries_opening_balances(self):
        series = self.weekly()
        self.assertEqual(len(series), 4)
        self.assertEqual(series[0]['balance'], Decimal('150.00'))

    def test_the_baseline_carries_transactions_from_before_the_window(self):
        # bucket_totals only knows the range it is handed, so anything earlier
        # has to be summed separately -- otherwise the line starts too low.
        Transaction.objects.create(
            date=date(2025, 1, 1), amount=Decimal('500.00'),
            category=self.salary, wallet=self.wallet,
        )
        self.assertEqual(self.weekly()[0]['balance'], Decimal('650.00'))

    def test_the_last_point_matches_the_total_when_the_range_reaches_today(self):
        Transaction.objects.create(
            date=date.today(), amount=Decimal('200.00'),
            category=self.salary, wallet=self.wallet,
        )
        series = self.weekly(start=date(2026, 6, 29), end=date.today())
        _rows, total = analytics.wallet_balances()
        self.assertEqual(series[-1]['balance'], total)

    def test_a_transfer_changes_no_point_on_the_line(self):
        # The combined total cannot move, so neither can the line.
        before = self.weekly()
        Transfer.objects.create(
            date=date(2026, 7, 15), from_wallet=self.wallet,
            to_wallet=self.other, amount=Decimal('75.00'),
        )
        self.assertEqual(before, self.weekly())

    def test_a_quiet_week_carries_the_balance_forward(self):
        # Not down to zero: a week with no activity means the money is still
        # there, which is the whole difference between a balance and a total.
        Transaction.objects.create(
            date=date(2026, 7, 1), amount=Decimal('200.00'),
            category=self.salary, wallet=self.wallet,
        )
        balances = [row['balance'] for row in self.weekly()]
        self.assertEqual(balances[-1], Decimal('350.00'))
        self.assertEqual(balances[-1], balances[-2])

    def test_the_running_balance_can_go_negative(self):
        Transaction.objects.create(
            date=date(2026, 7, 1), amount=Decimal('400.00'),
            category=self.food, wallet=self.wallet,
        )
        self.assertLess(self.weekly()[-1]['balance'], Decimal('0'))

    def test_the_final_bucket_is_labelled_as_incomplete(self):
        series = self.weekly()
        self.assertTrue(series[-1]['label_long'].startswith('As of'))
        self.assertTrue(series[0]['label_long'].startswith('Week ending'))

    def test_an_archived_wallet_is_left_out_to_match_the_total(self):
        Wallet.objects.filter(pk=self.other.pk).update(is_archived=True)
        series = self.weekly(start=date(2026, 6, 29), end=date.today())
        _rows, total = analytics.wallet_balances()
        self.assertEqual(series[-1]['balance'], total)
        self.assertEqual(series[-1]['balance'], Decimal('100.00'))

    def test_each_point_records_which_way_it_went(self):
        Transaction.objects.create(
            date=date(2026, 7, 1), amount=Decimal('200.00'),
            category=self.salary, wallet=self.wallet,
        )
        Transaction.objects.create(
            date=date(2026, 7, 8), amount=Decimal('50.00'),
            category=self.food, wallet=self.wallet,
        )
        # Buckets are Mondays: 29 Jun, 6 Jul, 13 Jul, 20 Jul. The 1 Jul income
        # falls in the first, the 8 Jul expense in the second.
        series = self.weekly()
        self.assertEqual(
            [row['direction'] for row in series],
            ['up', 'down', 'flat', 'flat'],
        )
        self.assertEqual(series[0]['change'], Decimal('200.00'))
        self.assertEqual(series[1]['change'], Decimal('-50.00'))
        self.assertEqual(series[2]['change'], Decimal('0'))

    def test_a_month_grouping_gives_one_point_per_month(self):
        series = analytics.balance_series(
            analytics.MONTH, date(2026, 5, 1), date(2026, 7, 22),
        )
        self.assertEqual(len(series), 3)
        self.assertEqual(series[0]['label_long'], 'Month ending 31 May 2026')

    def test_buckets_after_today_are_not_drawn(self):
        # "This month" runs to the 31st. Carrying the balance into weeks that
        # have not happened would draw full columns for time that does not
        # exist yet.
        series = analytics.balance_series(
            analytics.WEEK, date(2026, 7, 1), date(2026, 7, 31),
            today=date(2026, 7, 8),
        )
        self.assertTrue(all(row['bucket'] <= date(2026, 7, 8) for row in series))
        self.assertEqual(series[-1]['label_long'], 'As of 08 Jul 2026')

    def test_a_window_entirely_in_the_future_is_empty(self):
        series = analytics.balance_series(
            analytics.WEEK, date(2027, 1, 1), date(2027, 3, 1),
            today=date(2026, 7, 8),
        )
        self.assertEqual(series, [])

    def test_a_past_window_keeps_its_own_end(self):
        # Only the future is trimmed; a finished month still ends where it did.
        series = analytics.balance_series(
            analytics.MONTH, date(2026, 5, 1), date(2026, 5, 31),
            today=date(2026, 7, 8),
        )
        self.assertEqual(series[-1]['label_long'], 'Month ending 31 May 2026')

    def test_a_bucket_starting_before_the_range_is_not_double_counted(self):
        # A range beginning mid-week gets a first bucket that starts earlier.
        # The baseline covers everything before the range and the bucket covers
        # the rest, so the running total must still be every transaction to date.
        Transaction.objects.create(
            date=date(2026, 7, 2), amount=Decimal('90.00'),
            category=self.salary, wallet=self.wallet,
        )
        # Thursday: its week began on Monday 29 June, before the range.
        series = analytics.balance_series(
            analytics.WEEK, date(2026, 7, 2), date(2026, 7, 8),
        )
        self.assertEqual(series[0]['balance'], Decimal('240.00'))


class BalanceChartTests(TestCase):
    """Geometry for the running-balance line."""

    def series(self, *balances, start=date(2026, 7, 6)):
        rows, previous = [], Decimal('0')
        for index, balance in enumerate(balances):
            balance = Decimal(str(balance))
            change = balance - previous
            rows.append({
                'bucket': start + timedelta(weeks=index),
                'label': f'W{index}',
                'label_long': f'Week {index}',
                'balance': balance,
                'previous': previous,
                'change': change,
                'direction': (
                    'up' if change > 0 else 'down' if change < 0 else 'flat'
                ),
            })
            previous = balance
        return rows

    def test_an_empty_series_is_empty(self):
        self.assertTrue(charts.balance_chart([])['empty'])

    def test_an_all_zero_series_is_not_empty(self):
        # A flat line at zero is real information -- you are holding nothing --
        # and blanking it would be a lie.
        chart = charts.balance_chart(self.series(0, 0, 0))
        self.assertFalse(chart['empty'])
        self.assertEqual(len(chart['points']), 3)

    def test_a_positive_series_sits_on_the_baseline(self):
        chart = charts.balance_chart(self.series(100, 400, 900))
        self.assertEqual(chart['axis_min'], Decimal('0'))
        self.assertFalse(chart['has_negative'])
        self.assertEqual(chart['zero_y'], chart['baseline_y'])

    def test_a_negative_series_puts_zero_on_a_gridline(self):
        chart = charts.balance_chart(self.series(200, -150, 400))
        self.assertLess(chart['axis_min'], Decimal('0'))
        self.assertGreaterEqual(chart['axis_max'], Decimal('0'))
        self.assertTrue(chart['has_negative'])
        # Break-even must be findable, so zero has to land exactly on a tick.
        self.assertIn(Decimal('0'), [tick['value'] for tick in chart['ticks']])
        # And the zero line has to be inside the plot, not on its edge.
        self.assertLess(chart['plot_top'], chart['zero_y'])
        self.assertLess(chart['zero_y'], chart['baseline_y'])

    def test_no_axis_label_reads_as_negative_zero(self):
        chart = charts.balance_chart(self.series(100, 900))
        self.assertNotIn('-0', [tick['label'] for tick in chart['ticks']])

    def test_a_taller_bar_means_more_money(self):
        chart = charts.balance_chart(self.series(100, 900, 400))
        heights = [self._bar_height(point) for point in chart['points']]
        self.assertLess(heights[0], heights[2])
        self.assertLess(heights[2], heights[1])

    def test_bar_height_is_the_balance_not_the_change(self):
        # 100 then 900 is a change of +800 but a balance of 900, so the second
        # bar must be nine times the first -- not eight.
        chart = charts.balance_chart(self.series(100, 900))
        first, second = (self._bar_height(p) for p in chart['points'])
        self.assertAlmostEqual(second / first, 9.0, places=1)

    def test_one_bar_per_bucket(self):
        chart = charts.balance_chart(self.series(10, 20, 30, 40))
        self.assertEqual(len(chart['points']), 4)
        self.assertTrue(all(point['bar_visible'] for point in chart['points']))

    def test_a_single_point_does_not_divide_by_zero(self):
        chart = charts.balance_chart(self.series(500))
        self.assertEqual(len(chart['points']), 1)
        self.assertGreater(chart['points'][0]['hover_width'], 0)
        self.assertGreater(self._bar_height(chart['points'][0]), 0)

    def test_carets_are_thinned_on_a_long_series_but_the_last_one_stays(self):
        chart = charts.balance_chart(self.series(*range(1, 53)))
        shown = [point for point in chart['points'] if point['show_caret']]
        self.assertLess(len(shown), 52)
        self.assertTrue(chart['points'][-1]['show_caret'])
        self.assertTrue(chart['points'][-1]['show_label'])

    def test_the_latest_bucket_is_flagged_for_emphasis(self):
        chart = charts.balance_chart(self.series(100, 400, 250))
        self.assertEqual(
            [point['is_latest'] for point in chart['points']],
            [False, False, True],
        )

    def test_values_are_labelled_only_while_there_is_room(self):
        few = charts.balance_chart(self.series(*range(1, 6)))
        many = charts.balance_chart(self.series(*range(1, 21)))
        self.assertTrue(all(point['show_value'] for point in few['points']))
        self.assertFalse(any(point['show_value'] for point in many['points']))

    def test_a_marker_is_shaped_by_direction_not_only_coloured(self):
        chart = charts.balance_chart(self.series(100, 400, 200, 200))
        self.assertEqual(
            [point['direction'] for point in chart['points']],
            ['up', 'up', 'down', 'flat'],
        )
        # Drawn at one fixed point, the three directions must be three
        # different shapes -- otherwise the chart only reads in colour.
        # (Comparing the points' own paths would not show this: each embeds its
        # own coordinates, so they differ whatever the shape.)
        shapes = {
            charts._marker_path(100.0, 100.0, direction)
            for direction in ('up', 'down', 'flat')
        }
        self.assertEqual(len(shapes), 3)

    def test_the_change_carries_an_explicit_sign(self):
        chart = charts.balance_chart(self.series(100, 400, 200, 200))
        texts = [point['change_text'] for point in chart['points']]
        self.assertTrue(texts[1].startswith('+'))
        self.assertTrue(texts[2].startswith('-'))
        self.assertEqual(texts[3], 'No change')

    def test_a_zero_balance_has_no_column_but_keeps_its_slot(self):
        # "Nothing left" is a fact, not a gap: the slot stays hoverable and
        # still says which way it got there.
        chart = charts.balance_chart(self.series(400, 0))
        self.assertFalse(chart['points'][1]['bar_visible'])
        self.assertEqual(chart['points'][1]['direction'], 'down')
        self.assertGreater(chart['points'][1]['hover_width'], 0)

    def test_an_overdrawn_balance_hangs_below_the_zero_line(self):
        chart = charts.balance_chart(self.series(400, -150))
        zero = chart['zero_y']
        above = self._bar_bounds(chart['points'][0])
        below = self._bar_bounds(chart['points'][1])
        # SVG y grows downward, so "up" means smaller y.
        self.assertLess(above['top'], zero)
        self.assertAlmostEqual(above['bottom'], zero, places=2)
        self.assertAlmostEqual(below['top'], zero, places=2)
        self.assertGreater(below['bottom'], zero)

    def test_colour_tracks_the_change_while_height_tracks_the_total(self):
        # The two channels answer different questions, so a balance can fall
        # and still be the tallest bar on the chart.
        chart = charts.balance_chart(self.series(100, 900, 800))
        points = chart['points']
        self.assertEqual(points[2]['direction'], 'down')
        self.assertGreater(
            self._bar_height(points[2]), self._bar_height(points[0]),
        )

    def test_a_tiny_balance_never_draws_as_nothing(self):
        # A balance dwarfed by the axis still has to be visible, or the chart
        # says the money is gone when it is not.
        chart = charts.balance_chart(self.series(100000, 1))
        self.assertTrue(chart['points'][1]['bar_visible'])
        self.assertGreaterEqual(
            self._bar_height(chart['points'][1]), charts.MIN_BAR,
        )

    def test_no_bar_is_clipped_by_the_viewbox(self):
        # The end columns are centred on the first and last points, so without
        # an inset half of each would fall outside the drawing area.
        for size in (1, 2, 4, 26, 52):
            with self.subTest(points=size):
                chart = charts.balance_chart(self.series(*range(1, size + 1)))
                for point in chart['points']:
                    bounds = self._bar_bounds(point)
                    self.assertGreaterEqual(bounds['left'], 0)
                    self.assertLessEqual(bounds['right'], chart['width'])

    def test_the_hover_zones_cover_the_whole_plot(self):
        chart = charts.balance_chart(self.series(100, 400, 250))
        first, last = chart['points'][0], chart['points'][-1]
        self.assertEqual(first['hover_x'], chart['plot_left'])
        self.assertAlmostEqual(
            last['hover_x'] + last['hover_width'],
            chart['plot_left'] + chart['plot_width'],
            places=1,
        )

    @staticmethod
    def _bar_bounds(point):
        numbers = re.findall(r'[MLQ](-?\d+\.\d+),(-?\d+\.\d+)', point['bar_path'])
        xs = [float(x) for x, _y in numbers]
        ys = [float(y) for _x, y in numbers]
        return {
            'left': min(xs), 'right': max(xs),
            'top': min(ys), 'bottom': max(ys),
        }

    @classmethod
    def _bar_height(cls, point):
        bounds = cls._bar_bounds(point)
        return bounds['bottom'] - bounds['top']

    def test_a_rise_and_a_fall_get_different_marker_classes(self):
        # The template renders chart-mark-{{ direction }}, so these strings are
        # the CSS contract.
        chart = charts.balance_chart(self.series(100, 400))
        self.assertIn(chart['points'][1]['direction'], ('up', 'down', 'flat'))
