from datetime import timedelta

from django.core.management.base import BaseCommand, CommandError

from common.orphan_files import UnscopedUploadTo, collect_orphan_files


class Command(BaseCommand):
    help = (
        "List files left in storage after their records were removed, and delete them with --delete. "
        "Uses the configured file storage (S3 when AWS_STORAGE_BUCKET_NAME is set). "
        "Cache files under budgets/ are not touched."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            '--delete',
            action='store_true',
            help='Delete the orphan files. Without this option they are only listed.',
        )
        parser.add_argument(
            '--min-age-hours',
            type=float,
            default=24,
            help='Leave files changed more recently than this alone, so an upload whose '
                 'record is not saved yet is never removed. Default: 24. Use 0 to skip the check.',
        )
        parser.add_argument(
            '--max-delete-percent',
            type=float,
            default=50,
            help='Refuse to delete when more than this share of the scanned files is '
                 'unreferenced, which usually means the database and the storage belong '
                 'to different environments. Default: 50.',
        )

    def handle(self, *args, **options):
        min_age_hours = options['min_age_hours']
        max_delete_percent = options['max_delete_percent']
        if min_age_hours < 0:
            raise CommandError('--min-age-hours cannot be negative.')
        if not 0 <= max_delete_percent <= 100:
            raise CommandError('--max-delete-percent must be between 0 and 100.')

        try:
            scan = collect_orphan_files(min_age=timedelta(hours=min_age_hours))
        except UnscopedUploadTo as exc:
            raise CommandError(str(exc)) from exc

        scanned = ', '.join(scan.prefixes) if scan.prefixes else '(none)'
        self.stdout.write(f'Scanning {scanned}.')
        if scan.too_recent:
            self.stdout.write(
                f'Left {_files(scan.too_recent)} alone: unreferenced, but changed in the last {min_age_hours:g} hours.'
            )

        if not scan.orphans:
            self.stdout.write('No orphan files found.')
            return

        count = len(scan.orphans)
        percent = 100 * count / scan.scanned
        over_limit = percent > max_delete_percent
        limit_message = (
            f'{count} of {scan.scanned} scanned files ({percent:.0f}%) are not referenced by this database, '
            f'above the {max_delete_percent:g}% limit. Check that the database and the storage belong to '
            'the same environment. If the list is right, raise --max-delete-percent.'
        )

        delete = options['delete']
        if delete and over_limit:
            raise CommandError(f'Nothing was deleted. {limit_message}')

        for storage, name in scan.orphans:
            if delete:
                storage.delete(name)
                self.stdout.write(f'Deleted {name}')
            else:
                self.stdout.write(f'Would delete {name}')

        if delete:
            self.stdout.write(self.style.SUCCESS(f'Deleted {_files(count)}.'))
            return

        self.stdout.write(self.style.WARNING(f'Would delete {_files(count)}. Run again with --delete to remove them.'))
        if over_limit:
            self.stdout.write(self.style.WARNING(f'--delete would refuse: {limit_message}'))


def _files(count):
    return f'{count} file' if count == 1 else f'{count} files'
