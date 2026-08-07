"""View behaviour: authentication, filtering, CRUD, and the CSV round trip."""

import io
import re
from datetime import date
from decimal import Decimal
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from tracker import rates
from tracker.models import (
    Budget, Category, ExchangeRate, Kind, Transaction, Wallet, WalletType,
)


class LoginRequiredTests(TestCase):
    """Every page must be behind the login, including ones added later."""

    def test_all_views_redirect_anonymous_users(self):
        for name in (
            'dashboard', 'transaction_list', 'transaction_create',
            'category_list', 'category_create', 'wallet_list', 'wallet_create',
            'transfer_create', 'budget_list', 'export_csv', 'import_csv',
        ):
            with self.subTest(view=name):
                response = self.client.get(reverse(name))
                self.assertEqual(response.status_code, 302)
                self.assertIn(reverse('login'), response['Location'])

    def test_post_only_views_redirect_anonymous_users_too(self):
        # These take POST, so the GET loop above would report 405 and hide
        # whether they are actually behind the login.
        for name in ('rate_refresh', 'rate_override', 'receipt_scan'):
            with self.subTest(view=name):
                response = self.client.post(reverse(name))
                self.assertEqual(response.status_code, 302)
                self.assertIn(reverse('login'), response['Location'])

    def test_login_page_itself_is_reachable(self):
        self.assertEqual(self.client.get(reverse('login')).status_code, 200)


class AuthenticatedTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = get_user_model().objects.create_user(
            username='owner', password='sup3r-secret-pass',
        )
        cls.wallet = Wallet.objects.create(
            name='Cash', wallet_type=WalletType.CASH,
            opening_balance=Decimal('200000'),
        )
        cls.bank = Wallet.objects.create(name='BCA', wallet_type=WalletType.BANK)
        cls.salary = Category.objects.create(name='Salary', kind=Kind.INCOME)
        cls.food = Category.objects.create(name='Food', kind=Kind.EXPENSE)
        cls.rent = Category.objects.create(name='Rent', kind=Kind.EXPENSE)

    def setUp(self):
        self.client.force_login(self.user)

    def add(self, day, category, amount, wallet=None, note=''):
        return Transaction.objects.create(
            date=day, category=category, wallet=wallet or self.wallet,
            amount=Decimal(amount), note=note,
        )


class DashboardTests(AuthenticatedTestCase):
    def test_renders_when_there_is_no_data_at_all(self):
        # A brand-new install must not 500 on an empty database.
        Transaction.objects.all().delete()
        response = self.client.get(reverse('dashboard'))
        self.assertEqual(response.status_code, 200)

    def test_shows_totals_for_the_selected_range(self):
        self.add(date(2026, 7, 10), self.salary, '9000000')
        self.add(date(2026, 7, 11), self.food, '150000')

        response = self.client.get(reverse('dashboard'), {
            'range': 'custom', 'start': '2026-07-01', 'end': '2026-07-31',
        })
        self.assertEqual(response.status_code, 200)
        kpis = response.context['kpis']
        self.assertEqual(kpis['income'], Decimal('9000000'))
        self.assertEqual(kpis['expense'], Decimal('150000'))
        self.assertEqual(kpis['net'], Decimal('8850000'))

    def test_period_switch_changes_bucket_count_but_not_totals(self):
        # The whole grouping feature: the same money, regrouped.
        for day in (1, 8, 15, 22):
            self.add(date(2026, 7, day), self.food, '100000')

        params = {'range': 'custom', 'start': '2026-07-01', 'end': '2026-07-31'}
        totals = {}
        lengths = {}
        for period in ('day', 'week', 'month'):
            response = self.client.get(
                reverse('dashboard'), {**params, 'period': period},
            )
            series = response.context['series']
            lengths[period] = len(series)
            totals[period] = sum(row['expense'] for row in series)

        self.assertEqual(lengths['day'], 31)
        self.assertEqual(lengths['month'], 1)
        self.assertLess(lengths['week'], lengths['day'])
        # Regrouping must never change the amount of money.
        self.assertEqual(totals['day'], Decimal('400000'))
        self.assertEqual(totals['week'], Decimal('400000'))
        self.assertEqual(totals['month'], Decimal('400000'))

    def test_invalid_query_string_falls_back_instead_of_erroring(self):
        response = self.client.get(reverse('dashboard'), {
            'range': 'not-a-range', 'period': 'fortnight', 'start': 'yesterday',
        })
        self.assertEqual(response.status_code, 200)
        self.assertIn(response.context['period'], ('day', 'week', 'month'))

    def test_dashboard_totals_agree_with_the_transaction_list(self):
        # Two independent code paths report the same figures; if they diverge,
        # one of them is lying to the user.
        self.add(date(2026, 7, 3), self.salary, '5000000')
        self.add(date(2026, 7, 4), self.food, '75000')
        self.add(date(2026, 7, 5), self.rent, '2500000')

        params = {'range': 'custom', 'start': '2026-07-01', 'end': '2026-07-31'}
        dash = self.client.get(reverse('dashboard'), params).context['kpis']
        listed = self.client.get(reverse('transaction_list'), params).context['totals']
        self.assertEqual(dash['income'], listed['income'])
        self.assertEqual(dash['expense'], listed['expense'])
        self.assertEqual(dash['net'], listed['net'])


class RangeControlTests(AuthenticatedTestCase):
    """The date-range control, driven the way the filter form actually drives it.

    The form keeps its From/To boxes filled with the current range, so every
    submission carries dates. Picking a named preset has to win over them or
    the dropdown does nothing at all.
    """

    def window(self, **params):
        response = self.client.get(reverse('dashboard'), params)
        self.assertEqual(response.status_code, 200)
        return response.context

    def test_named_preset_wins_over_the_dates_left_in_the_form(self):
        today = timezone.localdate()
        context = self.window(
            range='last7', start='2020-01-01', end='2020-01-31', period='day',
        )
        self.assertEqual(context['preset'], 'last7')
        self.assertEqual(context['range_end'], today)
        self.assertEqual((context['range_end'] - context['range_start']).days, 6)

    def test_custom_range_still_applies_when_it_is_asked_for(self):
        context = self.window(
            range='custom', start='2026-07-01', end='2026-07-31',
        )
        self.assertEqual(context['preset'], 'custom')
        self.assertEqual(context['range_start'], date(2026, 7, 1))
        self.assertEqual(context['range_end'], date(2026, 7, 31))

    def test_dates_without_a_range_parameter_are_still_honoured(self):
        # A bookmarked or hand-written URL has no `range` at all.
        context = self.window(start='2026-07-05', end='2026-07-09')
        self.assertEqual(context['preset'], 'custom')
        self.assertEqual(context['range_start'], date(2026, 7, 5))
        self.assertEqual(context['range_end'], date(2026, 7, 9))

    def test_an_unknown_range_name_reads_as_this_month(self):
        today = timezone.localdate()
        context = self.window(range='last-fortnight')
        self.assertEqual(context['preset'], 'month')
        self.assertEqual(context['range_start'], today.replace(day=1))

    def test_switching_grouping_keeps_the_custom_range(self):
        # The Group by links rebuild the query string; the range must survive.
        params = {'range': 'custom', 'start': '2026-07-01', 'end': '2026-07-31'}
        for period in ('day', 'week', 'month'):
            with self.subTest(period=period):
                context = self.window(**params, period=period)
                self.assertEqual(context['period'], period)
                self.assertEqual(context['range_start'], date(2026, 7, 1))
                self.assertEqual(context['range_end'], date(2026, 7, 31))

    def test_daily_grouping_over_a_huge_range_is_stepped_down(self):
        # Otherwise `?range=all&period=day` asks for thousands of columns.
        self.add(date(2015, 1, 1), self.food, '10000')
        context = self.window(range='all', period='day')
        self.assertEqual(context['period'], 'month')
        self.assertLessEqual(len(context['series']), 400)

    def test_the_preset_dropdown_does_not_carry_the_date_boxes(self):
        # The two are separate forms on purpose. Merged back into one, the
        # dropdown would submit the dates it was meant to replace.
        html = self.client.get(reverse('dashboard')).content.decode()
        forms = re.findall(r'<form\b.*?</form>', html, flags=re.S)
        holding_the_dropdown = [f for f in forms if 'id="range-select"' in f]
        self.assertEqual(len(holding_the_dropdown), 1)
        self.assertNotIn('name="start"', holding_the_dropdown[0])
        self.assertNotIn('name="end"', holding_the_dropdown[0])


class TransactionCrudTests(AuthenticatedTestCase):
    def test_create_accepts_a_grouped_dollar_amount(self):
        response = self.client.post(reverse('transaction_create'), {
            'date': '2026-07-15', 'category': self.food.pk,
            'wallet': self.wallet.pk, 'amount': '1,840.50', 'note': 'Groceries',
        })
        self.assertEqual(response.status_code, 302)
        txn = Transaction.objects.get()
        self.assertEqual(txn.amount, Decimal('1840.50'))
        self.assertEqual(txn.note, 'Groceries')

    def test_create_rejects_a_rupiah_style_amount(self):
        """Typing 1.500.000 out of habit must not become 1.5 million dollars."""
        response = self.client.post(reverse('transaction_create'), {
            'date': '2026-07-15', 'category': self.food.pk,
            'wallet': self.wallet.pk, 'amount': '1.500.000',
        })
        self.assertEqual(response.status_code, 200)
        self.assertFalse(Transaction.objects.exists())
        self.assertContains(response, 'rupiah')

    def test_create_rejects_zero_and_junk_amounts(self):
        for amount in ('0', '-5000', 'abc', ''):
            with self.subTest(amount=amount):
                response = self.client.post(reverse('transaction_create'), {
                    'date': '2026-07-15', 'category': self.food.pk,
                    'wallet': self.wallet.pk, 'amount': amount,
                })
                self.assertEqual(response.status_code, 200)
                self.assertFalse(Transaction.objects.exists())

    def test_edit_updates_the_amount(self):
        txn = self.add(date(2026, 7, 1), self.food, '50000')
        response = self.client.post(reverse('transaction_edit', args=[txn.pk]), {
            'date': '2026-07-01', 'category': self.food.pk,
            'wallet': self.wallet.pk, 'amount': '75.00', 'note': '',
        })
        self.assertEqual(response.status_code, 302)
        txn.refresh_from_db()
        self.assertEqual(txn.amount, Decimal('75.00'))

    def test_edit_form_prefills_the_grouped_amount(self):
        txn = self.add(date(2026, 7, 1), self.food, '1500000')
        response = self.client.get(reverse('transaction_edit', args=[txn.pk]))
        self.assertEqual(
            response.context['form']['amount'].value(), '1,500,000.00',
        )

    def test_delete_removes_the_row(self):
        txn = self.add(date(2026, 7, 1), self.food, '50000')
        response = self.client.post(reverse('transaction_delete', args=[txn.pk]))
        self.assertEqual(response.status_code, 302)
        self.assertFalse(Transaction.objects.exists())

    def test_archived_category_is_not_offered_for_a_new_transaction(self):
        self.food.is_archived = True
        self.food.save()
        response = self.client.get(reverse('transaction_create'))
        choices = response.context['form'].fields['category'].queryset
        self.assertNotIn(self.food, choices)
        self.assertIn(self.rent, choices)

    def test_editing_a_transaction_keeps_its_archived_category_selectable(self):
        # Otherwise the form could not be saved without silently reassigning
        # the transaction to a different category.
        txn = self.add(date(2026, 7, 1), self.food, '50000')
        self.food.is_archived = True
        self.food.save()
        response = self.client.get(reverse('transaction_edit', args=[txn.pk]))
        self.assertIn(
            self.food, response.context['form'].fields['category'].queryset,
        )


class TransactionFilterTests(AuthenticatedTestCase):
    def setUp(self):
        super().setUp()
        self.add(date(2026, 7, 1), self.salary, '8000000', note='payroll')
        self.add(date(2026, 7, 2), self.food, '50000', note='lunch')
        self.add(date(2026, 7, 3), self.rent, '3000000', wallet=self.bank)
        self.add(date(2026, 6, 15), self.food, '25000', note='old snack')

    def listed(self, **params):
        params.setdefault('range', 'custom')
        params.setdefault('start', '2026-07-01')
        params.setdefault('end', '2026-07-31')
        return self.client.get(reverse('transaction_list'), params)

    def test_range_excludes_earlier_months(self):
        self.assertEqual(self.listed().context['page_obj'].paginator.count, 3)

    def test_kind_filter(self):
        self.assertEqual(
            self.listed(kind=Kind.INCOME).context['page_obj'].paginator.count, 1,
        )
        self.assertEqual(
            self.listed(kind=Kind.EXPENSE).context['page_obj'].paginator.count, 2,
        )

    def test_category_and_wallet_filters(self):
        self.assertEqual(
            self.listed(category=self.food.pk).context['page_obj'].paginator.count, 1,
        )
        self.assertEqual(
            self.listed(wallet=self.bank.pk).context['page_obj'].paginator.count, 1,
        )

    def test_note_search(self):
        self.assertEqual(
            self.listed(q='lunch').context['page_obj'].paginator.count, 1,
        )

    def test_totals_reflect_the_filters_not_the_page(self):
        totals = self.listed(kind=Kind.EXPENSE).context['totals']
        self.assertEqual(totals['expense'], Decimal('3050000'))
        self.assertEqual(totals['income'], Decimal('0'))

    def test_non_numeric_filter_ids_are_ignored(self):
        response = self.listed(category='abc', wallet='../../etc')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['page_obj'].paginator.count, 3)


class CategoryTests(AuthenticatedTestCase):
    def test_create(self):
        response = self.client.post(reverse('category_create'), {
            'name': 'Transport', 'kind': Kind.EXPENSE, 'color_slot': '3',
        })
        self.assertEqual(response.status_code, 302)
        category = Category.objects.get(name='Transport')
        self.assertEqual(category.color_slot, '3')
        self.assertEqual(category.color, '#1baf7a')

    def test_duplicate_name_within_the_same_kind_is_rejected(self):
        response = self.client.post(reverse('category_create'), {
            'name': 'food', 'kind': Kind.EXPENSE, 'color_slot': '1',
        })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(Category.objects.filter(kind=Kind.EXPENSE).count(), 2)

    def test_same_name_is_allowed_across_kinds(self):
        response = self.client.post(reverse('category_create'), {
            'name': 'Food', 'kind': Kind.INCOME, 'color_slot': '1',
        })
        self.assertEqual(response.status_code, 302)
        self.assertTrue(
            Category.objects.filter(name='Food', kind=Kind.INCOME).exists(),
        )

    def test_unused_category_can_be_deleted(self):
        response = self.client.post(reverse('category_delete', args=[self.rent.pk]))
        self.assertEqual(response.status_code, 302)
        self.assertFalse(Category.objects.filter(pk=self.rent.pk).exists())

    def test_category_in_use_is_archived_not_deleted(self):
        # Deleting would take real transactions with it, so the app offers
        # archiving and the history survives.
        self.add(date(2026, 7, 1), self.food, '50000')
        response = self.client.post(
            reverse('category_delete', args=[self.food.pk]), {'action': 'archive'},
        )
        self.assertEqual(response.status_code, 302)
        self.food.refresh_from_db()
        self.assertTrue(self.food.is_archived)
        self.assertEqual(Transaction.objects.count(), 1)

    def test_delete_page_reports_usage(self):
        self.add(date(2026, 7, 1), self.food, '50000')
        response = self.client.get(reverse('category_delete', args=[self.food.pk]))
        self.assertEqual(response.context['in_use_count'], 1)
        self.assertEqual(response.context['total'], Decimal('50000'))

    def test_kind_is_locked_once_the_category_has_transactions(self):
        # Flipping it would silently reinterpret every past transaction as the
        # opposite direction.
        self.add(date(2026, 7, 1), self.food, '50000')
        response = self.client.get(reverse('category_edit', args=[self.food.pk]))
        self.assertTrue(response.context['form'].fields['kind'].disabled)

        self.client.post(reverse('category_edit', args=[self.food.pk]), {
            'name': 'Food', 'kind': Kind.INCOME, 'color_slot': '1',
        })
        self.food.refresh_from_db()
        self.assertEqual(self.food.kind, Kind.EXPENSE)


class WalletTests(AuthenticatedTestCase):
    def test_create_with_grouped_opening_balance(self):
        response = self.client.post(reverse('wallet_create'), {
            'name': 'GoPay', 'wallet_type': WalletType.EWALLET,
            'opening_balance': '2,500.00',
        })
        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            Wallet.objects.get(name='GoPay').opening_balance, Decimal('2500'),
        )

    def test_blank_opening_balance_becomes_zero(self):
        response = self.client.post(reverse('wallet_create'), {
            'name': 'Dana', 'wallet_type': WalletType.EWALLET,
            'opening_balance': '',
        })
        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            Wallet.objects.get(name='Dana').opening_balance, Decimal('0'),
        )

    def test_list_shows_computed_balances(self):
        self.add(date(2026, 7, 1), self.salary, '1000000')
        response = self.client.get(reverse('wallet_list'))
        balances = {
            row['wallet'].name: row['balance'] for row in response.context['rows']
        }
        self.assertEqual(balances['Cash'], Decimal('1200000'))
        self.assertEqual(balances['BCA'], Decimal('0'))

    def test_wallet_in_use_is_archived_not_deleted(self):
        self.add(date(2026, 7, 1), self.food, '50000')
        response = self.client.post(
            reverse('wallet_delete', args=[self.wallet.pk]), {'action': 'archive'},
        )
        self.assertEqual(response.status_code, 302)
        self.wallet.refresh_from_db()
        self.assertTrue(self.wallet.is_archived)


class BudgetTests(AuthenticatedTestCase):
    def test_set_a_budget(self):
        response = self.client.post(reverse('budget_list'), {
            'category': self.food.pk, 'month': '2026-07', 'amount': '2,000.00',
        })
        self.assertEqual(response.status_code, 302)
        budget = Budget.objects.get()
        self.assertEqual(budget.amount, Decimal('2000'))
        self.assertEqual(budget.month, date(2026, 7, 1))

    def test_duplicate_budget_for_the_same_month_is_rejected(self):
        Budget.objects.create(
            category=self.food, month=date(2026, 7, 1), amount=Decimal('1000000'),
        )
        response = self.client.post(reverse('budget_list'), {
            'category': self.food.pk, 'month': '2026-07', 'amount': '2000000',
        })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(Budget.objects.count(), 1)

    def test_income_categories_cannot_be_budgeted(self):
        response = self.client.get(reverse('budget_list'))
        self.assertNotIn(
            self.salary, response.context['form'].fields['category'].queryset,
        )

    def test_unbudgeted_spend_is_reported_separately(self):
        Budget.objects.create(
            category=self.food, month=date(2026, 7, 1), amount=Decimal('1000000'),
        )
        self.add(date(2026, 7, 5), self.food, '400000')
        self.add(date(2026, 7, 6), self.rent, '3000000')   # no cap set

        response = self.client.get(reverse('budget_list'), {'month': '2026-07'})
        self.assertEqual(response.context['spent'], Decimal('400000'))
        self.assertEqual(response.context['unbudgeted'], Decimal('3000000'))

    def test_remove_a_budget(self):
        budget = Budget.objects.create(
            category=self.food, month=date(2026, 7, 1), amount=Decimal('1000000'),
        )
        response = self.client.post(reverse('budget_delete', args=[budget.pk]))
        self.assertEqual(response.status_code, 302)
        self.assertFalse(Budget.objects.exists())

    def test_bad_month_parameter_falls_back_to_this_month(self):
        response = self.client.get(reverse('budget_list'), {'month': 'gibberish'})
        self.assertEqual(response.status_code, 200)


class CsvExportTests(AuthenticatedTestCase):
    def test_export_returns_the_filtered_rows(self):
        self.add(date(2026, 7, 1), self.salary, '8000000', note='payroll')
        self.add(date(2026, 7, 2), self.food, '50000')
        self.add(date(2026, 6, 1), self.food, '99000')     # outside the range

        response = self.client.get(reverse('export_csv'), {
            'range': 'custom', 'start': '2026-07-01', 'end': '2026-07-31',
        })
        self.assertEqual(response.status_code, 200)
        self.assertIn('attachment', response['Content-Disposition'])

        body = response.content.decode('utf-8-sig')
        rows = [line for line in body.splitlines() if line.strip()]
        self.assertEqual(rows[0], 'date,kind,category,wallet,amount,note')
        self.assertEqual(len(rows), 3)
        self.assertIn('8000000.00', body)
        self.assertNotIn('99000.00', body)

    def test_export_kind_filter_is_honoured(self):
        self.add(date(2026, 7, 1), self.salary, '8000000')
        self.add(date(2026, 7, 2), self.food, '50000')
        response = self.client.get(reverse('export_csv'), {
            'range': 'custom', 'start': '2026-07-01', 'end': '2026-07-31',
            'kind': Kind.EXPENSE,
        })
        body = response.content.decode('utf-8-sig')
        self.assertIn('50000.00', body)
        self.assertNotIn('8000000.00', body)


class CsvImportTests(AuthenticatedTestCase):
    def upload(self, text, **options):
        payload = {
            'csv_file': io.BytesIO(text.encode('utf-8')),
            'create_missing': 'on',
            'skip_duplicates': 'on',
        }
        payload['csv_file'].name = 'transactions.csv'
        for key, value in options.items():
            if value:
                payload[key] = 'on'
            else:
                payload.pop(key, None)
        return self.client.post(reverse('import_csv'), payload)

    def test_imports_valid_rows(self):
        self.upload(
            'date,kind,category,wallet,amount,note\n'
            '2026-07-01,Income,Salary,Cash,8500000,July\n'
            '2026-07-02,Expense,Food,Cash,45000,Lunch\n'
        )
        self.assertEqual(Transaction.objects.count(), 2)
        self.assertEqual(
            Transaction.objects.get(note='July').amount, Decimal('8500000'),
        )

    def test_accepts_grouped_amounts_and_semicolon_separators(self):
        self.upload(
            'date;kind;category;wallet;amount;note\n'
            '2026-07-01;Expense;Food;Cash;1,500.00;Big shop\n'
        )
        self.assertEqual(Transaction.objects.get().amount, Decimal('1500.00'))

    def test_rejects_a_rupiah_style_amount(self):
        """A CSV exported before the switch to AUD must fail loudly.

        Importing it as dollars would multiply every row by about 12,000 with
        nothing on screen to reveal it.
        """
        response = self.upload(
            'date,kind,category,wallet,amount,note\n'
            '2026-07-01,Expense,Food,Cash,1.500.000,Big shop\n'
        )
        self.assertEqual(response.status_code, 200)
        self.assertFalse(Transaction.objects.exists())

    def test_accepts_indonesian_kind_words(self):
        self.upload(
            'date,kind,category,wallet,amount,note\n'
            '2026-07-01,Masuk,Salary,Cash,5000000,\n'
            '2026-07-02,Keluar,Food,Cash,30000,\n'
        )
        self.assertEqual(Transaction.objects.count(), 2)
        self.assertEqual(Transaction.objects.filter(
            category__kind=Kind.INCOME).count(), 1)

    def test_creates_missing_categories_and_wallets(self):
        self.upload(
            'date,kind,category,wallet,amount,note\n'
            '2026-07-01,Expense,Kopi,Dana,25000,\n'
        )
        self.assertTrue(Category.objects.filter(name='Kopi').exists())
        self.assertTrue(Wallet.objects.filter(name='Dana').exists())

    def test_a_single_bad_row_aborts_the_whole_import(self):
        # All-or-nothing: a half-applied file leaves you guessing which rows
        # landed, so nothing is committed until the file is clean.
        response = self.upload(
            'date,kind,category,wallet,amount,note\n'
            '2026-07-01,Expense,Food,Cash,45000,Good row\n'
            'not-a-date,Expense,Food,Cash,45000,Bad row\n'
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(Transaction.objects.count(), 0)
        self.assertTrue(response.context['result']['errors'])

    def test_missing_required_column_is_reported(self):
        response = self.upload('date,amount\n2026-07-01,1000\n')
        errors = response.context['result']['errors']
        self.assertTrue(any('category' in error['message'] for error in errors))
        self.assertEqual(Transaction.objects.count(), 0)

    def test_duplicates_are_skipped_on_reimport(self):
        text = (
            'date,kind,category,wallet,amount,note\n'
            '2026-07-01,Expense,Food,Cash,45000,Lunch\n'
        )
        self.upload(text)
        self.assertEqual(Transaction.objects.count(), 1)
        response = self.upload(text)
        self.assertEqual(Transaction.objects.count(), 1)
        self.assertEqual(response.context['result']['skipped'], 1)

    def test_blank_lines_are_ignored(self):
        self.upload(
            'date,kind,category,wallet,amount,note\n'
            '2026-07-01,Expense,Food,Cash,45000,Lunch\n'
            '\n'
            ',,,,,\n'
        )
        self.assertEqual(Transaction.objects.count(), 1)

    def test_kind_is_inferred_from_an_existing_category_when_absent(self):
        self.upload(
            'date,category,wallet,amount,note\n'
            '2026-07-01,Food,Cash,45000,Lunch\n'
        )
        txn = Transaction.objects.get()
        self.assertEqual(txn.category, self.food)

    def test_round_trip_export_then_import_produces_no_duplicates(self):
        self.add(date(2026, 7, 1), self.salary, '8000000', note='payroll')
        self.add(date(2026, 7, 2), self.food, '45000', note='lunch')
        self.add(date(2026, 7, 3), self.rent, '3000000')

        exported = self.client.get(reverse('export_csv'), {
            'range': 'custom', 'start': '2026-07-01', 'end': '2026-07-31',
        }).content.decode('utf-8-sig')

        response = self.upload(exported)
        self.assertFalse(response.context['result']['errors'])
        # Everything already existed, so nothing new is created.
        self.assertEqual(Transaction.objects.count(), 3)
        self.assertEqual(response.context['result']['skipped'], 3)
        self.assertEqual(response.context['result']['created'], 0)

    def test_rejects_a_non_csv_upload(self):
        payload = {'csv_file': io.BytesIO(b'not a csv')}
        payload['csv_file'].name = 'notes.txt'
        response = self.client.post(reverse('import_csv'), payload)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context['form'].errors)


class ExchangeRateViewTests(AuthenticatedTestCase):
    """The rate controls on the dashboard.

    Both views mutate and both redirect, so the things worth pinning are that
    they refuse GET, that a bad rate cannot be pinned, and that the redirect
    cannot be pointed off-site.
    """

    def setUp(self):
        super().setUp()
        ExchangeRate.objects.all().delete()
        rates._forget()

    def tearDown(self):
        rates._forget()

    def test_refresh_rejects_get(self):
        response = self.client.get(reverse('rate_refresh'))
        self.assertEqual(response.status_code, 405)

    def test_override_rejects_get(self):
        response = self.client.get(reverse('rate_override'))
        self.assertEqual(response.status_code, 405)

    def test_refresh_stores_a_fetched_rate(self):
        with mock.patch.object(
            rates, 'fetch_remote',
            return_value=(Decimal('12500'), 'open.er-api.com'),
        ):
            response = self.client.post(reverse('rate_refresh'))
        self.assertEqual(response.status_code, 302)
        self.assertEqual(ExchangeRate.objects.get().rate, Decimal('12500.000000'))

    def test_refresh_reports_a_failure_without_breaking(self):
        rates.set_manual(Decimal('12000'))
        with mock.patch.object(
            rates, 'fetch_remote', side_effect=rates.RateFetchError('offline'),
        ):
            response = self.client.post(reverse('rate_refresh'), follow=True)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(ExchangeRate.objects.get().rate, Decimal('12000.000000'))
        self.assertContains(response, 'Could not reach')

    def test_override_pins_a_typed_rate(self):
        # Typed the Indonesian way, because that is what a rupiah figure is.
        response = self.client.post(reverse('rate_override'), {'rate': '12.750'})
        self.assertEqual(response.status_code, 302)
        row = ExchangeRate.objects.get()
        self.assertEqual(row.rate, Decimal('12750.000000'))
        self.assertTrue(row.is_manual)

    def test_override_rejects_an_implausible_rate(self):
        for bad in ('5', '999999999', 'abc', ''):
            with self.subTest(rate=bad):
                response = self.client.post(reverse('rate_override'), {'rate': bad})
                self.assertEqual(response.status_code, 302)
                self.assertFalse(ExchangeRate.objects.exists())

    def test_redirect_follows_our_own_referer(self):
        response = self.client.post(
            reverse('rate_override'), {'rate': '12.750'},
            HTTP_REFERER=reverse('transaction_list'),
        )
        self.assertEqual(response['Location'], reverse('transaction_list'))

    def test_redirect_ignores_an_off_site_referer(self):
        response = self.client.post(
            reverse('rate_override'), {'rate': '12.750'},
            HTTP_REFERER='https://evil.example.com/steal',
        )
        self.assertEqual(response['Location'], reverse('dashboard'))


class DualCurrencyDisplayTests(AuthenticatedTestCase):
    """Every rupiah figure on screen is derived from the stored rate."""

    def setUp(self):
        super().setUp()
        ExchangeRate.objects.all().delete()
        ExchangeRate.objects.create(
            base='AUD', quote='IDR', rate=Decimal('10000'),
            source='seeded', fetched_at=timezone.now(),
        )
        rates._forget()

    def tearDown(self):
        rates._forget()

    def test_dashboard_shows_both_currencies(self):
        self.add(date.today(), self.food, '25.00')
        response = self.client.get(reverse('dashboard'))
        self.assertContains(response, 'A$')
        # 25.00 AUD at 10,000 -> Rp 250.000, grouped the Indonesian way.
        self.assertContains(response, '250.000')

    def test_changing_the_rate_moves_every_rupiah_figure(self):
        self.add(date.today(), self.food, '25.00')
        before = self.client.get(reverse('dashboard')).content.decode()
        self.assertIn('250.000', before)

        rates.set_manual(Decimal('20000'))
        after = self.client.get(reverse('dashboard')).content.decode()
        self.assertIn('500.000', after)
        # The dollar figure is stored, so it must not have moved.
        self.assertIn('25.00', after)

    def test_the_rate_strip_names_its_source(self):
        response = self.client.get(reverse('dashboard'))
        self.assertContains(response, '1&nbsp;AUD =')
        self.assertContains(response, 'seeded')
