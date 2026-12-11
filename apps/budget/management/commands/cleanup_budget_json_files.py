import posixpath
import re

from django.core.files.storage import default_storage
from django.core.management.base import BaseCommand, CommandError

from apps.budget.models import Budget
from common.orphan_files import iter_storage_files

CACHE_FOLDER = 'budgets'

# The names the cache files have had:
#     {country slug}_{expenses|revenues}_{group}_{year}.json   written by Budget.update_json_files
#     {country slug}_{functions|agencies}_{year}.json          written before expenses and revenues existed
CACHE_FILE_NAME = re.compile(
    r'^(?P<country>.+)_(?:(?:expenses|revenues)_[^_]+|functions|agencies)_(?P<year>\d+)\.json$'
)


def budget_of_cache_file(name):
    """The (country slug, year) a cache file belongs to, or None if it is not a cache file."""
    folder, file_name = posixpath.split(name)
    match = CACHE_FILE_NAME.match(file_name) if folder == CACHE_FOLDER else None
    if not match:
        return None
    return match.group('country'), int(match.group('year'))


class Command(BaseCommand):
    help = (
        "List the budget JSON cache files under budgets/ whose budget (country and year) "
        "is no longer in the database, and delete them with --delete. "
        "Uses the configured file storage (S3 when AWS_STORAGE_BUCKET_NAME is set)."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            '--delete',
            action='store_true',
            help='Delete the cache files. Without this option they are only listed.',
        )
        parser.add_argument(
            '--max-delete-percent',
            type=float,
            default=50,
            help='Refuse to delete when more than this share of the cache files has no '
                 'budget, which usually means the database and the storage belong to '
                 'different environments. Default: 50.',
        )

    def handle(self, *args, **options):
        max_delete_percent = options['max_delete_percent']
        if not 0 <= max_delete_percent <= 100:
            raise CommandError('--max-delete-percent must be between 0 and 100.')

        # List the files before reading the budgets, so the cache of a budget
        # created while this runs is not in the list.
        names = sorted(iter_storage_files(default_storage, CACHE_FOLDER))
        budgets = set(Budget.objects.order_by().values_list('country__slug', 'year'))

        orphans = []
        cache_files = 0
        for name in names:
            budget = budget_of_cache_file(name)
            if budget is None:
                continue
            cache_files += 1
            if budget not in budgets:
                orphans.append(name)

        self.stdout.write(f'Scanning {CACHE_FOLDER}.')
        other_files = len(names) - cache_files
        if other_files:
            self.stdout.write(f'Left {_files(other_files)} alone: not named like a budget cache file.')

        if not orphans:
            self.stdout.write('No cache files without a budget found.')
            return

        count = len(orphans)
        percent = 100 * count / cache_files
        over_limit = percent > max_delete_percent
        limit_message = (
            f'{count} of {cache_files} cache files ({percent:.0f}%) have no budget in this database, '
            f'above the {max_delete_percent:g}% limit. Check that the database and the storage belong to '
            'the same environment. If the list is right, raise --max-delete-percent.'
        )

        delete = options['delete']
        if delete and over_limit:
            raise CommandError(f'Nothing was deleted. {limit_message}')

        for name in orphans:
            if delete:
                default_storage.delete(name)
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
