"""Interactive trigonometry calculator.

Run with:  python trig_calculator.py
"""

import math

# Functions that take an angle and return a ratio.
ANGLE_FUNCS = {
    'sin': math.sin,
    'cos': math.cos,
    'tan': math.tan,
    'csc': lambda x: 1 / math.sin(x),
    'sec': lambda x: 1 / math.cos(x),
    'cot': lambda x: 1 / math.tan(x),
}

# Functions that take a ratio and return an angle.
INVERSE_FUNCS = {
    'asin': math.asin,
    'acos': math.acos,
    'atan': math.atan,
}

# Undefined points, expressed as a multiple of pi/2 that the angle must avoid.
# tan/sec blow up at pi/2 + k*pi (odd multiples), csc/cot at k*pi (even ones).
UNDEFINED_AT_ODD_HALF_PI = ('tan', 'sec')
UNDEFINED_AT_MULTIPLE_OF_PI = ('csc', 'cot')


def to_radians(angle, unit):
    return math.radians(angle) if unit == 'deg' else angle


def from_radians(angle, unit):
    return math.degrees(angle) if unit == 'deg' else angle


def is_undefined(name, radians):
    """Check for a pole before evaluating, so we can report it cleanly.

    Floating point means sin(pi) is 1.2e-16 rather than 0, so tan(pi/2) returns
    a huge finite number instead of raising. We test proximity instead.
    """
    tol = 1e-12
    half_pi_multiples = radians / (math.pi / 2)
    nearest = round(half_pi_multiples)
    if abs(half_pi_multiples - nearest) > tol:
        return False
    if name in UNDEFINED_AT_ODD_HALF_PI:
        return nearest % 2 != 0
    if name in UNDEFINED_AT_MULTIPLE_OF_PI:
        return nearest % 2 == 0
    return False


def evaluate_angle_func(name, angle, unit):
    """Evaluate sin/cos/tan/csc/sec/cot on an angle. Returns None if undefined."""
    radians = to_radians(angle, unit)
    if is_undefined(name, radians):
        return None
    return ANGLE_FUNCS[name](radians)


def evaluate_inverse_func(name, ratio, unit):
    """Evaluate asin/acos/atan on a ratio. Returns None if out of domain."""
    if name in ('asin', 'acos') and not -1 <= ratio <= 1:
        return None
    return from_radians(INVERSE_FUNCS[name](ratio), unit)


def solve_right_triangle(a=None, b=None, c=None, unit='deg'):
    """Solve a right triangle from any two sides.

    a and b are the legs, c is the hypotenuse. Returns a dict with all three
    sides plus the angles opposite a and b.
    """
    known = [s for s in (a, b, c) if s is not None]
    if len(known) != 2:
        raise ValueError('provide exactly two sides')
    if any(s <= 0 for s in known):
        raise ValueError('sides must be positive')

    if c is None:
        c = math.hypot(a, b)
    elif a is None:
        if b >= c:
            raise ValueError('hypotenuse must be the longest side')
        a = math.sqrt(c * c - b * b)
    else:
        if a >= c:
            raise ValueError('hypotenuse must be the longest side')
        b = math.sqrt(c * c - a * a)

    return {
        'a': a,
        'b': b,
        'c': c,
        'angle_A': from_radians(math.asin(a / c), unit),
        'angle_B': from_radians(math.asin(b / c), unit),
    }


def law_of_cosines(a, b, angle_c, unit='deg'):
    """Find side c given two sides and the angle between them."""
    if a <= 0 or b <= 0:
        raise ValueError('sides must be positive')
    radians = to_radians(angle_c, unit)
    return math.sqrt(a * a + b * b - 2 * a * b * math.cos(radians))


def law_of_sines(a, angle_a, angle_b, unit='deg'):
    """Find side b given side a, its opposite angle, and another angle."""
    if a <= 0:
        raise ValueError('side must be positive')
    rad_a = to_radians(angle_a, unit)
    rad_b = to_radians(angle_b, unit)
    if math.isclose(math.sin(rad_a), 0.0, abs_tol=1e-12):
        raise ValueError('angle A cannot be 0 or 180 degrees')
    return a * math.sin(rad_b) / math.sin(rad_a)


# ---------------------------------------------------------------- input helpers

def ask_float(prompt):
    while True:
        raw = input(prompt).strip()
        try:
            return float(raw)
        except ValueError:
            print('  Not a number, try again.')


def ask_optional_float(prompt):
    """Return a float, or None if the user just presses Enter."""
    while True:
        raw = input(prompt).strip()
        if not raw:
            return None
        try:
            return float(raw)
        except ValueError:
            print('  Not a number, try again.')


def ask_unit():
    while True:
        raw = input('Angle unit - [d]egrees or [r]adians? ').strip().lower()
        if raw in ('d', 'deg', 'degrees', ''):
            return 'deg'
        if raw in ('r', 'rad', 'radians'):
            return 'rad'
        print('  Enter d or r.')


def fmt(value):
    """Trim floating point noise so 0.9999999999 prints as 1."""
    rounded = round(value, 10)
    if rounded == int(rounded):
        return str(int(rounded))
    return f'{rounded:g}'


# ------------------------------------------------------------------ menu actions

def do_angle_func():
    names = ', '.join(ANGLE_FUNCS)
    while True:
        name = input(f'Function ({names}): ').strip().lower()
        if name in ANGLE_FUNCS:
            break
        print(f'  Unknown function. Choose one of: {names}')
    unit = ask_unit()
    angle = ask_float(f'Angle in {unit}: ')
    result = evaluate_angle_func(name, angle, unit)
    if result is None:
        print(f'\n  {name}({fmt(angle)} {unit}) is undefined.\n')
    else:
        print(f'\n  {name}({fmt(angle)} {unit}) = {fmt(result)}\n')


def do_inverse_func():
    names = ', '.join(INVERSE_FUNCS)
    while True:
        name = input(f'Function ({names}): ').strip().lower()
        if name in INVERSE_FUNCS:
            break
        print(f'  Unknown function. Choose one of: {names}')
    ratio = ask_float('Ratio: ')
    unit = ask_unit()
    result = evaluate_inverse_func(name, ratio, unit)
    if result is None:
        print(f'\n  {name}({fmt(ratio)}) is undefined - input must be '
              f'between -1 and 1.\n')
    else:
        print(f'\n  {name}({fmt(ratio)}) = {fmt(result)} {unit}\n')


def do_right_triangle():
    print('Enter any two sides; leave the third blank.')
    print('  a and b are the legs, c is the hypotenuse.')
    a = ask_optional_float('  a = ')
    b = ask_optional_float('  b = ')
    c = ask_optional_float('  c = ')
    unit = ask_unit()
    try:
        r = solve_right_triangle(a, b, c, unit)
    except ValueError as exc:
        print(f'\n  Cannot solve: {exc}\n')
        return
    print(f'\n  a = {fmt(r["a"])}   angle A = {fmt(r["angle_A"])} {unit}')
    print(f'  b = {fmt(r["b"])}   angle B = {fmt(r["angle_B"])} {unit}')
    print(f'  c = {fmt(r["c"])}   angle C = 90 {unit}' if unit == 'deg'
          else f'  c = {fmt(r["c"])}   angle C = {fmt(math.pi / 2)} {unit}')
    print()


def do_law_of_cosines():
    print('Find side c from sides a, b and the angle between them.')
    a = ask_float('  a = ')
    b = ask_float('  b = ')
    unit = ask_unit()
    angle_c = ask_float(f'  angle C in {unit} = ')
    try:
        c = law_of_cosines(a, b, angle_c, unit)
    except ValueError as exc:
        print(f'\n  Cannot solve: {exc}\n')
        return
    print(f'\n  c = {fmt(c)}\n')


def do_law_of_sines():
    print('Find side b from side a, angle A (opposite a) and angle B.')
    a = ask_float('  a = ')
    unit = ask_unit()
    angle_a = ask_float(f'  angle A in {unit} = ')
    angle_b = ask_float(f'  angle B in {unit} = ')
    try:
        b = law_of_sines(a, angle_a, angle_b, unit)
    except ValueError as exc:
        print(f'\n  Cannot solve: {exc}\n')
        return
    print(f'\n  b = {fmt(b)}\n')


def do_convert():
    while True:
        raw = input('Convert [d]egrees to radians or [r]adians to '
                    'degrees? ').strip().lower()
        if raw.startswith('d'):
            value = ask_float('  degrees = ')
            print(f'\n  {fmt(value)} deg = {fmt(math.radians(value))} rad\n')
            return
        if raw.startswith('r'):
            value = ask_float('  radians = ')
            print(f'\n  {fmt(value)} rad = {fmt(math.degrees(value))} deg\n')
            return
        print('  Enter d or r.')


MENU = [
    ('Trig function (sin, cos, tan, csc, sec, cot)', do_angle_func),
    ('Inverse trig function (asin, acos, atan)', do_inverse_func),
    ('Solve a right triangle from two sides', do_right_triangle),
    ('Law of cosines (find a side)', do_law_of_cosines),
    ('Law of sines (find a side)', do_law_of_sines),
    ('Convert between degrees and radians', do_convert),
]


def main():
    print('=' * 46)
    print(' Trigonometry Calculator')
    print('=' * 46)
    while True:
        print('Choose an option:')
        for i, (label, _) in enumerate(MENU, start=1):
            print(f'  {i}. {label}')
        print('  q. Quit')
        choice = input('> ').strip().lower()
        print()

        if choice in ('q', 'quit', 'exit'):
            print('Bye.')
            return
        if choice.isdigit() and 1 <= int(choice) <= len(MENU):
            MENU[int(choice) - 1][1]()
        else:
            print('  Pick a number from the menu, or q to quit.\n')


if __name__ == '__main__':
    try:
        main()
    except (KeyboardInterrupt, EOFError):
        print('\nBye.')
