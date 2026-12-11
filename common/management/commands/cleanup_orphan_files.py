from django.core.management.base import BaseCommand, CommandError

from common.orphan_files import UnscopedUploadTo, collect_orphan_files


class Command(BaseCommand):
    help = (
        "Delete files left in storage after their records were removed. "
        "Uses the configured file storage (S3 when AWS_STORAGE_BUCKET_NAME is set). "
        "Cache files under budgets/ are not touched."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            '--dry-run',
            action='store_true',
            help='List orphan files without deleting them.',
        )

    def handle(self, *args, **options):
        try:
            prefixes, orphans = collect_orphan_files()
        except UnscopedUploadTo as exc:
            raise CommandError(str(exc)) from exc

        scanned = ', '.join(prefixes) if prefixes else '(none)'
        self.stdout.write(f'Scanning {scanned}.')

        if not orphans:
            self.stdout.write('No orphan files found.')
            return

        dry_run = options['dry_run']
        for storage, name in orphans:
            if dry_run:
                self.stdout.write(f'Would delete {name}')
            else:
                storage.delete(name)
                self.stdout.write(f'Deleted {name}')

        count = len(orphans)
        noun = 'file' if count == 1 else 'files'
        if dry_run:
            self.stdout.write(self.style.WARNING(f'Would delete {count} {noun}.'))
        else:
            self.stdout.write(self.style.SUCCESS(f'Deleted {count} {noun}.'))
