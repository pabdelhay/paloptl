import posixpath
from collections import namedtuple
from datetime import timedelta

from django.apps import apps
from django.db import models
from django.db.models import Q
from django.utils import timezone

DEFAULT_MIN_AGE = timedelta(hours=24)

OrphanScan = namedtuple('OrphanScan', 'prefixes orphans scanned too_recent')


class UnscopedUploadTo(Exception):
    """A file field has no folder prefix, so scanning storage would be unsafe."""

    def __init__(self, fields):
        self.fields = fields
        super().__init__(
            "These file fields have no storage folder, so their files cannot be "
            f"scanned without listing the whole bucket: {', '.join(fields)}"
        )


def normalize_storage_name(name):
    name = str(name).replace('\\', '/').lstrip('/')
    if name.startswith('./'):
        name = name[2:]
    return name


def prefix_for_upload_to(upload_to):
    if isinstance(upload_to, str):
        return normalize_storage_name(upload_to).strip('/')
    prefix = getattr(upload_to, 'storage_prefix', None)
    if not prefix:
        return ''
    return normalize_storage_name(prefix).strip('/')


def _file_fields():
    for model in apps.get_models():
        for field in model._meta.fields:
            if isinstance(field, models.FileField):
                yield model, field


def _file_columns():
    columns = {}
    for model, field in _file_fields():
        columns.setdefault(model, []).append(field.attname)
    return columns


def _rows(model):
    # A plain queryset, not the model's manager: modeltranslation managers
    # rewrite `report` to `report_<language>`, which leaves the base column unread.
    return models.QuerySet(model=model).order_by()


def referenced_storage_names():
    """File names still stored on a model, including translated file columns."""
    names = set()
    for model, columns in _file_columns().items():
        for row in _rows(model).values_list(*columns).iterator():
            for value in row:
                if value:
                    names.add(normalize_storage_name(value))
    return names


def referenced_names_among(names):
    """The given file names that some row still stores."""
    names = [name for name in names if name]
    if not names:
        return set()

    candidates = set(names) | {normalize_storage_name(name) for name in names}
    found = set()
    for model, columns in _file_columns().items():
        stores_a_candidate = Q()
        for column in columns:
            stores_a_candidate |= Q(**{f'{column}__in': candidates})
        for row in _rows(model).filter(stores_a_candidate).values_list(*columns):
            found.update(normalize_storage_name(value) for value in row if value)
    return {name for name in names if normalize_storage_name(name) in found}


def iter_storage_files(storage, prefix):
    try:
        directories, files = storage.listdir(prefix)
    except OSError:
        return

    for filename in files:
        name = normalize_storage_name(posixpath.join(prefix, filename) if prefix else filename)
        if posixpath.basename(name) in ('', '.', '..'):
            continue
        yield name

    for directory in directories:
        directory = normalize_storage_name(directory)
        if posixpath.basename(directory) in ('', '.', '..'):
            continue
        child = posixpath.join(prefix, directory) if prefix else directory
        yield from iter_storage_files(storage, child)


def _last_changed_before(storage, name, cutoff):
    modified = storage.get_modified_time(name)
    if timezone.is_naive(modified):
        modified = timezone.make_aware(modified)
    return modified <= cutoff


def collect_orphan_files(min_age=DEFAULT_MIN_AGE):
    """
    Scan the storage folders used by file fields for files that no row references.

    Only folders used by FileField/ImageField are listed. Other objects, including
    the budget JSON cache under budgets/, are left untouched.

    A file is written to storage before its row is committed, so an unreferenced
    file changed within min_age is counted as too recent instead of as an orphan.
    """
    referenced = referenced_storage_names()
    grouped = {}
    unscoped = []
    for model, field in _file_fields():
        prefix = prefix_for_upload_to(field.upload_to)
        if not prefix:
            unscoped.append(f'{model._meta.label}.{field.name}')
            continue
        storage, prefixes = grouped.setdefault(id(field.storage), (field.storage, set()))
        prefixes.add(prefix)

    if unscoped:
        raise UnscopedUploadTo(unscoped)

    cutoff = timezone.now() - min_age
    prefixes = sorted({prefix for _, model_prefixes in grouped.values() for prefix in model_prefixes})
    orphans = []
    too_recent = 0
    seen = set()
    for storage, model_prefixes in grouped.values():
        for prefix in sorted(model_prefixes):
            for name in iter_storage_files(storage, prefix):
                key = (id(storage), name)
                if key in seen:
                    continue
                seen.add(key)
                if name in referenced:
                    continue
                if min_age and not _last_changed_before(storage, name, cutoff):
                    too_recent += 1
                else:
                    orphans.append((storage, name))
    return OrphanScan(prefixes=prefixes, orphans=orphans, scanned=len(seen), too_recent=too_recent)
