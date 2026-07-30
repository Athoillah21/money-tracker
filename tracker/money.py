"""Money formatting and parsing, for both currencies this app shows.

**Australian dollars are the base.** Amounts are entered, stored, and displayed
in AUD; the rupiah figure beside them is a conversion (see ``rates.py``), never
a separate stored number.

Two opposite separator conventions live in here, which is the whole reason this
module exists rather than leaning on Django's locale formatting:

* Australian: comma for thousands, dot for decimals -- ``1,840.00``
* Indonesian: dot for thousands, comma for decimals -- ``1.840,00``

So ``1.500`` means 1.5 to ``parse_aud`` and 1500 to ``parse_rupiah``. They are
deliberately separate functions; do not try to merge them behind a flag.

Amounts are stored as ``Decimal`` with two places. AUD always shows both places
because cents are real money there; rupiah hides them when zero, because
sub-rupiah amounts are not a thing in practice.
"""

from decimal import Decimal, InvalidOperation

ZERO = Decimal('0')
CENTS = Decimal('0.01')

# A non-breaking space between "Rp" and the digits, so a narrow phone column
# can never wrap the symbol onto its own line away from its amount. Spelled as
# an escape rather than a literal, because an invisible character in a string
# is a trap for whoever edits this next.
NBSP = '\u00a0'

# "A$" rather than a bare "$", so a page that also shows rupiah never leaves
# the reader guessing which dollar is meant.
AUD_SYMBOL = 'A$'


def _to_decimal(amount):
    """Coerce whatever a caller passed into a Decimal, or None if it cannot be.

    Formatters are called straight from templates, where a missing value is
    ordinary, so this never raises -- callers render '-' instead.
    """
    if amount is None:
        return ZERO
    if isinstance(amount, Decimal):
        return amount
    try:
        return Decimal(str(amount))
    except (InvalidOperation, ValueError):
        return None


# ------------------------------------------------------------ Australian dollars

def format_aud(amount, with_symbol=True, signed=False):
    """Format a Decimal as ``A$ 1,840.00``.

    Both decimal places always show. Unlike rupiah, a trailing ",00" is not
    clutter here -- an amount without cents reads as a rounded figure, and this
    app tracks real balances.
    """
    amount = _to_decimal(amount)
    if amount is None:
        return '-'

    negative = amount < 0
    amount = abs(amount).quantize(CENTS)

    digits = f'{amount:,.2f}'

    prefix = f'{AUD_SYMBOL}{NBSP}' if with_symbol else ''
    if negative:
        return f'-{prefix}{digits}'
    if signed:
        return f'+{prefix}{digits}'
    return f'{prefix}{digits}'


def format_aud_compact(amount):
    """Short form for chart axis ticks and the donut centre: 1.8k / 240 / 1.2m.

    Same job as ``format_compact`` but in the Australian convention, so a dot
    is the decimal point and the magnitude suffixes are k/m rather than rb/jt.
    """
    amount = _to_decimal(amount)
    if amount is None:
        return '0'
    value = abs(amount)
    sign = '-' if amount < 0 else ''

    if value >= 1_000_000:
        return f'{sign}{_trim_aud(value / 1_000_000)}m'
    if value >= 1_000:
        return f'{sign}{_trim_aud(value / 1_000)}k'
    # Under a thousand the cents still matter, but only when there are any --
    # an axis tick reading "240.00" wastes three characters on a phone.
    whole = value.quantize(CENTS)
    if whole == whole.to_integral_value():
        return f'{sign}{int(whole)}'
    return f'{sign}{whole:.2f}'


def _trim_aud(value):
    """One decimal place, dot separator, and no trailing ".0"."""
    text = f'{value:.1f}'
    if text.endswith('.0'):
        text = text[:-2]
    return text


def parse_aud(raw):
    """Parse an AUD amount the way someone would actually type it.

    Accepts ``250``, ``250.5``, ``1840.00``, ``1,840.00``, ``A$1,840.00`` and
    spaced variants.

    ``1.500.000`` is **rejected** rather than read as 1500000. That string is
    rupiah, and this app used to store rupiah -- silently accepting it would
    turn a A$1.50 entry into A$1,500,000 with nothing on screen to reveal it.
    A hard error is the only safe reading.
    """
    if raw is None:
        raise ValueError('No amount given.')
    if isinstance(raw, Decimal):
        return raw
    if isinstance(raw, (int, float)):
        return Decimal(str(raw))

    text = str(raw).strip()
    for junk in (AUD_SYMBOL, 'AUD', 'aud', '$', ' ', NBSP, '_'):
        text = text.replace(junk, '')
    if not text:
        raise ValueError('No amount given.')

    negative = text.startswith('-')
    text = text.lstrip('+-')

    # Commas group thousands and are simply dropped; a dot is the decimal
    # point, so more than one of them is not a number in this convention.
    text = text.replace(',', '')
    if text.count('.') > 1:
        raise ValueError(
            f'"{raw}" looks like a rupiah amount. Enter Australian dollars, '
            f'like 1840.00 or 1,840.00.'
        )

    if not text or not text.replace('.', '').isdigit():
        raise ValueError(f'"{raw}" is not a valid amount.')

    try:
        value = Decimal(text)
    except InvalidOperation:
        raise ValueError(f'"{raw}" is not a valid amount.') from None

    return -value if negative else value


# ------------------------------------------------------------------- rupiah

def format_rupiah(amount, with_symbol=True, signed=False):
    """Format a Decimal as ``Rp 1.500.000``.

    Cents appear only when non-zero, so ordinary amounts stay uncluttered but
    a 1.500,50 value is never silently rounded away on screen.
    """
    amount = _to_decimal(amount)
    if amount is None:
        return '-'

    negative = amount < 0
    amount = abs(amount)

    whole = int(amount)
    cents = (amount - whole).quantize(Decimal('0.01'))

    digits = f'{whole:,}'.replace(',', '.')
    if cents > 0:
        digits = f'{digits},{str(cents).split(".")[1]}'

    prefix = f'Rp{NBSP}' if with_symbol else ''
    if negative:
        return f'-{prefix}{digits}'
    if signed:
        return f'+{prefix}{digits}'
    return f'{prefix}{digits}'


def format_compact(amount):
    """Short form for chart axis ticks: 1,5jt / 250rb / 0.

    Axis labels have to fit in a few characters on a phone; the full
    ``Rp 1.500.000`` would collide with its neighbours.
    """
    if amount is None:
        return '0'
    value = float(abs(amount))
    sign = '-' if amount < 0 else ''

    if value >= 1_000_000_000:
        return f'{sign}{_trim(value / 1_000_000_000)}m'
    if value >= 1_000_000:
        return f'{sign}{_trim(value / 1_000_000)}jt'
    if value >= 1_000:
        return f'{sign}{_trim(value / 1_000)}rb'
    return f'{sign}{int(value)}'


def _trim(value):
    """One decimal place, comma separator, and no trailing ",0"."""
    text = f'{value:.1f}'
    if text.endswith('.0'):
        text = text[:-2]
    return text.replace('.', ',')


def parse_rupiah(raw):
    """Parse what a person would actually type into a Decimal.

    Accepts ``1.500.000``, ``1500000``, ``1.500.000,50``, ``1500000.50``,
    ``Rp 1.500.000`` and spaced variants. Raises ValueError on anything else.

    The ambiguous case is a single separator, e.g. ``1.500``. It is read as a
    thousands separator (1500), because in a rupiah app that is overwhelmingly
    the intent -- 1,5 rupiah is not a real amount.
    """
    if raw is None:
        raise ValueError('No amount given.')
    if isinstance(raw, Decimal):
        return raw
    if isinstance(raw, (int, float)):
        return Decimal(str(raw))

    text = str(raw).strip()
    # NBSP is stripped as well as a plain space, so an amount copied straight
    # back out of this app's own display parses cleanly.
    for junk in ('Rp', 'rp', 'RP', ' ', NBSP, '_'):
        text = text.replace(junk, '')
    if not text:
        raise ValueError('No amount given.')

    negative = text.startswith('-')
    text = text.lstrip('+-')

    has_dot = '.' in text
    has_comma = ',' in text

    if has_dot and has_comma:
        # Whichever appears last is the decimal separator.
        if text.rfind(',') > text.rfind('.'):
            text = text.replace('.', '').replace(',', '.')
        else:
            text = text.replace(',', '')
    elif has_comma:
        # A comma is the decimal separator unless it is grouping digits
        # in threes, as in "1,500,000".
        parts = text.split(',')
        if len(parts) > 2 or (len(parts) == 2 and len(parts[1]) == 3):
            text = text.replace(',', '')
        else:
            text = text.replace(',', '.')
    elif has_dot:
        parts = text.split('.')
        # "1.500" or "1.500.000" is grouping; "1500.50" is a decimal.
        if len(parts) > 2 or (len(parts) == 2 and len(parts[1]) == 3):
            text = text.replace('.', '')

    if not text or not text.replace('.', '').isdigit():
        raise ValueError(f'"{raw}" is not a valid amount.')

    try:
        value = Decimal(text)
    except InvalidOperation:
        raise ValueError(f'"{raw}" is not a valid amount.') from None

    return -value if negative else value
