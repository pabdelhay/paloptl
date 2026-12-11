import io
import os
import shutil
import tempfile
import time
from io import StringIO
from unittest.mock import patch

from PIL import Image

from django.apps import apps
from django.contrib.auth.models import User
from django.core.files.base import ContentFile
from django.core.files.storage import FileSystemStorage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import models
from django.test import TestCase, TransactionTestCase

from apps.budget.choices import UploadCategoryChoices, UploadReportChoices, UploadStatusChoices
from apps.budget.models import Attachment, Budget, TransparencyIndex, Upload
from apps.geo.models import Country


def _png_bytes():
    buffer = io.BytesIO()
    Image.new('RGB', (1, 1)).save(buffer, format='PNG')
    return buffer.getvalue()


class OverwritingStorage(FileSystemStorage):
    """Keeps the requested name, like S3 storage with AWS_S3_FILE_OVERWRITE on."""

    def get_available_name(self, name, max_length=None):
        if self.exists(name):
            self.delete(name)
        return name


class StoredFilesMixin:
    storage_class = FileSystemStorage

    def setUp(self):
        call_command('create_countries')
        self.user = User.objects.create(username='file-cleanup')
        self.country = Country.objects.get(slug='angola')
        self.budget = Budget.objects.create(country=self.country, year=2020)
        self.tmpdir = tempfile.mkdtemp()
        self.storage = self.storage_class(location=self.tmpdir)
        self._storage_patch = patch('django.core.files.storage.default_storage', self.storage)
        self._storage_patch.start()
        self._original_storages = []
        for model in (Upload, Attachment, Budget):
            for field in model._meta.fields:
                if isinstance(field, models.FileField):
                    self._original_storages.append((field, field.storage))
                    field.storage = self.storage

    def tearDown(self):
        self._storage_patch.stop()
        for field, storage in self._original_storages:
            field.storage = storage
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def _write_cache_files(self, budget):
        for path in budget.json_cache_paths():
            self.storage.save(path, ContentFile(b'{}'))

    def _upload(self, name='report.csv', status=UploadStatusChoices.SUCCESS):
        return Upload.objects.create(
            budget=self.budget,
            file=SimpleUploadedFile(name, b'group,category\norganic,Health\n'),
            category=UploadCategoryChoices.EXPENSE,
            report=UploadReportChoices.OGE,
            status=status,
            uploaded_by=self.user,
        )


class DeleteStoredFileTests(StoredFilesMixin, TransactionTestCase):
    def test_deleting_an_upload_removes_the_file_from_storage(self):
        upload = self._upload()
        name = upload.file.name
        self.assertTrue(self.storage.exists(name))

        upload.delete()

        self.assertFalse(Upload.objects.filter(pk=upload.pk).exists())
        self.assertFalse(self.storage.exists(name))

    def test_queryset_delete_removes_the_file_from_storage(self):
        upload = self._upload('bulk.csv')
        name = upload.file.name

        Upload.objects.filter(pk=upload.pk).delete()

        self.assertFalse(self.storage.exists(name))

    def test_deleting_a_budget_removes_cascaded_upload_files(self):
        upload = self._upload('cascade.csv')
        name = upload.file.name

        self.budget.delete()

        self.assertFalse(self.storage.exists(name))

    def test_deleting_a_budget_removes_its_json_cache_files(self):
        self._write_cache_files(self.budget)
        other = Budget.objects.create(country=self.country, year=2021)
        self._write_cache_files(other)
        deleted_paths = self.budget.json_cache_paths()
        kept_paths = other.json_cache_paths()

        self.budget.delete()

        self.assertEqual(
            sorted(path.replace('\\', '/') for path in deleted_paths),
            [
                'budgets/angola_expenses_functional_2020.json',
                'budgets/angola_expenses_organic_2020.json',
                'budgets/angola_revenues_nature_2020.json',
                'budgets/angola_revenues_source_2020.json',
            ],
        )
        for path in deleted_paths:
            self.assertFalse(self.storage.exists(path))
        for path in kept_paths:
            self.assertTrue(self.storage.exists(path))

    def test_queryset_delete_removes_json_cache_files(self):
        self._write_cache_files(self.budget)
        paths = self.budget.json_cache_paths()

        Budget.objects.filter(pk=self.budget.pk).delete()

        for path in paths:
            self.assertFalse(self.storage.exists(path))

    def test_deleting_an_attachment_removes_file_and_thumbnail(self):
        attachment = Attachment.objects.create(
            title='notes',
            file=SimpleUploadedFile('notes.csv', b'a,b\n'),
            thumbnail=SimpleUploadedFile('notes.png', _png_bytes()),
        )
        file_name = attachment.file.name
        thumbnail_name = attachment.thumbnail.name

        attachment.delete()

        self.assertFalse(self.storage.exists(file_name))
        self.assertFalse(self.storage.exists(thumbnail_name))


class DeleteSharedFileTests(StoredFilesMixin, TransactionTestCase):
    storage_class = OverwritingStorage

    def test_removing_a_failed_upload_keeps_the_file_a_later_upload_shares(self):
        failed = self._upload('despesas.csv', status=UploadStatusChoices.VALIDATION_ERROR)
        fixed = self._upload('despesas.csv')
        name = fixed.file.name
        self.assertEqual(failed.file.name, name)

        # The query behind the "remove uploads with error" admin action.
        self.budget.uploads.filter(status__in=UploadStatusChoices.get_error_status()).delete()

        self.assertTrue(Upload.objects.filter(pk=fixed.pk).exists())
        self.assertTrue(self.storage.exists(name))

        fixed.delete()

        self.assertFalse(self.storage.exists(name))

    def test_deleting_an_attachment_keeps_the_file_another_attachment_shares(self):
        first = Attachment.objects.create(title='first', file=SimpleUploadedFile('report.pdf', b'1'))
        second = Attachment.objects.create(title='second', file=SimpleUploadedFile('report.pdf', b'2'))
        name = second.file.name
        self.assertEqual(first.file.name, name)

        first.delete()

        self.assertTrue(self.storage.exists(name))


class CleanupOrphanFilesTests(TestCase):
    def setUp(self):
        call_command('create_countries')
        self.user = User.objects.create(username='orphan-cleanup')
        self.country = Country.objects.get(slug='angola')
        self.budget = Budget.objects.create(country=self.country, year=2020)
        self.tmpdir = tempfile.mkdtemp()
        self.storage = FileSystemStorage(location=self.tmpdir)
        self._original_storages = []
        for model in apps.get_models():
            for field in model._meta.fields:
                if isinstance(field, models.FileField):
                    self._original_storages.append((field, field.storage))
                    field.storage = self.storage

    def tearDown(self):
        for field, storage in self._original_storages:
            field.storage = storage
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def _referenced_upload(self):
        return Upload.objects.create(
            budget=self.budget,
            file=SimpleUploadedFile('live.csv', b'group,category\norganic,Health\n'),
            category=UploadCategoryChoices.EXPENSE,
            report=UploadReportChoices.OGE,
            status=UploadStatusChoices.SUCCESS,
            uploaded_by=self.user,
        )

    def _old_file(self, name):
        """A stored file last changed two days ago, past the default minimum age."""
        name = self.storage.save(name, ContentFile(b'old'))
        two_days_ago = time.time() - 2 * 24 * 60 * 60
        os.utime(self.storage.path(name), (two_days_ago, two_days_ago))
        return name

    def test_command_lists_orphans_without_deleting_them_by_default(self):
        upload = self._referenced_upload()
        orphan = self._old_file('reports/angola/2019/stale.csv')
        output = StringIO()

        call_command('cleanup_orphan_files', stdout=output)

        text = output.getvalue()
        self.assertIn('Would delete reports/angola/2019/stale.csv', text)
        self.assertIn('Would delete 1 file.', text)
        self.assertTrue(self.storage.exists(orphan))
        self.assertTrue(self.storage.exists(upload.file.name))

    def test_delete_removes_unreferenced_files_and_keeps_the_rest(self):
        upload = self._referenced_upload()
        orphan = self._old_file('reports/angola/2019/stale.csv')
        cache = self._old_file('budgets/angola_expenses_functional_2020.json')
        output = StringIO()

        call_command('cleanup_orphan_files', '--delete', stdout=output)

        self.assertIn('Deleted reports/angola/2019/stale.csv', output.getvalue())
        self.assertFalse(self.storage.exists(orphan))
        self.assertTrue(self.storage.exists(upload.file.name))
        self.assertTrue(self.storage.exists(cache))

        output = StringIO()
        call_command('cleanup_orphan_files', '--delete', stdout=output)
        self.assertIn('No orphan files found.', output.getvalue())

    def test_delete_keeps_a_file_named_only_in_the_base_column_of_a_translated_field(self):
        # Rows saved before report_pt and report_en existed name their file in
        # `report` only. The model's manager reads the translated columns instead.
        self._referenced_upload()
        name = self._old_file('results/legacy-report.pdf')
        index = TransparencyIndex.objects.create(country=self.country, year=2021)
        models.QuerySet(model=TransparencyIndex).filter(pk=index.pk).update(report=name)
        output = StringIO()

        call_command('cleanup_orphan_files', '--delete', stdout=output)

        self.assertIn('No orphan files found.', output.getvalue())
        self.assertTrue(self.storage.exists(name))

    def test_delete_leaves_recently_changed_files_alone(self):
        self._referenced_upload()
        recent = self.storage.save('reports/angola/2019/just-uploaded.csv', ContentFile(b'new'))
        output = StringIO()

        call_command('cleanup_orphan_files', '--delete', stdout=output)

        self.assertIn('Left 1 file alone', output.getvalue())
        self.assertTrue(self.storage.exists(recent))

        call_command('cleanup_orphan_files', '--delete', '--min-age-hours', '0', stdout=StringIO())

        self.assertFalse(self.storage.exists(recent))

    def test_delete_refuses_when_most_scanned_files_are_unreferenced(self):
        # What a run against another environment's database looks like.
        orphans = [self._old_file(f'reports/angola/2019/stale{i}.csv') for i in range(3)]

        with self.assertRaisesMessage(CommandError, 'Nothing was deleted. 3 of 3 scanned files (100%)'):
            call_command('cleanup_orphan_files', '--delete', stdout=StringIO())

        for orphan in orphans:
            self.assertTrue(self.storage.exists(orphan))

        output = StringIO()
        call_command('cleanup_orphan_files', stdout=output)
        self.assertIn('--delete would refuse', output.getvalue())

        call_command('cleanup_orphan_files', '--delete', '--max-delete-percent', '100', stdout=StringIO())

        for orphan in orphans:
            self.assertFalse(self.storage.exists(orphan))
