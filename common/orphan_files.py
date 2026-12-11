import posixpath

from django.apps import apps
from django.db import models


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


def referenced_storage_names():
    """File names still stored on a model, including translated file columns."""
    fields_by_model = {}
    for model, field in _file_fields():
        fields_by_model.setdefault(model, []).append(field.attname)

    names = set()
    for model, columns in fields_by_model.items():
        rows = model._base_manager.values_list(*columns).iterator()
        for row in rows:
            for value in row:
                if value:
                    names.add(normalize_storage_name(value))
    return names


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


def collect_orphan_files():
    """
    Return storage folders to scan and files in those folders that no row references.

    Only folders used by FileField/ImageField are listed. Other objects, including
    the budget JSON cache under budgets/, are left untouched.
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

    prefixes = sorted({prefix for _, model_prefixes in grouped.values() for prefix in model_prefixes})
    orphans = []
    seen = set()
    for storage, model_prefixes in grouped.values():
        for prefix in sorted(model_prefixes):
            for name in iter_storage_files(storage, prefix):
                key = (id(storage), name)
                if key in seen or name in referenced:
                    continue
                seen.add(key)
                orphans.append((storage, name))
    return prefixes, orphans
