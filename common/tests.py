import io
import shutil
import tempfile
from io import StringIO
from unittest.mock import patch

from PIL import Image

from django.apps import apps
from django.contrib.auth.models import User
from django.core.files.base import ContentFile
from django.core.files.storage import FileSystemStorage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.db import models
from django.test import TestCase, TransactionTestCase

from apps.budget.choices import UploadCategoryChoices, UploadReportChoices, UploadStatusChoices
from apps.budget.models import Attachment, Budget, Upload
from apps.geo.models import Country


def _png_bytes():
    buffer = io.BytesIO()
    Image.new('RGB', (1, 1)).save(buffer, format='PNG')
    return buffer.getvalue()


class DeleteStoredFileTests(TransactionTestCase):
    def setUp(self):
        call_command('create_countries')
        self.user = User.objects.create(username='file-cleanup')
        self.country = Country.objects.get(slug='angola')
        self.budget = Budget.objects.create(country=self.country, year=2020)
        self.tmpdir = tempfile.mkdtemp()
        self.storage = FileSystemStorage(location=self.tmpdir)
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

    def _upload(self, name='report.csv'):
        return Upload.objects.create(
            budget=self.budget,
            file=SimpleUploadedFile(name, b'group,category\norganic,Health\n'),
            category=UploadCategoryChoices.EXPENSE,
            report=UploadReportChoices.OGE,
            status=UploadStatusChoices.SUCCESS,
            uploaded_by=self.user,
        )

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

    def test_dry_run_lists_orphans_without_deleting_them(self):
        upload = self._referenced_upload()
        orphan = self.storage.save('reports/angola/2019/stale.csv', ContentFile(b'old'))
        output = StringIO()

        call_command('cleanup_orphan_files', '--dry-run', stdout=output)

        text = output.getvalue()
        self.assertIn('reports/angola/2019/stale.csv', text)
        self.assertIn('Would delete 1 file.', text)
        self.assertTrue(self.storage.exists(orphan))
        self.assertTrue(self.storage.exists(upload.file.name))

    def test_command_deletes_unreferenced_files_and_keeps_the_rest(self):
        upload = self._referenced_upload()
        orphan = self.storage.save('reports/angola/2019/stale.csv', ContentFile(b'old'))
        cache = self.storage.save('budgets/angola_expenses_functional_2020.json', ContentFile(b'{}'))
        output = StringIO()

        call_command('cleanup_orphan_files', stdout=output)

        self.assertIn('Deleted reports/angola/2019/stale.csv', output.getvalue())
        self.assertFalse(self.storage.exists(orphan))
        self.assertTrue(self.storage.exists(upload.file.name))
        self.assertTrue(self.storage.exists(cache))

        output = StringIO()
        call_command('cleanup_orphan_files', stdout=output)
        self.assertIn('No orphan files found.', output.getvalue())
