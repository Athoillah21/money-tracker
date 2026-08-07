"""Guards against template syntax leaking onto the page.

These exist because of a real bug: Django's ``{# ... #}`` is a **single-line**
comment only. With a newline between the delimiters it is not recognised as a
comment at all, and the text is emitted straight into the HTML -- so developer
notes appeared on the live page. Nothing in the test suite caught it, because
every view still returned 200 with valid markup.

Two layers here: a source check that forbids the broken construct outright, and
an output check that renders every page and looks for leakage however caused.
"""

import re
from datetime import date
from decimal import Decimal
from pathlib import Path

from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from tracker.models import (
    Budget, Category, Kind, Transaction, Transfer, Wallet,
)

TEMPLATE_DIR = Path(settings.BASE_DIR) / 'templates'
COMMENT_RE = re.compile(r'\{#(.*?)#\}', re.DOTALL)


class TemplateSourceTests(SimpleTestCase):
    def test_templates_exist_where_expected(self):
        # If this fails the other checks would silently pass over nothing.
        self.assertGreater(len(list(TEMPLATE_DIR.rglob('*.html'))), 10)

    def test_no_multiline_hash_comments(self):
        """``{# #}`` spanning lines is not a comment -- it renders as text.

        Use ``{% comment %}...{% endcomment %}`` for anything multi-line.
        """
        offenders = []
        for path in sorted(TEMPLATE_DIR.rglob('*.html')):
            source = path.read_text(encoding='utf-8')
            for match in COMMENT_RE.finditer(source):
                if '\n' in match.group(1):
                    line = source[:match.start()].count('\n') + 1
                    offenders.append(f'{path.name}:{line}')
        self.assertEqual(
            offenders, [],
            'Multi-line {# #} is not a Django comment and will be rendered as '
            'visible text. Use {% comment %}...{% endcomment %} instead. '
            f'Found at: {", ".join(offenders)}',
        )

    def test_comment_tags_are_balanced(self):
        for path in sorted(TEMPLATE_DIR.rglob('*.html')):
            source = path.read_text(encoding='utf-8')
            with self.subTest(template=path.name):
                self.assertEqual(
                    len(re.findall(r'\{%\s*comment\s*%\}', source)),
                    len(re.findall(r'\{%\s*endcomment\s*%\}', source)),
                    f'Unbalanced comment tags in {path.name}',
                )


class RenderedOutputTests(TestCase):
    """Render every page and assert no template syntax reaches the browser."""

    @classmethod
    def setUpTestData(cls):
        cls.user = get_user_model().objects.create_user(
            username='owner', password='sup3r-secret-pass',
        )
        wallet = Wallet.objects.create(name='Cash', opening_balance=Decimal('100000'))
        income = Category.objects.create(name='Salary', kind=Kind.INCOME)
        expense = Category.objects.create(name='Food', kind=Kind.EXPENSE)
        cls.txn = Transaction.objects.create(
            date=date.today(), category=expense, wallet=wallet,
            amount=Decimal('45000'), note='Lunch',
        )
        Transaction.objects.create(
            date=date.today(), category=income, wallet=wallet,
            amount=Decimal('8000000'), note='Payroll',
        )
        cls.budget = Budget.objects.create(
            category=expense, month=date.today().replace(day=1),
            amount=Decimal('1000000'),
        )
        cls.category = expense
        cls.wallet = wallet
        # A second wallet, so the transfer form has two choices and the pie has
        # something to divide.
        cls.other_wallet = Wallet.objects.create(
            name='BCA', opening_balance=Decimal('250000'),
        )
        cls.transfer = Transfer.objects.create(
            date=date.today(), from_wallet=wallet, to_wallet=cls.other_wallet,
            amount=Decimal('20000'), note='Top up',
        )

    def setUp(self):
        self.client.force_login(self.user)

    def pages(self):
        yield reverse('dashboard')
        for period in ('day', 'week', 'month'):
            yield f"{reverse('dashboard')}?period={period}"
        yield reverse('transaction_list')
        yield reverse('transaction_create')
        yield reverse('transaction_edit', args=[self.txn.pk])
        yield reverse('transaction_delete', args=[self.txn.pk])
        yield reverse('category_list')
        yield reverse('category_create')
        yield reverse('category_edit', args=[self.category.pk])
        yield reverse('category_delete', args=[self.category.pk])
        yield reverse('wallet_list')
        yield reverse('wallet_create')
        yield reverse('wallet_edit', args=[self.wallet.pk])
        yield reverse('wallet_delete', args=[self.wallet.pk])
        yield reverse('transfer_create')
        yield reverse('transfer_edit', args=[self.transfer.pk])
        yield reverse('transfer_delete', args=[self.transfer.pk])
        yield reverse('budget_list')
        yield reverse('budget_delete', args=[self.budget.pk])
        yield reverse('import_csv')

    def test_no_template_syntax_in_any_rendered_page(self):
        # Any of these in the output means a tag or comment was not parsed.
        leaks = ('{#', '#}', '{%', '%}', '{{', '}}')
        for url in self.pages():
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertEqual(response.status_code, 200)
                body = response.content.decode()
                for token in leaks:
                    self.assertNotIn(
                        token, body,
                        f'{url} leaked template syntax "{token}" into the page',
                    )

    def test_login_page_has_no_template_syntax(self):
        self.client.logout()
        body = self.client.get(reverse('login')).content.decode()
        for token in ('{#', '#}', '{%', '%}', '{{', '}}'):
            self.assertNotIn(token, body)

    def test_developer_notes_do_not_appear_on_screen(self):
        """Catches leaked prose even if the delimiters were stripped."""
        phrases = (
            'Grouped columns: income beside expense',
            'A legend is always present',
            'Ranked horizontal bars on one sequential hue',
            'geometry is computed in tracker',
            'autocapitalize off matters on phones',
            'Totals cover the whole filtered set',
            'The colour picker offers a fixed set',
            'A running-balance line',
            'Break-even, only when the line can fall below it',
            'The yellow badge carries the word',
            'has no honest slice',
        )
        for url in self.pages():
            body = self.client.get(url).content.decode()
            for phrase in phrases:
                with self.subTest(url=url, phrase=phrase):
                    self.assertNotIn(phrase, body)
