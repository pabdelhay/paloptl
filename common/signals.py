from django.db import models, transaction

from common.orphan_files import referenced_names_among


def _files_to_delete(instance):
    removals = []
    seen = set()

    def add(storage, name):
        if not name:
            return
        key = (id(storage), name)
        if key in seen:
            return
        seen.add(key)
        removals.append((storage, name))

    for field in instance._meta.fields:
        if isinstance(field, models.FileField):
            add(field.storage, getattr(instance, field.name).name)

    # Resolve cache paths now. on_commit runs after the transaction, when a
    # cascaded country delete may already have removed the row we need for the slug.
    cache_paths = getattr(instance, 'json_cache_paths', None)
    if cache_paths:
        from django.core.files.storage import default_storage
        for path in cache_paths():
            add(default_storage, path)

    return removals


def delete_files_on_model_delete(sender, instance, **kwargs):
    """Delete stored files after the row is removed.

    Model.delete() and QuerySet.delete() remove the database row only. With
    S3-backed storage that leaves the object in the bucket. Budget JSON cache
    files are included, even though they are not stored on a FileField.
    """
    removals = _files_to_delete(instance)
    if not removals:
        return

    def _remove_files():
        # Rows can share a file: with AWS_S3_FILE_OVERWRITE on, uploads with the
        # same name were stored under the same key.
        in_use = referenced_names_among(name for _, name in removals)
        for storage, name in removals:
            if name not in in_use:
                storage.delete(name)

    # Wait until the surrounding transaction commits, so a rolled-back delete
    # does not remove a file the database row still points at.
    transaction.on_commit(_remove_files)


def connect_file_cleanup():
    from django.apps import apps
    from django.db.models.signals import post_delete

    for model in apps.get_models():
        has_file = any(isinstance(field, models.FileField) for field in model._meta.fields)
        if not has_file:
            continue
        post_delete.connect(
            delete_files_on_model_delete,
            sender=model,
            dispatch_uid=f'{model._meta.label_lower}.delete_files_from_storage',
        )
