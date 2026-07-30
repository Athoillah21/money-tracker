"""Template filters for money and chart helpers.

Amounts are Australian dollars, so the primary filters are named for their role
(`money`) rather than for a currency. The `idr` filters take the same AUD value
and convert it -- the rupiah figure is always derived, never passed in already
converted, so a template cannot accidentally show a stale conversion.

The old `rupiah` filters are gone rather than aliased. Keeping them would have
meant one missed call site rendering an AUD number behind an "Rp" prefix, which
is exactly the bug this rename exists to make impossible.
"""

from django import template

from .. import rates
from ..money import (
    format_aud, format_aud_compact, format_compact, format_rupiah,
)

register = template.Library()


# ------------------------------------------------------- primary (Australian)

@register.filter(name='money')
def money(value):
    """``{{ txn.amount|money }}`` -> ``A$ 1,840.00``"""
    return format_aud(value)


@register.filter(name='money_plain')
def money_plain(value):
    """Digits only, no ``A$`` prefix -- for tight table columns."""
    return format_aud(value, with_symbol=False)


@register.filter(name='money_signed')
def money_signed(value):
    """Always shows a sign, so a net figure reads as surplus or deficit."""
    return format_aud(value, signed=True)


@register.filter(name='money_compact')
def money_compact(value):
    """``1840`` -> ``1.8k``, for chart axis ticks."""
    return format_aud_compact(value)


# --------------------------------------------------------- secondary (rupiah)

@register.filter(name='idr')
def idr(value):
    """``{{ txn.amount|idr }}`` -> ``Rp 23.223.000``, converted at today's rate."""
    return format_rupiah(rates.to_idr(value))


@register.filter(name='idr_compact')
def idr_compact(value):
    """The converted figure in axis form: ``23jt``."""
    return format_compact(rates.to_idr(value))


# ------------------------------------------------------------------- querystring

@register.simple_tag(takes_context=True)
def query_replace(context, **kwargs):
    """Rebuild the current query string with some parameters replaced.

    Lets a filter link change one parameter while preserving the others, so
    switching day/week/month does not silently reset the date range.
    """
    params = context['request'].GET.copy()
    for key, value in kwargs.items():
        if value in (None, ''):
            params.pop(key, None)
        else:
            params[key] = value
    params.pop('page', None)
    encoded = params.urlencode()
    return f'?{encoded}' if encoded else '?'


@register.simple_tag(takes_context=True)
def query_page(context, page):
    """Same as above but only for the page number, used by the paginator."""
    params = context['request'].GET.copy()
    params['page'] = page
    return f'?{params.urlencode()}'
