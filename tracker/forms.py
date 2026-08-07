"""Forms for transactions, categories, wallets, budgets, and CSV import."""

from datetime import date
from decimal import Decimal

from django import forms
from django.core.exceptions import ValidationError
from django.db.models import Q
from django.db.models.functions import Lower
from django.utils import timezone

from .analytics import month_start
from .models import (
    COLOR_SLOTS, Budget, Category, Kind, Transaction, Transfer, Wallet,
)
from .money import format_aud, format_rupiah, parse_aud, parse_rupiah

# A billion dollars. The column holds far more, but a cap this far above any
# real entry turns a slipped keystroke into an error instead of a stored figure
# that quietly dominates every chart.
MAX_AMOUNT = Decimal('1000000000')


class AmountField(forms.CharField):
    """Amount input that accepts however you naturally type dollars.

    A plain DecimalField would reject "1,840.00" outright, which is exactly how
    the amount appears everywhere else in the app. This accepts that form, the
    bare "1840", and decimal variants, then hands back a Decimal.
    """

    widget = forms.TextInput(attrs={
        # `decimal` rather than `numeric`: dollars have cents, and `numeric`
        # gives a phone keypad with no decimal point on it.
        'inputmode': 'decimal',
        'autocomplete': 'off',
        'placeholder': 'e.g. 1,840.00',
        'class': 'input input-amount',
        # Picked up by app.js to show the rupiah equivalent as you type.
        'data-fx-amount': '',
    })

    def __init__(self, *args, min_value=Decimal('0.01'), **kwargs):
        self.min_value = min_value
        super().__init__(*args, **kwargs)

    def to_python(self, value):
        if value in self.empty_values:
            return None
        try:
            return parse_aud(value)
        except ValueError as error:
            # parse_aud names the rupiah case specifically, and that message is
            # worth surfacing -- someone typing 1.500.000 out of habit needs to
            # know the app changed under them, not just that input was invalid.
            raise ValidationError(
                str(error) if 'rupiah' in str(error)
                else 'Enter an amount like 1840.00 or 1,840.00.',
                code='invalid',
            ) from None

    def validate(self, value):
        super().validate(value)
        if value is None:
            return
        if self.min_value is not None and value < self.min_value:
            raise ValidationError(
                'Amount must be greater than zero.', code='min_value',
            )
        if value >= MAX_AMOUNT:
            raise ValidationError(
                'That amount is too large to store.', code='max_value',
            )

    def prepare_value(self, value):
        """Re-render a stored Decimal in the grouped form on edit."""
        if value in (None, ''):
            return value
        if isinstance(value, Decimal):
            return format_aud(value, with_symbol=False)
        return value


class RateField(forms.CharField):
    """A manually typed AUD -> IDR rate.

    Parsed as rupiah, because that is what it is: "12.621" and "12621" are both
    how someone writes twelve thousand six hundred rupiah, and reusing
    parse_rupiah here means the two conventions stay defined in exactly one
    place each.
    """

    widget = forms.TextInput(attrs={
        'inputmode': 'numeric',
        'autocomplete': 'off',
        'placeholder': 'e.g. 12.621',
        'class': 'input',
    })

    def to_python(self, value):
        if value in self.empty_values:
            return None
        try:
            return parse_rupiah(value)
        except ValueError:
            raise ValidationError(
                'Enter a rate like 12.621 or 12621.', code='invalid',
            ) from None

    def validate(self, value):
        super().validate(value)
        if value is None:
            return
        # The same plausibility window rates.py applies to fetched values, so a
        # typo cannot put the whole app onto a nonsense rate.
        if not (Decimal('1000') <= value <= Decimal('100000')):
            raise ValidationError(
                'That is not a plausible AUD to IDR rate.', code='implausible',
            )

    def prepare_value(self, value):
        if isinstance(value, Decimal):
            return format_rupiah(value, with_symbol=False)
        return value


class RateOverrideForm(forms.Form):
    """Pin the rate by hand instead of using the fetched one."""

    rate = RateField(label='1 AUD equals (IDR)')


class StyledFormMixin:
    """Applies CSS classes and mobile-friendly widget attributes.

    Centralised so every form gets 16px inputs -- iOS Safari zooms the whole
    page when focusing an input smaller than that, which is the single most
    common way a web form feels broken on an iPhone.
    """

    default_input_class = 'input'

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            widget = field.widget
            if isinstance(widget, forms.CheckboxInput):
                widget.attrs.setdefault('class', 'checkbox')
                continue
            if isinstance(widget, (forms.Select, forms.SelectMultiple)):
                widget.attrs.setdefault('class', 'input select')
                continue
            if isinstance(widget, forms.RadioSelect):
                continue
            existing = widget.attrs.get('class', '')
            if self.default_input_class not in existing:
                widget.attrs['class'] = (
                    f'{existing} {self.default_input_class}'.strip()
                )


def reject_far_future(value):
    """A date more than a year out is nearly always a typo in the year field,
    and it would stretch every chart axis to reach it."""
    today = timezone.localdate()
    if value and value > today.replace(year=today.year + 1):
        raise ValidationError('That date is more than a year away.')
    return value


class TransactionForm(StyledFormMixin, forms.ModelForm):
    amount = AmountField(label='Amount')

    class Meta:
        model = Transaction
        fields = ['date', 'category', 'wallet', 'amount', 'note']
        widgets = {
            'date': forms.DateInput(
                # type=date gives the native picker on Android and iOS.
                attrs={'type': 'date'}, format='%Y-%m-%d',
            ),
            'note': forms.TextInput(
                attrs={'placeholder': 'Optional note', 'autocomplete': 'off'},
            ),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['date'].initial = timezone.localdate

        # Archived categories stay valid on existing rows but must not be
        # selectable for new ones. The current value is kept in the queryset
        # so editing an old transaction does not silently change its category.
        categories = Category.objects.active()
        wallets = Wallet.objects.active()
        if self.instance.pk:
            categories = Category.objects.filter(
                Q(is_archived=False) | Q(pk=self.instance.category_id)
            )
            wallets = Wallet.objects.filter(
                Q(is_archived=False) | Q(pk=self.instance.wallet_id)
            )

        self.fields['category'].queryset = categories.order_by('kind', Lower('name'))
        self.fields['wallet'].queryset = wallets.order_by(Lower('name'))
        self.fields['category'].empty_label = 'Choose a category'
        self.fields['wallet'].empty_label = 'Choose a wallet'

        # Group the dropdown into Income / Expense so the direction of the
        # transaction is obvious at the moment of choosing.
        self.fields['category'].label_from_instance = (
            lambda obj: f'{obj.get_kind_display()} — {obj.name}'
        )

    def clean_date(self):
        return reject_far_future(self.cleaned_data['date'])


class CategoryForm(StyledFormMixin, forms.ModelForm):
    class Meta:
        model = Category
        fields = ['name', 'kind', 'color_slot', 'is_archived']
        widgets = {
            'name': forms.TextInput(
                attrs={'placeholder': 'e.g. Groceries', 'autocomplete': 'off'},
            ),
            'color_slot': forms.RadioSelect,
        }
        labels = {'is_archived': 'Archived (hidden from new transactions)'}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Pair each radio value with its hex so the template can paint swatches.
        self.color_options = [
            {'value': slot, 'name': name, 'hex': hex_value}
            for slot, name, hex_value in COLOR_SLOTS
        ]
        if self.instance.pk and self.instance.in_use:
            # Flipping kind would silently reinterpret every past transaction
            # under this category as the opposite direction.
            self.fields['kind'].disabled = True
            self.fields['kind'].help_text = (
                'Cannot change type: this category already has transactions.'
            )

    def clean_name(self):
        name = self.cleaned_data['name'].strip()
        if not name:
            raise ValidationError('Give the category a name.')
        return name

    def clean(self):
        cleaned = super().clean()
        name = cleaned.get('name')
        # A disabled field is absent from cleaned_data, so fall back to the
        # stored value rather than treating it as missing.
        kind = cleaned.get('kind') or (self.instance.kind if self.instance.pk else None)
        if name and kind:
            clash = Category.objects.filter(name__iexact=name, kind=kind)
            if self.instance.pk:
                clash = clash.exclude(pk=self.instance.pk)
            if clash.exists():
                raise ValidationError(
                    f'A {Kind(kind).label.lower()} category named '
                    f'"{name}" already exists.'
                )
        return cleaned


class WalletForm(StyledFormMixin, forms.ModelForm):
    opening_balance = AmountField(
        label='Opening balance', required=False, min_value=None,
        help_text='Balance before you started tracking. Leave blank for zero.',
    )

    class Meta:
        model = Wallet
        fields = ['name', 'wallet_type', 'opening_balance', 'is_archived']
        widgets = {
            'name': forms.TextInput(
                attrs={'placeholder': 'e.g. BCA', 'autocomplete': 'off'},
            ),
        }
        labels = {'is_archived': 'Archived (hidden from new transactions)'}

    def clean_opening_balance(self):
        return self.cleaned_data.get('opening_balance') or Decimal('0')


class TransferForm(StyledFormMixin, forms.ModelForm):
    """Moving money between two wallets.

    Not a transaction: nothing was earned or spent, so this never reaches the
    income and expense figures. See ``Transfer`` for why that is a separate
    table rather than a filter.
    """

    amount = AmountField(label='Amount')

    class Meta:
        model = Transfer
        fields = ['date', 'from_wallet', 'to_wallet', 'amount', 'note']
        widgets = {
            'date': forms.DateInput(attrs={'type': 'date'}, format='%Y-%m-%d'),
            'note': forms.TextInput(
                attrs={
                    'placeholder': 'Optional note, e.g. topping up GoPay',
                    'autocomplete': 'off',
                },
            ),
        }
        labels = {'from_wallet': 'From wallet', 'to_wallet': 'To wallet'}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['date'].initial = timezone.localdate

        # Same rule as TransactionForm: archived wallets are not valid choices
        # for a new entry -- and transferring *into* one would resurrect a
        # balance that was deliberately closed off. An existing row keeps the
        # wallet it already has, so editing cannot silently repoint it.
        for name in ('from_wallet', 'to_wallet'):
            wallets = Wallet.objects.active()
            if self.instance.pk:
                current = getattr(self.instance, f'{name}_id')
                wallets = Wallet.objects.filter(
                    Q(is_archived=False) | Q(pk=current)
                )
            self.fields[name].queryset = wallets.order_by(Lower('name'))
            self.fields[name].empty_label = 'Choose a wallet'

    def clean_date(self):
        return reject_far_future(self.cleaned_data['date'])

    def clean(self):
        cleaned = super().clean()
        source = cleaned.get('from_wallet')
        destination = cleaned.get('to_wallet')
        # The database enforces this too. This clause exists to say it in a
        # sentence rather than as an IntegrityError.
        if source and destination and source == destination:
            raise ValidationError(
                'A transfer needs two different wallets. Pick where the money '
                'is leaving and where it is landing.'
            )
        return cleaned


class BudgetForm(StyledFormMixin, forms.ModelForm):
    amount = AmountField(label='Monthly limit')

    class Meta:
        model = Budget
        fields = ['category', 'month', 'amount']
        widgets = {
            'month': forms.DateInput(attrs={'type': 'month'}, format='%Y-%m'),
        }

    def __init__(self, *args, month=None, **kwargs):
        super().__init__(*args, **kwargs)
        # Budgets cap spending, so only expense categories make sense here.
        self.fields['category'].queryset = (
            Category.objects.active().expenses().order_by(Lower('name'))
        )
        self.fields['category'].empty_label = 'Choose a category'
        self.fields['month'].initial = month_start(month or date.today())
        # A <input type="month"> submits "2026-07", which Django's DateField
        # cannot parse on its own.
        self.fields['month'].input_formats = ['%Y-%m', '%Y-%m-%d']

    def clean_month(self):
        return month_start(self.cleaned_data['month'])

    def clean(self):
        cleaned = super().clean()
        category = cleaned.get('category')
        month = cleaned.get('month')
        if category and month:
            clash = Budget.objects.filter(category=category, month=month)
            if self.instance.pk:
                clash = clash.exclude(pk=self.instance.pk)
            if clash.exists():
                raise ValidationError(
                    f'{category.name} already has a budget for '
                    f'{month:%B %Y}. Edit that one instead.'
                )
        return cleaned


class CsvImportForm(forms.Form):
    """Upload a CSV of transactions.

    `skip_duplicates` exists because re-importing an export is the normal way
    people recover from a mistake, and it should not double every row.
    """

    csv_file = forms.FileField(
        label='CSV file',
        help_text='Columns: date, kind, category, wallet, amount, note',
        widget=forms.ClearableFileInput(attrs={'accept': '.csv,text/csv'}),
    )
    create_missing = forms.BooleanField(
        label='Create categories and wallets that do not exist yet',
        initial=True, required=False,
    )
    skip_duplicates = forms.BooleanField(
        label='Skip rows that exactly match an existing transaction',
        initial=True, required=False,
    )

    def clean_csv_file(self):
        upload = self.cleaned_data['csv_file']
        if upload.size == 0:
            raise ValidationError('That file is empty.')
        if upload.size > 5 * 1024 * 1024:
            raise ValidationError('File is larger than 5 MB.')
        name = (upload.name or '').lower()
        if not name.endswith('.csv'):
            raise ValidationError('Please upload a .csv file.')
        return upload
