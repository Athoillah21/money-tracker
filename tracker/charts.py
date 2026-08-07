"""Chart geometry, computed in Python and drawn as inline SVG.

Why hand-rolled instead of a charting library: the three forms this app needs
are geometrically simple, and computing them here keeps the app working with no
network access and no build step. It also means the marks follow the house
visualisation rules exactly -- thin bars, 4px rounded data-ends anchored to the
baseline, a 2px gap between adjacent fills, recessive gridlines -- rather than
fighting a library's defaults.

These functions return plain dicts of numbers and strings. The templates only
place them; no arithmetic happens in template syntax.

Colour roles:
  * The trend chart is a **polarity** pair -- money in versus money out -- so it
    uses the diverging blue/red poles.
  * The category breakdown is **identity**: one arc per category, coloured by
    that category's own palette slot. The slots are a fixed, colourblind-checked
    set rather than freeform hex, and a gap between arcs keeps two neighbours
    apart even if the same swatch were picked twice.
"""

import math
from decimal import Decimal

from .money import format_aud, format_aud_compact

ZERO = Decimal('0')

# Diverging poles for the income-vs-expense pair. Kept here only for reference:
# the marks are styled by class so the stylesheet can swap in dark-surface
# steps. Both pairs are validated for colourblind separation in both modes.
INCOME_COLOR = '#2a78d6'
EXPENSE_COLOR = '#e34948'

# Donut arc spacing, in pixels of arc length.
#
# Colours are NOT baked in here. Marks carry a `slot-N` class and the stylesheet
# supplies the hex per theme, because a colour chosen on the server cannot know
# whether the viewer is in light or dark mode -- and the dark palette is a
# separately chosen set of hues, not an inversion of the light one.
SLICE_GAP = 2.0
MIN_ARC = 3.0

# A period where something actually happened must never draw as nothing. Same
# reasoning as MIN_ARC: rounding a real movement down to zero pixels tells the
# reader the opposite of the truth.
MIN_BAR = 2.0


def _column_path(x, y, width, height, radius=4.0):
    """A column with rounded top corners and a square base.

    Rounding all four corners would lift the bar visually off the baseline;
    rounding only the top keeps it anchored. The radius is clamped so a short
    bar degrades to a smaller curve instead of drawing a lens shape.
    """
    r = min(radius, height, width / 2)
    bottom = y + height
    return (
        f'M{x:.2f},{bottom:.2f}'
        f'L{x:.2f},{y + r:.2f}'
        f'Q{x:.2f},{y:.2f} {x + r:.2f},{y:.2f}'
        f'L{x + width - r:.2f},{y:.2f}'
        f'Q{x + width:.2f},{y:.2f} {x + width:.2f},{y + r:.2f}'
        f'L{x + width:.2f},{bottom:.2f}Z'
    )


def _column_path_down(x, y, width, height, radius=4.0):
    """A column hanging below the axis: rounded bottom, square top.

    The mirror of ``_column_path``. Rounding the end away from the axis is what
    keeps a bar anchored to it; rounding the joined end would lift it off.
    """
    r = min(radius, height, width / 2)
    bottom = y + height
    return (
        f'M{x:.2f},{y:.2f}'
        f'L{x:.2f},{bottom - r:.2f}'
        f'Q{x:.2f},{bottom:.2f} {x + r:.2f},{bottom:.2f}'
        f'L{x + width - r:.2f},{bottom:.2f}'
        f'Q{x + width:.2f},{bottom:.2f} {x + width:.2f},{bottom - r:.2f}'
        f'L{x + width:.2f},{y:.2f}Z'
    )


def _nice_ceiling(value):
    """Round an axis maximum up to a readable 1 / 2 / 2.5 / 5 x 10^n step.

    Without this the top gridline lands on something like 8.437.219, which is
    noise -- the reader wants to compare against a round number.
    """
    if value <= 0:
        return Decimal('1')
    value = Decimal(value)
    exponent = len(str(int(value))) - 1
    magnitude = Decimal(10) ** exponent
    normalised = value / magnitude
    for step in (Decimal('1'), Decimal('1.5'), Decimal('2'), Decimal('2.5'),
                 Decimal('3'), Decimal('4'), Decimal('5'), Decimal('7.5')):
        if normalised <= step:
            return step * magnitude
    return Decimal(10) * magnitude


def trend_chart(series, period, width=760, height=260):
    """Grouped columns: income beside expense, one pair per bucket.

    The SVG uses a fixed viewBox and scales to its container, so the same
    geometry works on a phone and a desktop without recomputing.
    """
    pad_left, pad_right = 56, 12
    pad_top, pad_bottom = 16, 34
    plot_width = width - pad_left - pad_right
    plot_height = height - pad_top - pad_bottom

    peak = ZERO
    for row in series:
        peak = max(peak, row['income'], row['expense'])
    axis_max = _nice_ceiling(peak)

    # Four intervals give five gridlines including zero -- enough to read a
    # value off, few enough not to stripe the plot.
    tick_count = 4
    ticks = []
    for index in range(tick_count + 1):
        value = axis_max * Decimal(index) / Decimal(tick_count)
        ticks.append({
            'value': value,
            'label': format_aud_compact(value),
            'y': round(pad_top + plot_height - (plot_height * index / tick_count), 2),
        })

    count = max(len(series), 1)
    slot_width = plot_width / count
    # Thin marks: the pair occupies at most 62% of its slot, so bars from
    # neighbouring buckets never touch and the grouping stays readable.
    pair_width = min(slot_width * 0.62, 44.0)
    gap = 2.0  # the 2px surface gap between the two fills
    bar_width = max((pair_width - gap) / 2, 2.0)

    # A dense daily chart cannot label every column, so thin the labels to a
    # readable number instead of overlapping them.
    label_step = max(1, count // 12 + (1 if count % 12 else 0))

    bars = []
    for index, row in enumerate(series):
        slot_center = pad_left + slot_width * (index + 0.5)
        pair_left = slot_center - pair_width / 2
        entry = {
            'label': row['label'],
            'label_long': row['label_long'],
            'show_label': index % label_step == 0 or index == count - 1,
            'label_x': round(slot_center, 2),
            'income': row['income'],
            'expense': row['expense'],
            'net': row['net'],
            'income_text': format_aud(row['income']),
            'expense_text': format_aud(row['expense']),
            'net_text': format_aud(row['net']),
            'hover_x': round(pad_left + slot_width * index, 2),
            'hover_width': round(slot_width, 2),
        }
        for key, value, offset in (
            ('income', row['income'], 0.0),
            ('expense', row['expense'], bar_width + gap),
        ):
            ratio = float(value / axis_max) if axis_max else 0.0
            bar_height = plot_height * min(ratio, 1.0)
            bar_x = pair_left + offset
            bar_y = pad_top + plot_height - bar_height
            entry[f'{key}_bar'] = {
                # Zero-value bars are omitted rather than drawn 0px tall, which
                # would render as a stray rounded cap sitting on the axis.
                'visible': bar_height > 0.5,
                'path': _column_path(bar_x, bar_y, bar_width, bar_height),
            }
        bars.append(entry)

    return {
        'width': width,
        'height': height,
        'plot_left': pad_left,
        'plot_top': pad_top,
        'plot_width': round(plot_width, 2),
        'plot_height': round(plot_height, 2),
        'baseline_y': round(pad_top + plot_height, 2),
        'label_y': round(pad_top + plot_height + 20, 2),
        'ticks': ticks,
        'bars': bars,
        'axis_max': axis_max,
        'income_color': INCOME_COLOR,
        'expense_color': EXPENSE_COLOR,
        'empty': not series or peak == ZERO,
        'period': period,
    }


def _slice_arcs(rows, total, circumference, count):
    """Arc length per slice, summing with the gaps to exactly one full ring.

    Flooring a tiny slice at MIN_ARC borrows length that the ring does not
    have, and the debt lands on the last slice: it wraps past twelve o'clock
    and overlaps the first one. So the borrowed length is paid back by the
    slices big enough to spare it, in proportion to their size -- the visible
    error is spread across the large arcs instead of being concentrated into
    one overlapping seam.
    """
    if count == 1:
        return [circumference]

    available = circumference - SLICE_GAP * count
    arcs = [
        max(available * (float(row['total'] / total) if total else 0.0), MIN_ARC)
        for row in rows
    ]

    excess = sum(arcs) - available
    if excess <= 0:
        return arcs

    # Only slices above the floor can give length back; shrinking one that is
    # already at the floor would undo the very thing the floor is for.
    spare = sum(arc - MIN_ARC for arc in arcs if arc > MIN_ARC)
    if spare <= 0:
        return arcs
    return [
        arc - excess * (arc - MIN_ARC) / spare if arc > MIN_ARC else arc
        for arc in arcs
    ]


def donut(rows, size=196, thickness=26):
    """A ring of proportional arcs, largest first, with a ranked legend.

    Geometry is done with stroke dashes rather than arc paths: each slice is a
    full circle whose stroke is dashed to show only its share, offset by
    everything before it. Far less trigonometry than an ``A`` path command, and
    no risk of the large-arc flag being wrong on a slice over half the ring.

    Three cases have to be handled or the ring lies about the data:

    * **One slice.** Dashing a full circle leaves a visible seam where the dash
      meets its own start, which reads as a second tiny category. Signalled as
      ``single`` so the template draws a plain ring instead.
    * **Tiny slices.** A 0.3% category rounds to under a pixel of arc and
      disappears, while its row is still in the legend. Each arc is floored at
      ``MIN_ARC`` -- the same reasoning as the 3px floor on the old bars.
    * **Adjacent slices.** Without a gap two neighbours merge into one wedge.
      ``SLICE_GAP`` is taken out of every arc, matching the 2px surface gap the
      trend chart already uses between its paired bars.

    Colour comes from each category's own palette slot rather than a
    sequential ramp. Five ramp steps cannot separate eight neighbouring arcs,
    and unlike bars -- which are separated by position and carry their own
    label -- touching arcs of the same shade genuinely merge. The slots are a
    fixed, colourblind-checked set, and the gap plus the named legend row keep
    even two identically-coloured neighbours readable.
    """
    if not rows:
        return {'empty': True, 'slices': [], 'size': size, 'thickness': thickness}

    radius = (size - thickness) / 2
    circumference = 2 * math.pi * radius
    total = sum((row['total'] for row in rows), ZERO)
    count = len(rows)

    arcs = _slice_arcs(rows, total, circumference, count)

    peak = max((row['total'] for row in rows), default=ZERO)
    slices = []
    cursor = 0.0
    for index, row in enumerate(rows):
        arc = arcs[index]
        bar_ratio = float(row['total'] / peak) if peak else 0.0
        slices.append({
            'index': index,
            'name': row['name'],
            'total': row['total'],
            'total_text': format_aud(row['total']),
            'share': row['share'],
            'share_text': f'{row["share"]:.0f}%',
            'color_slot': row['color_slot'] or 'other',
            'is_other': row['color_slot'] is None,
            'dash': round(arc, 2),
            'gap': round(circumference - arc, 2),
            # Negative, because SVG counts dashoffset backwards along the path.
            'offset': round(-cursor, 2),
            # The legend keeps a magnitude track, so "by how much" is still
            # readable at a glance without decoding arc angles.
            'percent': round(max(bar_ratio * 100, 1.0), 2),
        })
        cursor += arc + (SLICE_GAP if count > 1 else 0.0)

    return {
        'empty': False,
        'slices': slices,
        'single': count == 1,
        'count': count,
        'size': size,
        'center': round(size / 2, 2),
        'radius': round(radius, 2),
        'thickness': thickness,
        'circumference': round(circumference, 2),
        'total': total,
        'total_text': format_aud(total),
        'total_compact': format_aud_compact(total),
    }


def _axis_range(floor, peak, tick_count=4):
    """Axis bounds that always include zero and put it *on* a gridline.

    A running balance can go negative, so unlike every other chart here the
    bottom of the plot is not necessarily zero. Zero has to land exactly on a
    tick, or break-even sits between gridlines and cannot be read off.

    Both directions are sized from a magnitude, never a signed value:
    ``_nice_ceiling`` takes ``len(str(int(value)))``, so handing it -500 would
    measure the minus sign as a digit and return the wrong decade.

    Returns ``(axis_min, axis_max, step)`` with ``axis_min <= 0 <= axis_max``
    and both bounds whole multiples of ``step``.
    """
    above = _nice_ceiling(peak) if peak > ZERO else ZERO
    below = _nice_ceiling(-floor) if floor < ZERO else ZERO

    if above == ZERO and below == ZERO:
        # An all-zero series is still worth drawing; give it a token axis so
        # the flat line has somewhere to sit.
        return ZERO, Decimal('1'), Decimal('1') / Decimal(tick_count)

    # One step has to serve both halves, so size it off the whole span rather
    # than the larger half -- otherwise a chart that dips below zero silently
    # gains gridlines, because each half would round up independently.
    step = _nice_ceiling(above + below) / Decimal(tick_count)
    steps_up = math.ceil(above / step) if above > ZERO else 0
    steps_down = math.ceil(below / step) if below > ZERO else 0

    # Keep the total number of intervals at tick_count so the plot does not
    # gain gridlines as soon as the balance dips below zero.
    while steps_up + steps_down < tick_count:
        if steps_up <= steps_down:
            steps_up += 1
        else:
            steps_down += 1

    # `-step * 0` is Decimal('-0'), which is falsy-equal to zero but formats as
    # "-0" on the axis label. Return a plain zero instead.
    axis_min = -step * steps_down if steps_down else ZERO
    return axis_min, step * steps_up, step


def _marker_path(cx, cy, direction, size=4.2):
    """A point marker whose *shape* says which way the balance went.

    Triangle up, triangle down, or a flat bar. Shape rather than colour alone:
    the fills are the income/expense poles, which are the two hues a
    red-green-blind reader is least likely to separate at 8px, and the house
    rule is that meaning never rests on colour by itself.
    """
    if direction == 'up':
        return (
            f'M{cx:.2f},{cy - size:.2f} '
            f'L{cx + size:.2f},{cy + size * 0.72:.2f} '
            f'L{cx - size:.2f},{cy + size * 0.72:.2f} Z'
        )
    if direction == 'down':
        return (
            f'M{cx:.2f},{cy + size:.2f} '
            f'L{cx + size:.2f},{cy - size * 0.72:.2f} '
            f'L{cx - size:.2f},{cy - size * 0.72:.2f} Z'
        )
    return (
        f'M{cx - size:.2f},{cy - 1.3:.2f} '
        f'L{cx + size:.2f},{cy - 1.3:.2f} '
        f'L{cx + size:.2f},{cy + 1.3:.2f} '
        f'L{cx - size:.2f},{cy + 1.3:.2f} Z'
    )


def _change_text(change):
    """The change with an explicit sign, so direction is legible as text too.

    ``format_aud`` already prefixes a minus, but leaves a rise unmarked -- and
    "A$ 120.00" beside "Total" reads as another balance rather than a delta.
    """
    if change > ZERO:
        return f'+{format_aud(change)}'
    if change < ZERO:
        return format_aud(change)
    return 'No change'


def balance_chart(series, width=760, height=260):
    """Columns of total money held, coloured by which way the balance moved.

    One bar per bucket, and its **height is the balance itself** -- how much
    money existed at that point, not how much it changed. Height and colour
    therefore answer different questions: how much (the bar), and which way it
    went since the bucket before (its colour and the caret above it).

    That split is the reason there is no line. A line and a column showing the
    same quantity is one fact drawn twice, and the pair only compete for
    attention.

    Unlike the trend chart, an all-zero series is **not** empty. Bars flat at
    zero are real information -- you are holding nothing -- and blanking them
    would be a lie. ``empty`` here means there is nothing to plot at all.

    A balance can be negative, so a bar can hang below the zero line rather
    than rise from it. The rounding always goes on the end away from zero,
    which is what keeps a bar looking anchored to the axis either way.
    """
    pad_left, pad_right = 56, 12
    # Deeper top padding than the other charts: each bar carries a caret, and
    # the shorter series also carry a value, stacked above the tallest column.
    pad_top, pad_bottom = 34, 34
    plot_width = width - pad_left - pad_right
    plot_height = height - pad_top - pad_bottom

    if not series:
        return {'empty': True, 'width': width, 'height': height}

    balances = [row['balance'] for row in series]
    axis_min, axis_max, step = _axis_range(min(balances), max(balances))
    span = axis_max - axis_min

    def y_for(value):
        ratio = float((value - axis_min) / span) if span else 0.0
        return round(pad_top + plot_height - plot_height * ratio, 2)

    ticks = []
    value = axis_min
    while value <= axis_max:
        ticks.append({
            'value': value,
            'label': format_aud_compact(value),
            'y': y_for(value),
        })
        value += step

    count = len(series)
    # One slot per bucket, the bar taking a share of it, so neighbours never
    # touch. Slots rather than points-on-a-line: a column occupies an interval
    # of time, it does not sit at an instant, and this also means the end bars
    # are naturally inside the plot instead of half over the axis.
    slot = plot_width / count
    bar_width = max(min(slot * 0.62, 46.0), 2.0)

    label_step = max(1, count // 12 + (1 if count % 12 else 0))
    # Past this many bars a caret per column is a row of confetti, so thin them
    # the same way as the labels.
    caret_step = label_step if count > 26 else 1
    # Values are only legible while there is room for the text between bars.
    show_values = count <= 8

    directions = {'up': 'rose', 'down': 'fell', 'flat': 'did not change'}

    zero_y = y_for(ZERO)

    points = []
    for index, row in enumerate(series):
        cx = pad_left + slot * (index + 0.5)
        value_y = y_for(row['balance'])
        direction = row['direction']

        # The bar runs from the zero line to the balance, so an overdrawn
        # wallet hangs below rather than being drawn as though it were money.
        bar_height = abs(value_y - zero_y)
        if row['balance'] != ZERO:
            bar_height = max(bar_height, MIN_BAR)
        bar_x = cx - bar_width / 2
        if row['balance'] >= ZERO:
            bar_top = zero_y - bar_height
            bar_path = _column_path(bar_x, bar_top, bar_width, bar_height)
            # Caret and value stack upward from the top of the bar.
            caret_y = bar_top - 9
            value_label_y = bar_top - 20
        else:
            bar_top = zero_y + bar_height
            bar_path = _column_path_down(bar_x, zero_y, bar_width, bar_height)
            caret_y = bar_top + 11
            value_label_y = bar_top + 22

        points.append({
            'bar_path': bar_path,
            # A zero balance has no column to draw, but it still gets a caret
            # and a hover zone -- "nothing left" is a fact, not a gap.
            'bar_visible': row['balance'] != ZERO,
            'cx': round(cx, 2),
            'label': row['label'],
            'label_long': row['label_long'],
            'label_x': round(cx, 2),
            'show_label': index % label_step == 0 or index == count - 1,
            'show_caret': index % caret_step == 0 or index == count - 1,
            'show_value': show_values,
            'balance': row['balance'],
            'balance_text': format_aud(row['balance']),
            'value_text': format_aud_compact(row['balance']),
            'value_y': round(value_label_y, 2),
            'change': row['change'],
            'change_text': _change_text(row['change']),
            'direction': direction,
            'direction_word': directions[direction],
            'caret_path': _marker_path(cx, caret_y, direction),
            # The whole slot is hoverable, so the pointer never has to find a
            # thin column.
            'hover_x': round(pad_left + slot * index, 2),
            'hover_width': round(slot, 2),
            # The most recent bucket is the one the reader came for.
            'is_latest': index == count - 1,
        })

    return {
        'empty': False,
        'width': width,
        'height': height,
        'plot_left': pad_left,
        'plot_top': pad_top,
        'plot_width': round(plot_width, 2),
        'plot_height': round(plot_height, 2),
        'baseline_y': round(pad_top + plot_height, 2),
        'label_y': round(pad_top + plot_height + 20, 2),
        'ticks': ticks,
        'points': points,
        'axis_min': axis_min,
        'axis_max': axis_max,
        # Only worth drawing a separate zero line when it is not the axis.
        'has_negative': axis_min < ZERO,
        'zero_y': zero_y,
        'bar_width': round(bar_width, 2),
    }


def sparkline(values, width=120, height=32):
    """Tiny trend line for a stat tile. Returns an SVG path, or None.

    Fewer than two points cannot show a trend, and a flat series would draw a
    misleading line through the middle of the box, so both return None and the
    tile simply shows its number.
    """
    if len(values) < 2:
        return None
    floats = [float(value) for value in values]
    peak = max(floats)
    floor = min(floats)
    span = peak - floor
    if span == 0:
        return None

    step = width / (len(floats) - 1)
    points = [
        f'{index * step:.1f},{height - (value - floor) / span * (height - 4) - 2:.1f}'
        for index, value in enumerate(floats)
    ]
    return {
        'path': 'M' + ' L'.join(points),
        'width': width,
        'height': height,
        'last_x': f'{(len(floats) - 1) * step:.1f}',
        'last_y': (
            f'{height - (floats[-1] - floor) / span * (height - 4) - 2:.1f}'
        ),
    }
