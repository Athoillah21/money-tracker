"""Fetch the AUD -> IDR rate from the command line.

Exists so the refresh does not have to happen inside a page request. Point
Task Scheduler or cron at this once a day and no reader ever waits on it:

    python manage.py fetch_rate

Exits non-zero when every provider failed, so a scheduler can notice.
"""

from django.core.management.base import BaseCommand, CommandError

from tracker import rates


class Command(BaseCommand):
    help = 'Fetch the current AUD to IDR exchange rate.'

    def add_arguments(self, parser):
        parser.add_argument(
            '--force', action='store_true',
            help='Fetch even if the rate was pinned by hand, replacing it.',
        )

    def handle(self, *args, **options):
        before = rates.stored()
        row = rates.refresh(force=options['force'])

        if row.is_manual and not options['force']:
            self.stdout.write(self.style.WARNING(
                f'Rate is pinned by hand at {row.rate}. '
                f'Use --force to replace it with the live rate.'
            ))
            return

        if row.last_error:
            raise CommandError(
                f'Could not fetch a rate: {row.last_error}\n'
                f'Still using {row.rate} from {row.fetched_at:%Y-%m-%d %H:%M}.'
            )

        moved = row.rate - before.rate if before.pk else None
        note = f' ({moved:+.2f} from the previous rate)' if moved else ''
        self.stdout.write(self.style.SUCCESS(
            f'1 AUD = {row.rate} IDR, via {row.source}{note}.'
        ))
