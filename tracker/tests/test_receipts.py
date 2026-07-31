"""Receipt scanning: reading a photo, and turning that reading into an amount.

The API client is mocked in every test here. Nothing in this file may make a
network call -- `RECEIPT_SCAN_ENABLED` is forced off while the suite runs (see
settings), and each test that needs the feature on turns it on explicitly.

The cases that matter most are the ones where a wrong answer would be stored
without anyone noticing: a rupiah receipt read as dollars, a total that is not
a number, and an amount arriving as a float.
"""

from decimal import Decimal
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

import anthropic

from tracker import rates, receipts
from tracker.models import Category, ExchangeRate, Kind, Wallet, WalletType
from tracker.receipts import ReceiptReading, ReceiptResult

# A one-pixel JPEG. Nothing reads it -- the client is always mocked -- but the
# view checks the upload is a real file of a plausible type.
PIXEL = (
    b'\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00'
    b'\xff\xdb\x00C\x00' + b'\x08' * 64 +
    b'\xff\xc9\x00\x0b\x08\x00\x01\x00\x01\x01\x01\x11\x00'
    b'\xff\xcc\x00\x06\x00\x10\x10\x05\xff\xda\x00\x08\x01\x01\x00\x00?\x00'
    b'\xd2\xcf \xff\xd9'
)


class PinnedRateMixin:
    """A known AUD -> IDR rate, so converted figures can be asserted exactly.

    Migration 0003 seeds a rate row, so the test database is never empty --
    the existing rate tests clear it the same way before setting their own.
    """

    def setUp(self):
        super().setUp()
        ExchangeRate.objects.all().delete()
        ExchangeRate.objects.create(
            base='AUD', quote='IDR', rate=Decimal('12500'),
            source='manual', fetched_at=timezone.now(),
        )
        # The module memoises for a minute; without this a value cached by an
        # earlier test would leak into this one.
        rates._forget()

    def tearDown(self):
        rates._forget()
        super().tearDown()


def reading(**overrides):
    fields = {
        'merchant': 'Coles Supermarkets',
        'date': '2026-07-20',
        'total': '47.30',
        'currency': 'AUD',
        'category': 'Food & Drink',
        'note': 'Coles groceries',
        'confidence': 'high',
    }
    fields.update(overrides)
    return ReceiptReading(**fields)


class ReadingContextTests(TestCase):
    """What gets sent with the photo."""

    @classmethod
    def setUpTestData(cls):
        Category.objects.create(name='Food & Drink', kind=Kind.EXPENSE)
        Category.objects.create(name='Transport', kind=Kind.EXPENSE)
        Category.objects.create(name='Old Thing', kind=Kind.EXPENSE, is_archived=True)
        Category.objects.create(name='Salary', kind=Kind.INCOME)

    def test_only_active_expense_categories_are_offered(self):
        # Income categories cannot apply to a receipt, and archived ones are
        # not valid choices on the form the scan is filling in.
        self.assertEqual(receipts.category_names(), ['Food & Drink', 'Transport'])

    def test_context_block_lists_the_real_categories(self):
        block = receipts._context_block(receipts.category_names())
        self.assertIn('- Food & Drink', block)
        self.assertIn('- Transport', block)
        self.assertNotIn('Old Thing', block)
        self.assertNotIn('Salary', block)

    def test_context_block_survives_having_no_categories(self):
        block = receipts._context_block([])
        self.assertIn('(none defined)', block)


class ReadReceiptTests(TestCase):
    """The API call itself: every failure has to come back as a message."""

    def call(self, **client_kwargs):
        with override_settings(RECEIPT_SCAN_ENABLED=True, ANTHROPIC_API_KEY='sk-test'):
            with mock.patch.object(receipts, '_client') as build:
                build.return_value = mock.Mock(**client_kwargs)
                return receipts.read_receipt(PIXEL)

    def test_a_missing_sdk_is_reported_not_raised(self):
        # A deployment that set a key but skipped `pip install` must get a
        # message, not an ImportError surfacing as a 500 on every scan.
        with override_settings(RECEIPT_SCAN_ENABLED=True, ANTHROPIC_API_KEY='sk-test'):
            with mock.patch.object(receipts, '_sdk', return_value=None):
                result = receipts.read_receipt(PIXEL)
        self.assertFalse(result.ok)
        self.assertIn('not installed', result.error)

    def response(self, parsed, stop_reason='end_turn'):
        return mock.Mock(parsed_output=parsed, stop_reason=stop_reason)

    def test_a_good_reading_comes_back_intact(self):
        result = self.call(**{'messages.parse.return_value': self.response(reading())})
        self.assertTrue(result.ok)
        self.assertEqual(result.reading.total, '47.30')
        self.assertEqual(result.reading.merchant, 'Coles Supermarkets')

    def test_disabled_install_does_not_call_the_api(self):
        with override_settings(RECEIPT_SCAN_ENABLED=False):
            with mock.patch.object(receipts, '_client') as build:
                result = receipts.read_receipt(PIXEL)
        build.assert_not_called()
        self.assertFalse(result.ok)
        self.assertIn('switched off', result.error)

    def test_missing_api_key_is_reported_not_raised(self):
        with override_settings(RECEIPT_SCAN_ENABLED=True, ANTHROPIC_API_KEY=''):
            result = receipts.read_receipt(PIXEL)
        self.assertFalse(result.ok)
        self.assertIn('No Claude API key', result.error)

    def test_a_refusal_is_handled_before_the_result_is_read(self):
        # A decline arrives as an ordinary 200 with no content, so reading the
        # result first would be an AttributeError on a live refusal.
        result = self.call(**{
            'messages.parse.return_value': self.response(None, stop_reason='refusal'),
        })
        self.assertFalse(result.ok)
        self.assertIn('declined', result.error)

    def test_an_unparseable_reply_is_reported(self):
        result = self.call(**{'messages.parse.return_value': self.response(None)})
        self.assertFalse(result.ok)
        self.assertIn('Could not read anything', result.error)

    def test_every_api_failure_becomes_a_message(self):
        request = mock.Mock()
        response = mock.Mock(status_code=500, headers={}, request=request)
        cases = [
            (anthropic.APIConnectionError(request=request), 'Could not reach Claude'),
            (anthropic.APITimeoutError(request=request), 'took too long'),
            (
                anthropic.RateLimitError(
                    'slow down', response=mock.Mock(status_code=429, headers={}), body=None,
                ),
                'Too many scans',
            ),
            (
                anthropic.AuthenticationError(
                    'bad key', response=mock.Mock(status_code=401, headers={}), body=None,
                ),
                'key was rejected',
            ),
            (
                anthropic.APIStatusError('boom', response=response, body=None),
                'returned an error (500)',
            ),
        ]
        for error, expected in cases:
            with self.subTest(error=type(error).__name__):
                result = self.call(**{'messages.parse.side_effect': error})
                self.assertFalse(result.ok)
                self.assertIn(expected, result.error)


class ScannedAmountTests(PinnedRateMixin, TestCase):
    """Turning a printed total into a storable Decimal."""

    def test_dollars_pass_through_untouched(self):
        from tracker.views import _scanned_amount
        amount, original, error = _scanned_amount(reading(total='47.30'))
        self.assertEqual(error, '')
        self.assertEqual(amount, Decimal('47.30'))
        # No conversion happened, so there is nothing extra to show.
        self.assertEqual(original, '')

    def test_the_amount_is_a_decimal_never_a_float(self):
        # The one number this whole feature exists to get right. A float here
        # would put binary rounding error straight into a stored balance.
        from tracker.views import _scanned_amount
        amount, _original, _error = _scanned_amount(reading(total='0.10'))
        self.assertIsInstance(amount, Decimal)
        self.assertEqual(amount, Decimal('0.10'))

    def test_rupiah_is_converted_at_the_stored_rate(self):
        from tracker.views import _scanned_amount
        amount, original, error = _scanned_amount(
            reading(total='150000', currency='IDR'),
        )
        self.assertEqual(error, '')
        self.assertEqual(amount, Decimal('12.00'))       # 150000 / 12500
        # The printed figure is surfaced so the conversion can be checked.
        self.assertIn('150.000', original)

    def test_a_third_currency_is_refused_not_guessed(self):
        from tracker.views import _scanned_amount
        amount, _original, error = _scanned_amount(
            reading(total='20.00', currency='OTHER'),
        )
        self.assertIsNone(amount)
        self.assertIn('not in dollars or rupiah', error)

    def test_a_missing_or_nonsense_total_is_refused(self):
        from tracker.views import _scanned_amount
        for total in ('', '   ', 'about twenty dollars', '-5.00', '0'):
            with self.subTest(total=total):
                amount, _original, error = _scanned_amount(reading(total=total))
                self.assertIsNone(amount)
                self.assertTrue(error)

    def test_an_absurd_total_is_refused(self):
        from tracker.views import _scanned_amount
        amount, _original, error = _scanned_amount(reading(total='999999999999'))
        self.assertIsNone(amount)
        self.assertIn('outside the range', error)


class ReceiptScanViewTests(PinnedRateMixin, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = get_user_model().objects.create_user(
            username='owner', password='sup3r-secret-pass',
        )
        Wallet.objects.create(name='Cash', wallet_type=WalletType.CASH)
        cls.food = Category.objects.create(name='Food & Drink', kind=Kind.EXPENSE)

    def setUp(self):
        super().setUp()
        self.client.force_login(self.user)

    def photo(self, content=PIXEL, name='receipt.jpg', content_type='image/jpeg'):
        return SimpleUploadedFile(name, content, content_type=content_type)

    def scan(self, result=None, **extra):
        payload = result if result is not None else ReceiptResult(reading=reading())
        with override_settings(RECEIPT_SCAN_ENABLED=True):
            with mock.patch.object(receipts, 'read_receipt', return_value=payload):
                return self.client.post(
                    reverse('receipt_scan'), {'image': self.photo(**extra)},
                )

    def test_a_scan_fills_in_the_form_fields(self):
        response = self.scan()
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertTrue(data['ok'])
        self.assertEqual(data['amount'], '47.30')
        self.assertEqual(data['date'], '2026-07-20')
        self.assertEqual(data['category_id'], self.food.pk)
        self.assertTrue(data['confident'])

    def test_a_scan_never_saves_a_transaction(self):
        # The whole design rests on this: the form POST is the only writer.
        from tracker.models import Transaction
        self.scan()
        self.assertFalse(Transaction.objects.exists())

    def test_the_category_is_matched_regardless_of_case(self):
        response = self.scan(ReceiptResult(reading=reading(category='food & DRINK')))
        self.assertEqual(response.json()['category_id'], self.food.pk)

    def test_an_unknown_category_is_left_blank_rather_than_guessed(self):
        response = self.scan(ReceiptResult(reading=reading(category='Groceries')))
        self.assertIsNone(response.json()['category_id'])

    def test_a_low_confidence_reading_is_flagged(self):
        response = self.scan(ReceiptResult(reading=reading(confidence='low')))
        self.assertFalse(response.json()['confident'])

    def test_a_future_date_is_dropped(self):
        # A year misread off a faded receipt should not date a transaction
        # into next decade; today is the safer default.
        response = self.scan(ReceiptResult(reading=reading(date='2099-01-01')))
        self.assertEqual(response.json()['date'], '')

    def test_a_rupiah_receipt_reports_both_figures(self):
        response = self.scan(
            ReceiptResult(reading=reading(total='150000', currency='IDR')),
        )
        data = response.json()
        self.assertEqual(data['amount'], '12.00')
        self.assertIn('150.000', data['original'])

    def test_an_upstream_failure_is_reported_as_such(self):
        response = self.scan(ReceiptResult(error='Could not reach Claude.'))
        self.assertEqual(response.status_code, 502)
        self.assertFalse(response.json()['ok'])
        self.assertIn('Could not reach', response.json()['error'])

    def test_an_unreadable_total_is_a_client_visible_message(self):
        response = self.scan(ReceiptResult(reading=reading(total='')))
        self.assertEqual(response.status_code, 422)
        self.assertIn('Could not find a total', response.json()['error'])

    def test_a_non_image_upload_is_rejected(self):
        response = self.scan(name='notes.txt', content_type='text/plain')
        self.assertEqual(response.status_code, 400)
        self.assertIn('not an image', response.json()['error'])

    def test_an_oversized_upload_is_rejected(self):
        with override_settings(RECEIPT_SCAN_ENABLED=True, RECEIPT_MAX_UPLOAD_BYTES=10):
            with mock.patch.object(receipts, 'read_receipt') as read:
                response = self.client.post(
                    reverse('receipt_scan'), {'image': self.photo()},
                )
        read.assert_not_called()
        self.assertEqual(response.status_code, 400)
        self.assertIn('too large', response.json()['error'])

    def test_a_missing_file_is_rejected(self):
        with override_settings(RECEIPT_SCAN_ENABLED=True):
            response = self.client.post(reverse('receipt_scan'), {})
        self.assertEqual(response.status_code, 400)
        self.assertIn('No photo', response.json()['error'])

    def test_the_endpoint_is_closed_when_scanning_is_off(self):
        with override_settings(RECEIPT_SCAN_ENABLED=False):
            response = self.client.post(
                reverse('receipt_scan'), {'image': self.photo()},
            )
        self.assertEqual(response.status_code, 503)

    def test_get_is_rejected(self):
        self.assertEqual(self.client.get(reverse('receipt_scan')).status_code, 405)


class ScanButtonVisibilityTests(TestCase):
    """The button must not appear on an install that cannot use it."""

    @classmethod
    def setUpTestData(cls):
        cls.user = get_user_model().objects.create_user(
            username='owner', password='sup3r-secret-pass',
        )
        Wallet.objects.create(name='Cash', wallet_type=WalletType.CASH)
        cls.food = Category.objects.create(name='Food & Drink', kind=Kind.EXPENSE)

    def setUp(self):
        self.client.force_login(self.user)

    def test_hidden_without_an_api_key(self):
        with override_settings(RECEIPT_SCAN_ENABLED=False):
            response = self.client.get(reverse('transaction_create'))
        self.assertNotContains(response, 'data-receipt-scan')

    def test_shown_when_configured(self):
        with override_settings(RECEIPT_SCAN_ENABLED=True):
            response = self.client.get(reverse('transaction_create'))
        self.assertContains(response, 'data-receipt-scan')

    def test_not_offered_when_editing_an_existing_transaction(self):
        # Scanning fills a blank form; on an edit it would be a path to
        # quietly overwrite an amount that is already recorded.
        from datetime import date

        from tracker.models import Transaction
        txn = Transaction.objects.create(
            date=date(2026, 7, 1), amount=Decimal('10.00'),
            category=self.food, wallet=Wallet.objects.first(),
        )
        with override_settings(RECEIPT_SCAN_ENABLED=True):
            response = self.client.get(reverse('transaction_edit', args=[txn.pk]))
        self.assertNotContains(response, 'data-receipt-scan')
