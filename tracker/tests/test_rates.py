"""The exchange rate layer.

The property worth defending hardest is not "the rate is correct" -- it is
**"a failure never reaches a view"**. This is the only network call in the app,
and the README promises the tracker works offline, so most of what follows is
about what happens when the network is not there.

Every test patches the transport. Nothing here touches the internet: a suite
that depends on someone else's uptime fails for reasons that have nothing to do
with the code.
"""

import json
import urllib.error
from decimal import Decimal
from unittest import mock

from django.test import SimpleTestCase, TestCase, override_settings
from django.utils import timezone

from tracker import rates
from tracker.models import RATE_MAX_AGE, ExchangeRate


def payload_primary(rate='12567.245815'):
    return {
        'result': 'success',
        'base_code': 'AUD',
        'rates': {'IDR': float(rate), 'USD': 0.65},
    }


def payload_fallback(rate='12621'):
    return {'amount': 1.0, 'base': 'AUD', 'date': '2026-07-30',
            'rates': {'IDR': float(rate)}}


def fake_urlopen(*payloads):
    """Return a urlopen stand-in that yields each payload (or raises it)."""
    responses = list(payloads)

    def opener(request, timeout=None):
        item = responses.pop(0)
        if isinstance(item, Exception):
            raise item
        body = json.dumps(item).encode()
        response = mock.MagicMock()
        response.read.return_value = body
        response.__enter__.return_value = response
        return response

    return opener


class RateBase(TestCase):
    def setUp(self):
        # Migration 0003 seeds a rate row, so the test database is never empty.
        # These tests set up their own starting state, so clear it first.
        ExchangeRate.objects.all().delete()
        # The module memoises for a minute; without this a value cached by an
        # earlier test would leak into this one.
        rates._forget()

    def tearDown(self):
        rates._forget()

    def seed(self, rate='12000', source='seeded', age=None):
        row = ExchangeRate.objects.create(
            base='AUD', quote='IDR', rate=Decimal(rate), source=source,
            fetched_at=timezone.now() - age if age else timezone.now(),
        )
        rates._forget()
        return row


class FetchRemoteTests(RateBase):
    def test_reads_the_primary_provider(self):
        with mock.patch('urllib.request.urlopen', fake_urlopen(payload_primary())):
            rate, source = rates.fetch_remote()
        self.assertEqual(rate, Decimal('12567.245815'))
        self.assertEqual(source, 'open.er-api.com')

    def test_falls_back_when_the_primary_is_unreachable(self):
        opener = fake_urlopen(
            urllib.error.URLError('connection refused'), payload_fallback(),
        )
        with mock.patch('urllib.request.urlopen', opener):
            rate, source = rates.fetch_remote()
        self.assertEqual(rate, Decimal('12621'))
        self.assertEqual(source, 'api.frankfurter.dev')

    def test_falls_back_when_the_primary_reports_an_error(self):
        error_body = {'result': 'error', 'error-type': 'unsupported-code'}
        opener = fake_urlopen(error_body, payload_fallback())
        with mock.patch('urllib.request.urlopen', opener):
            rate, _source = rates.fetch_remote()
        self.assertEqual(rate, Decimal('12621'))

    def test_falls_back_when_the_primary_changes_shape(self):
        # A provider dropping the key we read is indistinguishable from being
        # down, and must be treated the same way rather than raising KeyError.
        opener = fake_urlopen({'rates': {}}, payload_fallback())
        with mock.patch('urllib.request.urlopen', opener):
            rate, _source = rates.fetch_remote()
        self.assertEqual(rate, Decimal('12621'))

    def test_raises_only_when_every_provider_fails(self):
        opener = fake_urlopen(
            urllib.error.URLError('down'), urllib.error.URLError('also down'),
        )
        with mock.patch('urllib.request.urlopen', opener):
            with self.assertRaises(rates.RateFetchError) as caught:
                rates.fetch_remote()
        # Both hosts named, so the settings strip can say what actually failed.
        self.assertIn('open.er-api.com', str(caught.exception))
        self.assertIn('api.frankfurter.dev', str(caught.exception))

    def test_rejects_an_implausible_rate(self):
        """A provider returning USD-scale numbers for IDR would silently divide
        every figure on the site by a thousand. Refused at the door."""
        opener = fake_urlopen(payload_primary('0.65'), payload_fallback())
        with mock.patch('urllib.request.urlopen', opener):
            rate, source = rates.fetch_remote()
        self.assertEqual(source, 'api.frankfurter.dev')
        self.assertEqual(rate, Decimal('12621'))

    def test_rate_is_decimal_not_float(self):
        with mock.patch('urllib.request.urlopen', fake_urlopen(payload_primary())):
            rate, _source = rates.fetch_remote()
        self.assertIsInstance(rate, Decimal)


class RefreshTests(RateBase):
    def test_stores_the_fetched_rate(self):
        with mock.patch('urllib.request.urlopen', fake_urlopen(payload_primary())):
            row = rates.refresh(force=True)
        self.assertEqual(row.rate, Decimal('12567.245815'))
        self.assertEqual(row.source, 'open.er-api.com')
        self.assertEqual(row.last_error, '')
        self.assertEqual(ExchangeRate.objects.count(), 1)

    def test_a_failure_keeps_the_previous_rate(self):
        self.seed()
        with mock.patch.object(
            rates, 'fetch_remote', side_effect=rates.RateFetchError('no network'),
        ):
            row = rates.refresh()

        self.assertEqual(row.rate, Decimal('12000.000000'))
        self.assertEqual(row.source, 'seeded')
        self.assertEqual(row.last_error, 'no network')
        self.assertIsNotNone(row.last_attempt_at)

    def test_a_failure_does_not_make_a_stale_rate_look_fresh(self):
        old = self.seed(age=RATE_MAX_AGE * 3).fetched_at
        with mock.patch.object(
            rates, 'fetch_remote', side_effect=rates.RateFetchError('down'),
        ):
            row = rates.refresh()
        # fetched_at is when the rate was *obtained*, not when it was checked.
        self.assertEqual(row.fetched_at, old)
        self.assertTrue(row.needs_refresh)

    def test_a_manual_rate_survives_a_background_refresh(self):
        rates.set_manual(Decimal('13000'))
        with mock.patch('urllib.request.urlopen', fake_urlopen(payload_primary())):
            row = rates.refresh()
        self.assertEqual(row.rate, Decimal('13000.000000'))
        self.assertTrue(row.is_manual)

    def test_force_replaces_a_manual_rate(self):
        rates.set_manual(Decimal('13000'))
        with mock.patch('urllib.request.urlopen', fake_urlopen(payload_primary())):
            row = rates.refresh(force=True)
        self.assertEqual(row.rate, Decimal('12567.245815'))
        self.assertFalse(row.is_manual)


class CurrentTests(RateBase):
    @override_settings(EXCHANGE_RATE_FETCH_ENABLED=False)
    def test_returns_a_usable_rate_with_nothing_stored(self):
        self.assertFalse(ExchangeRate.objects.exists())
        row = rates.current()
        self.assertEqual(row.rate, rates.FALLBACK_RATE)
        # Unsaved: a built-in default must not masquerade as a fetched one.
        self.assertIsNone(row.pk)

    @override_settings(EXCHANGE_RATE_FETCH_ENABLED=False)
    def test_does_not_fetch_when_disabled(self):
        with mock.patch.object(rates, 'fetch_remote') as fetch:
            rates.current()
        fetch.assert_not_called()

    @override_settings(EXCHANGE_RATE_FETCH_ENABLED=True)
    def test_refreshes_a_stale_rate(self):
        self.seed(age=RATE_MAX_AGE * 2)
        with mock.patch('urllib.request.urlopen', fake_urlopen(payload_primary())):
            row = rates.current()
        self.assertEqual(row.rate, Decimal('12567.245815'))

    @override_settings(EXCHANGE_RATE_FETCH_ENABLED=True)
    def test_leaves_a_fresh_rate_alone(self):
        self.seed()
        with mock.patch.object(rates, 'fetch_remote') as fetch:
            row = rates.current()
        fetch.assert_not_called()
        self.assertEqual(row.rate, Decimal('12000.000000'))

    @override_settings(EXCHANGE_RATE_FETCH_ENABLED=False)
    def test_memoises_so_a_page_of_figures_costs_one_query(self):
        self.seed()
        rates.current()                      # warms the memo
        with self.assertNumQueries(0):
            for _ in range(20):
                rates.current()

    @override_settings(EXCHANGE_RATE_FETCH_ENABLED=True)
    def test_never_raises_when_the_network_is_gone(self):
        with mock.patch(
            'urllib.request.urlopen', side_effect=urllib.error.URLError('gone'),
        ):
            row = rates.current()
        self.assertGreater(row.rate, 0)


class ToIdrTests(RateBase):
    def setUp(self):
        super().setUp()
        self.seed('12621')

    @override_settings(EXCHANGE_RATE_FETCH_ENABLED=False)
    def test_converts(self):
        self.assertEqual(rates.to_idr(Decimal('250')), Decimal('3155250'))

    @override_settings(EXCHANGE_RATE_FETCH_ENABLED=False)
    def test_rounds_to_whole_rupiah(self):
        # Sub-rupiah amounts are not real money, and two decimal places would
        # claim a precision the rate itself does not have.
        result = rates.to_idr(Decimal('0.07'))
        self.assertEqual(result, Decimal('883'))
        self.assertEqual(result.as_tuple().exponent, 0)

    @override_settings(EXCHANGE_RATE_FETCH_ENABLED=False)
    def test_stays_decimal(self):
        self.assertIsInstance(rates.to_idr(Decimal('1')), Decimal)

    @override_settings(EXCHANGE_RATE_FETCH_ENABLED=False)
    def test_none_in_none_out(self):
        self.assertIsNone(rates.to_idr(None))

    @override_settings(EXCHANGE_RATE_FETCH_ENABLED=False)
    def test_junk_does_not_raise(self):
        self.assertIsNone(rates.to_idr('not a number'))


class StalenessTests(SimpleTestCase):
    def make(self, **kwargs):
        defaults = {
            'base': 'AUD', 'quote': 'IDR', 'rate': Decimal('12621'),
            'source': 'open.er-api.com', 'fetched_at': timezone.now(),
        }
        return ExchangeRate(**{**defaults, **kwargs})

    def test_fresh_is_neither_stale_nor_due(self):
        row = self.make()
        self.assertFalse(row.is_stale)
        self.assertFalse(row.needs_refresh)

    def test_old_is_both(self):
        row = self.make(fetched_at=timezone.now() - RATE_MAX_AGE * 4)
        self.assertTrue(row.is_stale)
        self.assertTrue(row.needs_refresh)

    def test_a_manual_rate_never_goes_stale(self):
        # It is whatever the user decided it is; nagging about it would be
        # nagging about their own choice.
        row = self.make(source='manual', fetched_at=timezone.now() - RATE_MAX_AGE * 9)
        self.assertFalse(row.is_stale)
        self.assertFalse(row.needs_refresh)
