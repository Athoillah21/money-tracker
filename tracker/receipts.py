"""Reading a receipt photo through an OpenAI-compatible model.

This is the second network call in the app, and it follows the same rule as
``rates.py``: **nothing in here raises into a view.** Every failure -- no API
key, no network, a timeout, an API error, a safety refusal, a photo that is
simply too dark to read -- comes back as a ``ReceiptResult`` carrying a message
written for the person holding the phone, and the view renders that.

Which provider answers is configuration, not code: ``AI_BASE_URL``, ``AI_MODEL``
and ``AI_API_KEY`` pick the endpoint. That matters because reading a photo needs
a model that can *see*, and not every OpenAI-compatible provider offers one --
DeepSeek's public API is text-only. ``AI_VISION`` is how the install states that
its model can, and until it does the scan button is not rendered at all.

Three decisions worth knowing before editing:

1. **The amount is a string all the way from the model.** It returns
   ``"47.30"``, not ``47.30``. The rest of this codebase is ``Decimal`` end to
   end (see ``money.py``) precisely because binary floats cannot hold 0.10, and
   letting a float in here -- on the one number the whole feature exists to
   get right -- would defeat that.

2. **The category list is read from the database on every call**, not baked
   into the prompt. That is what makes the categorisation follow the user:
   rename "Food & Drink" or add "Groceries" and the next scan uses it, with no
   code change and no merchant lookup table to keep up to date.

3. **The schema is enforced on this side either way.** Strict structured output
   is asked for first, but not every compatible endpoint implements it, so
   there is a plain-JSON fallback that validates against the same pydantic
   model here. A provider without strict mode is degraded, never trusted.

There is deliberately no prompt caching. Scans are one-off and minutes apart,
so every request would pay the cache-write premium and never live long enough
to read it back.
"""

import base64
from dataclasses import dataclass
from typing import Literal, Optional

from django.conf import settings
from django.db import DatabaseError
from django.utils import timezone
from pydantic import BaseModel, Field, ValidationError

from .models import Category

# The model is read from settings at call time rather than pinned here: the
# whole point of going through an OpenAI-compatible endpoint is that swapping
# provider is configuration. `_model()` below does the reading.
DEFAULT_MODEL = 'deepseek-chat'

# Generous for seven short fields. A reasoning model will spend some of this
# thinking first, which is why the reply being cut off is handled explicitly
# rather than assumed away.
MAX_TOKENS = 2000

# A scan sits inside a request a person is waiting on, so it fails fast rather
# than holding the page open. Vercel's function ceiling is the real backstop.
TIMEOUT_SECONDS = 45

# The model reads the currency off the receipt rather than being told. OTHER is
# deliberate: an unrecognised currency must be reportable, because guessing is
# how a Rp 150.000 receipt becomes an A$150,000 transaction.
Currency = Literal['AUD', 'IDR', 'OTHER']

# json_object mode gives the model no schema to follow, and several providers
# refuse to enable it unless the word "json" appears in the prompt. Appended
# unconditionally: redundant under strict structured output, load-bearing in
# the fallback.
JSON_SHAPE = (
    'Reply with a single JSON object and nothing else, using exactly these '
    'keys: merchant, date, total, currency, category, note, confidence.'
)

SYSTEM_PROMPT = """\
You read photographs of shop receipts and return the details as structured \
data. The reader is logging a personal expense and will check your answer \
against the paper, so being honest about what you could not read matters more \
than filling every field.

The total is the single most important field, and receipts are full of numbers \
that are not it. Return the **final amount actually paid** -- the figure the \
customer was charged. Specifically:

* NOT the subtotal, the pre-tax figure, or any per-item price.
* NOT the GST / VAT / PPN / tax line.
* NOT "cash tendered", "amount received", "change", or "rounding".
* NOT loyalty points, "you saved", or a discount line.
* If the receipt shows split payments, return the sum actually paid for the \
goods, not one card's share.

Write the total as plain digits with a dot for the decimal point and no \
thousands separators or currency symbol: "47.30", "12.00", "150000". Report \
the currency as it is printed on the receipt -- AUD for Australian dollars \
($, AUD, GST), IDR for rupiah (Rp, IDR, PPN), OTHER for anything else. Never \
convert between currencies; report what is printed.

For the date, use the date printed on the receipt in YYYY-MM-DD form. If no \
date is printed, return an empty string -- do not substitute today.

For the category, choose the single best fit from the list of categories you \
are given, copying the name exactly as it appears there. That list is the \
reader's own set of categories; if none of them genuinely fit, return an empty \
string rather than forcing one.

For the note, write a short plain description of the purchase -- the shop name, \
or what was bought if that is more useful. Keep it under about 40 characters.

Set confidence to "low" whenever you are unsure of the total: a blurred or \
cut-off figure, a crumpled thermal receipt, several candidate totals, or a \
photo that is not clearly a receipt at all. A low-confidence reading is useful; \
a confident wrong total is not. If you cannot read a total at all, return an \
empty string for it and set confidence to "low".
"""


class ReceiptReading(BaseModel):
    """The fields worth pulling off a receipt.

    Every field is required with no default, so the schema constrains the model
    to answer all of them; "I could not read this" is expressed as an empty
    string rather than an omission, which keeps the parsing on this side
    uniform.
    """

    merchant: str = Field(description='Shop or business name, or "" if unreadable.')
    date: str = Field(description='Date printed on the receipt as YYYY-MM-DD, or "".')
    total: str = Field(description='Final amount paid, plain digits, or "".')
    currency: Currency = Field(description='Currency printed on the receipt.')
    category: str = Field(description='Exact name from the supplied list, or "".')
    note: str = Field(description='Short description of the purchase.')
    confidence: Literal['high', 'low'] = Field(
        description='"low" if the total is uncertain for any reason.',
    )


@dataclass
class ReceiptResult:
    """Either a reading or a reason there isn't one. Never both."""

    reading: Optional[ReceiptReading] = None
    error: str = ''

    @property
    def ok(self):
        return self.reading is not None


def _enabled():
    return getattr(settings, 'RECEIPT_SCAN_ENABLED', False)


def _sdk():
    """The openai package, or None if it is not installed.

    Imported lazily rather than at module scope so the app still starts, and
    the suite still runs, without the SDK present -- and so a deployment that
    set a key but skipped `pip install` gets a message rather than a 500 on
    every scan, which is the whole contract of this module.
    """
    try:
        import openai
    except ImportError:
        return None
    return openai


def _model():
    """Read at call time, not import time, so override_settings works."""
    return getattr(settings, 'AI_MODEL', '') or DEFAULT_MODEL


def _client(sdk):
    """Build the API client, or None if the app has no key configured.

    Which provider is on the other end is configuration: the base URL comes
    from settings, and the SDK falls back to its own default when it is blank.
    """
    key = getattr(settings, 'AI_API_KEY', '')
    if not key:
        return None
    return sdk.OpenAI(
        api_key=key,
        base_url=getattr(settings, 'AI_BASE_URL', '') or None,
        timeout=TIMEOUT_SECONDS,
        max_retries=1,
    )


def category_names():
    """The expense categories a scan is allowed to choose from.

    Archived categories are left out for the same reason they are left out of
    the transaction form: they are not valid choices for new entries.
    """
    try:
        return list(
            Category.objects.active().expenses()
            .order_by('name').values_list('name', flat=True)
        )
    except DatabaseError:
        # A scan is not worth taking the page down for if the database blinks.
        return []


def _context_block(names, today=None):
    """The per-request half of the prompt: today's date and the real categories."""
    today = today or timezone.localdate()
    listed = '\n'.join(f'- {name}' for name in names) if names else '(none defined)'
    return (
        f"Today's date is {today:%Y-%m-%d}, which may help you read a "
        f'partially printed date, but do not use it as the receipt date.\n\n'
        f'Choose the category from exactly this list, copying the name as '
        f'written:\n{listed}\n\n'
        f'Read the attached receipt.'
    )


def _parse(sdk, client, messages):
    """Ask for a ReceiptReading, strictly where the provider supports it.

    ``chat.completions.parse`` uses json_schema strict mode, which not every
    OpenAI-compatible endpoint implements -- one that does not answers 400. The
    fallback asks for plain JSON and validates it against the same pydantic
    model here, so the schema is enforced on this side either way.

    Returns ``(reading_or_None, completion)``.
    """
    try:
        completion = client.chat.completions.parse(
            model=_model(),
            messages=messages,
            max_tokens=MAX_TOKENS,
            response_format=ReceiptReading,
        )
        return completion.choices[0].message.parsed, completion
    except sdk.BadRequestError:
        completion = client.chat.completions.create(
            model=_model(),
            messages=messages,
            max_tokens=MAX_TOKENS,
            response_format={'type': 'json_object'},
        )
        try:
            return (
                ReceiptReading.model_validate_json(
                    completion.choices[0].message.content or '',
                ),
                completion,
            )
        except ValidationError:
            # Valid JSON of the wrong shape, or not JSON at all. Either way
            # there is no reading, and the caller reports that in words.
            return None, completion


def read_receipt(image_bytes, media_type='image/jpeg', today=None):
    """Read one receipt photo. Returns a ReceiptResult; never raises.

    ``media_type`` must be one the API accepts (JPEG, PNG, GIF, WebP); the
    browser sends JPEG because that is what the client-side resize produces.
    """
    if not _enabled():
        return ReceiptResult(error='Receipt scanning is switched off on this install.')

    openai = _sdk()
    if openai is None:
        return ReceiptResult(
            error='The openai package is not installed on this server.',
        )

    client = _client(openai)
    if client is None:
        return ReceiptResult(
            error='No AI API key is configured, so receipts cannot be read.',
        )

    payload = base64.standard_b64encode(image_bytes).decode('ascii')
    messages = [
        {'role': 'system', 'content': SYSTEM_PROMPT},
        {
            'role': 'user',
            'content': [
                {
                    'type': 'image_url',
                    'image_url': {'url': f'data:{media_type};base64,{payload}'},
                },
                {
                    'type': 'text',
                    'text': (
                        f'{_context_block(category_names(), today)}\n\n'
                        f'{JSON_SHAPE}'
                    ),
                },
            ],
        },
    ]

    # Ordered most specific first: APITimeoutError subclasses
    # APIConnectionError, and BadRequest / Authentication / PermissionDenied /
    # RateLimit all subclass APIStatusError, so a broader clause placed above a
    # narrower one would swallow it.
    try:
        reading, completion = _parse(openai, client, messages)
    except openai.AuthenticationError:
        return ReceiptResult(error='The API key was rejected. Check AI_API_KEY.')
    except openai.PermissionDeniedError:
        return ReceiptResult(error='This API key is not allowed to use that model.')
    except openai.RateLimitError:
        return ReceiptResult(error='Too many scans just now. Wait a moment and try again.')
    except openai.BadRequestError:
        # Raised by the fallback too, so the strict-mode path is already ruled
        # out: the request itself was refused. By far the likeliest reason is
        # the image, which is worth naming -- a text-only model rejecting a
        # photo is the one failure a correct key and a working network still
        # produce every single time.
        return ReceiptResult(
            error=(
                f'The model "{_model()}" rejected the photo, and may not accept '
                f'images at all -- DeepSeek\'s API is text-only. Point '
                f'AI_BASE_URL at a vision-capable model, or type the amount in '
                f'by hand.'
            ),
        )
    except openai.APITimeoutError:
        return ReceiptResult(error='Reading the receipt took too long. Try again.')
    except openai.APIConnectionError:
        return ReceiptResult(error='Could not reach the receipt reader. Check your connection.')
    except openai.APIStatusError as error:
        # Includes 5xx. The status is worth surfacing: it is the difference
        # between "my photo was rejected" and "their service is down".
        return ReceiptResult(
            error=f'The receipt reader returned an error ({error.status_code}). '
                  f'Try again shortly.',
        )

    choice = completion.choices[0]

    # A safety decline comes back as a normal 200 carrying a refusal rather
    # than content, so it has to be checked before reading the result.
    if getattr(choice.message, 'refusal', None):
        return ReceiptResult(error='The model declined to read that image.')

    if choice.finish_reason == 'length':
        # The JSON stopped mid-object. Worth its own message: nothing is wrong
        # with the photo, so "try another shot" would send the reader off in
        # the wrong direction.
        return ReceiptResult(
            error='The reply was cut off before the total. Try again.',
        )

    if reading is None:
        return ReceiptResult(error='Could not read anything from that photo. Try another shot.')

    return ReceiptResult(reading=reading)
