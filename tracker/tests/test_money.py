"""Money formatting and parsing, in both currencies.

Parsing gets the most attention here: it is the one place a person's typing
becomes a number, so a wrong guess silently records the wrong amount. The two
conventions read the same characters oppositely -- "1.500" is 1.5 dollars and
1500 rupiah -- so the boundary between them is tested hardest of all.
"""

from decimal import Decimal

from django.test import SimpleTestCase

from tracker.money import (
    NBSP, format_aud, format_aud_compact, format_compact, format_rupiah,
    parse_aud, parse_rupiah,
)


class FormatRupiahTests(SimpleTestCase):
    def test_symbol_is_joined_by_a_non_breaking_space(self):
        # Deliberate: a narrow phone column must never wrap "Rp" onto its own
        # line, separated from the number it labels.
        self.assertEqual(format_rupiah(Decimal('500')), f'Rp{NBSP}500')
        self.assertNotIn(' ', format_rupiah(Decimal('500')))

    def test_groups_thousands_with_dots(self):
        self.assertEqual(format_rupiah(Decimal('1500000')), f'Rp{NBSP}1.500.000')

    def test_zero(self):
        self.assertEqual(format_rupiah(Decimal('0')), f'Rp{NBSP}0')
        self.assertEqual(format_rupiah(None), f'Rp{NBSP}0')

    def test_cents_shown_only_when_present(self):
        self.assertEqual(format_rupiah(Decimal('1500.00')), f'Rp{NBSP}1.500')
        self.assertEqual(format_rupiah(Decimal('1500.50')), f'Rp{NBSP}1.500,50')

    def test_negative_puts_sign_before_symbol(self):
        self.assertEqual(format_rupiah(Decimal('-2500')), f'-Rp{NBSP}2.500')

    def test_signed_marks_positive(self):
        self.assertEqual(
            format_rupiah(Decimal('2500'), signed=True), f'+Rp{NBSP}2.500',
        )
        # A negative number keeps its own sign rather than gaining a second one.
        self.assertEqual(
            format_rupiah(Decimal('-2500'), signed=True), f'-Rp{NBSP}2.500',
        )

    def test_without_symbol(self):
        self.assertEqual(
            format_rupiah(Decimal('1500000'), with_symbol=False), '1.500.000',
        )

    def test_billions(self):
        self.assertEqual(
            format_rupiah(Decimal('12345678900')), f'Rp{NBSP}12.345.678.900',
        )


class FormatCompactTests(SimpleTestCase):
    def test_scales(self):
        self.assertEqual(format_compact(Decimal('0')), '0')
        self.assertEqual(format_compact(Decimal('750')), '750')
        self.assertEqual(format_compact(Decimal('25000')), '25rb')
        self.assertEqual(format_compact(Decimal('1500000')), '1,5jt')
        self.assertEqual(format_compact(Decimal('2000000')), '2jt')
        self.assertEqual(format_compact(Decimal('3400000000')), '3,4m')

    def test_negative(self):
        self.assertEqual(format_compact(Decimal('-1500000')), '-1,5jt')


class ParseRupiahTests(SimpleTestCase):
    def test_plain_digits(self):
        self.assertEqual(parse_rupiah('1500000'), Decimal('1500000'))

    def test_dot_grouping(self):
        self.assertEqual(parse_rupiah('1.500.000'), Decimal('1500000'))

    def test_comma_grouping(self):
        self.assertEqual(parse_rupiah('1,500,000'), Decimal('1500000'))

    def test_indonesian_decimal_comma(self):
        self.assertEqual(parse_rupiah('1.500.000,50'), Decimal('1500000.50'))

    def test_english_decimal_dot(self):
        self.assertEqual(parse_rupiah('1500000.50'), Decimal('1500000.50'))

    def test_single_dot_with_three_digits_is_grouping(self):
        # The ambiguous case. "1.500" means fifteen hundred rupiah, not 1.5 --
        # a 1,5-rupiah amount is not a real thing.
        self.assertEqual(parse_rupiah('1.500'), Decimal('1500'))

    def test_single_comma_with_two_digits_is_decimal(self):
        self.assertEqual(parse_rupiah('1500,25'), Decimal('1500.25'))

    def test_strips_currency_prefix_and_spaces(self):
        self.assertEqual(parse_rupiah('Rp 1.500.000'), Decimal('1500000'))
        self.assertEqual(parse_rupiah('  rp1500000  '), Decimal('1500000'))

    def test_accepts_the_apps_own_display_output(self):
        # Copying a figure off the screen and pasting it back must work, which
        # means tolerating the non-breaking space the display uses.
        self.assertEqual(
            parse_rupiah(format_rupiah(Decimal('1500000'))), Decimal('1500000'),
        )

    def test_negative(self):
        self.assertEqual(parse_rupiah('-1.500.000'), Decimal('-1500000'))

    def test_passes_through_numbers(self):
        self.assertEqual(parse_rupiah(Decimal('42')), Decimal('42'))
        self.assertEqual(parse_rupiah(1500), Decimal('1500'))

    def test_rejects_junk(self):
        for bad in ('', '   ', 'abc', 'Rp', '1.2.3.4abc', None, '12,34,56,78x'):
            with self.subTest(value=bad):
                with self.assertRaises(ValueError):
                    parse_rupiah(bad)

    def test_round_trip_through_display_format(self):
        # Whatever the app prints, it must be able to read back -- otherwise
        # editing a transaction would corrupt its amount.
        for value in ('1500000', '999', '1500000.50', '12345678900'):
            with self.subTest(value=value):
                original = Decimal(value)
                shown = format_rupiah(original, with_symbol=False)
                self.assertEqual(parse_rupiah(shown), original)


class FormatAudTests(SimpleTestCase):
    def test_symbol_is_joined_by_a_non_breaking_space(self):
        self.assertEqual(format_aud(Decimal('500')), f'A${NBSP}500.00')
        self.assertNotIn(' ', format_aud(Decimal('500')))

    def test_thousands_use_commas_and_decimals_use_a_dot(self):
        # The opposite of the rupiah convention, which is the whole reason the
        # two formatters exist separately.
        self.assertEqual(
            format_aud(Decimal('1840.50'), with_symbol=False), '1,840.50',
        )
        self.assertEqual(
            format_aud(Decimal('1234567.89'), with_symbol=False), '1,234,567.89',
        )

    def test_cents_always_show(self):
        # Unlike rupiah: a dollar figure without cents reads as rounded, and
        # this app tracks real balances.
        self.assertEqual(format_aud(Decimal('250')), f'A${NBSP}250.00')
        self.assertEqual(format_aud(Decimal('0')), f'A${NBSP}0.00')

    def test_negative_puts_the_sign_before_the_symbol(self):
        self.assertEqual(format_aud(Decimal('-2500.5')), f'-A${NBSP}2,500.50')

    def test_signed_shows_a_plus(self):
        self.assertEqual(
            format_aud(Decimal('2500'), signed=True), f'+A${NBSP}2,500.00',
        )
        # A negative stays negative; `signed` must not force a plus onto it.
        self.assertEqual(
            format_aud(Decimal('-2500'), signed=True), f'-A${NBSP}2,500.00',
        )

    def test_none_and_junk_do_not_raise(self):
        # These render straight from templates, where a missing value is
        # ordinary and an exception would take the whole page down.
        self.assertEqual(format_aud(None), f'A${NBSP}0.00')
        self.assertEqual(format_aud('not a number'), '-')

    def test_compact_uses_k_and_m(self):
        self.assertEqual(format_aud_compact(Decimal('1840')), '1.8k')
        self.assertEqual(format_aud_compact(Decimal('1200000')), '1.2m')
        self.assertEqual(format_aud_compact(Decimal('240')), '240')
        self.assertEqual(format_aud_compact(Decimal('240.50')), '240.50')
        self.assertEqual(format_aud_compact(Decimal('0')), '0')
        self.assertEqual(format_aud_compact(Decimal('-2500')), '-2.5k')

    def test_compact_drops_a_trailing_zero_decimal(self):
        self.assertEqual(format_aud_compact(Decimal('2000')), '2k')


class ParseAudTests(SimpleTestCase):
    def test_plain_and_decimal_forms(self):
        self.assertEqual(parse_aud('250'), Decimal('250'))
        self.assertEqual(parse_aud('250.50'), Decimal('250.50'))

    def test_commas_group_thousands(self):
        self.assertEqual(parse_aud('1,840.00'), Decimal('1840.00'))
        self.assertEqual(parse_aud('1,234,567.89'), Decimal('1234567.89'))

    def test_a_lone_dot_is_the_decimal_point(self):
        """The inverse of parse_rupiah, which reads "1.500" as 1500."""
        self.assertEqual(parse_aud('1.500'), Decimal('1.500'))
        self.assertEqual(parse_rupiah('1.500'), Decimal('1500'))

    def test_symbols_and_spacing_are_stripped(self):
        self.assertEqual(parse_aud('A$1,840.00'), Decimal('1840.00'))
        self.assertEqual(parse_aud('$1840'), Decimal('1840'))
        self.assertEqual(parse_aud('  AUD 1840  '), Decimal('1840'))
        self.assertEqual(parse_aud(f'A${NBSP}1,840.00'), Decimal('1840.00'))

    def test_negative(self):
        self.assertEqual(parse_aud('-99.99'), Decimal('-99.99'))

    def test_passes_through_numbers(self):
        self.assertEqual(parse_aud(Decimal('42')), Decimal('42'))
        self.assertEqual(parse_aud(1500), Decimal('1500'))

    def test_rejects_a_rupiah_amount_by_name(self):
        """The dangerous input: 1.500.000 is A$1.50 in rupiah, or 1.5 million
        dollars if the dots were read as grouping. Neither guess is safe, so it
        is refused -- and the message says why, because someone retyping an old
        habit needs to know the convention changed."""
        with self.assertRaises(ValueError) as caught:
            parse_aud('1.500.000')
        self.assertIn('rupiah', str(caught.exception))

    def test_rejects_junk(self):
        for bad in ('', '   ', 'abc', 'A$', '1.2.3', None, '12x34'):
            with self.subTest(value=bad):
                with self.assertRaises(ValueError):
                    parse_aud(bad)

    def test_round_trip_through_display_format(self):
        for value in ('1840.50', '0.01', '1234567.89', '999'):
            with self.subTest(value=value):
                original = Decimal(value)
                shown = format_aud(original, with_symbol=False)
                self.assertEqual(parse_aud(shown), original.quantize(Decimal('0.01')))
