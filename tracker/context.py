"""Template context available on every page.

The exchange rate goes here rather than into each view because two unrelated
things need it: the rate strip on the dashboard, and the live "= Rp ..." hint
under the amount input on the transaction form. Threading it through both view
paths by hand would mean a new view could forget it and silently lose the hint.

`rates.current()` is memoised for a minute, so this costs at most one query per
minute however many pages are rendered.
"""

from . import rates


def fx(request):
    row = rates.current()
    return {
        'fx': row,
        # A plain string for JavaScript to parse: the client-side hint needs the
        # number, and Decimal has no JSON representation.
        'fx_rate_js': f'{row.rate:f}',
    }
