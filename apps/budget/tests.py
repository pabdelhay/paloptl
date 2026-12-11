import copy
import csv
import shutil
import tempfile
from io import StringIO
from unittest.mock import patch

from django.contrib.auth.models import User
from django.core.files import File
from django.core.files.base import ContentFile
from django.core.files.storage import FileSystemStorage
from django.core.files.temp import NamedTemporaryFile
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase

from apps.budget.choices import UploadCategoryChoices, UploadReportChoices, ExpenseGroupChoices
from apps.budget.models import Budget, Upload, Expense
from apps.geo.models import Country


class BudgetAccountTestCase(TestCase):
    def setUp(self):
        call_command('create_countries')
        self.user = User.objects.create(username='user', is_superuser=True)
        self.country = Country.objects.first()
        self.budget = Budget.objects.create(country=self.country, year=2020)

    def test_infer_aggregated_value(self):
        f0 = Expense.objects.create(budget=self.budget, group=ExpenseGroupChoices.FUNCTIONAL,
                                    name="test function", code="f0")
        f0.budget_investment = 10
        f0.budget_operation = 20
        f0.execution_investment = 30
        f0.execution_operation = 40
        f0.save()

        # Test sibling
        inferred_budget_aggregated = f0.infer_aggregated_value('budget_aggregated')
        self.assertEqual(inferred_budget_aggregated, 30,
                         msg="Aggregated value should be sum of siblings")

        # Test sibling
        inferred_budget_aggregated = f0.infer_aggregated_value('execution_aggregated')
        self.assertEqual(inferred_budget_aggregated, 70,
                         msg="Aggregated value should be sum of siblings")

        # Test descendants
        f00 = Expense.objects.create(budget=self.budget, group=ExpenseGroupChoices.FUNCTIONAL, name="test subfunction",
                                     code="f00", parent=f0)
        f00.budget_investment = 5
        f00.save()
        f01 = Expense.objects.create(budget=self.budget, group=ExpenseGroupChoices.FUNCTIONAL, name="test subfunction1",
                                     code="f01", parent=f0)
        f01.budget_investment = 6
        f01.save()

        inferred_budget_aggregated = f0.infer_aggregated_value('budget_investment')
        self.assertEqual(inferred_budget_aggregated, 11,
                         msg="Aggregated value should be sum of descendants")

        # Test not possible to infer
        f01.budget_investment = None
        f01.save()
        inferred_budget_aggregated = f0.infer_aggregated_value('budget_investment')
        self.assertEqual(inferred_budget_aggregated, 5,
                         msg="Aggregated value should be sum of descendants, even there are descendants without "
                             "values set.")

    def test_update_inferred_values(self):
        f0 = Expense.objects.create(budget=self.budget, group=ExpenseGroupChoices.FUNCTIONAL, name="test function",
                                    code="f0")
        f0.budget_investment = 10
        f0.budget_operation = 20
        f0.execution_investment = 30
        f0.execution_operation = 40
        f0.save()
        inferred_values = f0.update_inferred_values()

        self.assertEqual(len(inferred_values.keys()), 2, msg="Only two inferred values should be created")

    def test_upload_validate(self):
        upload = Upload(budget=self.budget, category=UploadCategoryChoices.EXPENSE,
                        report=UploadReportChoices.OGE, uploaded_by=self.user)

        header = ['group', 'category_code', 'category', 'subcategory_code', 'subcategory', 'budget_aggregated',
                  'execution_aggregated']

        def write_data_to_file(data):
            file_name = f'budget_test.csv'
            output_file = NamedTemporaryFile(mode='w+')
            writer = csv.DictWriter(output_file, fieldnames=header, delimiter=',')
            writer.writeheader()
            for row in data:
                writer.writerow(row)
            file = File(output_file, name=file_name)
            return file

        # DATA OK
        data_ok = [
            {'group': "organic", 'category_code': 1, 'category': "Category 1",
             'subcategory_code': 'S1', 'subcategory': "Subcategory 1",
             'budget_aggregated': 100, 'execution_aggregated': 70},
            {'group': "organic", 'category_code': 1, 'category': "Category 1",
             'subcategory_code': 'S2', 'subcategory': "Subcategory 2",
             'budget_aggregated': 200, 'execution_aggregated': 150},
        ]

        data = copy.deepcopy(data_ok)
        upload.file = write_data_to_file(data)
        upload.save()
        validation_result = upload.validate()

        self.assertEqual(validation_result, True,
                         msg="Data should be valid.")

        # DATA WITH MULTIPLE CODES FOR SAME SUBCATEGORY
        data[1]['subcategory'] = data[0]['subcategory']
        upload.file = write_data_to_file(data)
        upload.save()
        validation_result = upload.validate()

        self.assertEqual(validation_result, False,
                         msg="Data should not be valid.")
        self.assertEqual(len(upload.errors), 1,
                         msg="There should be only one error.")
        error_msg = str(upload.errors[0].lower())
        msg_is_ok = "different codes for" in error_msg
        self.assertEqual(msg_is_ok, True,
                         msg="Error msg should contain 'different codes for...'")

        # DATA WITH MULTIPLE SUBCATEGORY NAMES FOR SAME CODE
        data = copy.deepcopy(data_ok)
        data[1]['subcategory_code'] = data[0]['subcategory_code']
        upload.file = write_data_to_file(data)
        upload.save()
        validation_result = upload.validate()

        self.assertEqual(validation_result, False,
                         msg="Data should not be valid.")
        error_msg = str(upload.errors[0].lower())
        msg_is_ok = "different names for" in error_msg
        self.assertEqual(msg_is_ok, True,
                         msg="Error msg should contain 'different names for...'")


class CleanupBudgetJsonFilesTests(TestCase):
    def setUp(self):
        call_command('create_countries', stdout=StringIO())
        self.angola = Country.objects.get(slug='angola')
        self.sao_tome = Country.objects.get(slug='sao-tome-e-principe')
        self.tmpdir = tempfile.mkdtemp()
        self.storage = FileSystemStorage(location=self.tmpdir)
        storage_patch = patch(
            'apps.budget.management.commands.cleanup_budget_json_files.default_storage', self.storage
        )
        storage_patch.start()
        self.addCleanup(storage_patch.stop)
        self.addCleanup(shutil.rmtree, self.tmpdir, ignore_errors=True)

    def _write_cache_files(self, country, year):
        """Store the cache files a budget of this country and year would write."""
        paths = [path.replace('\\', '/') for path in Budget(country=country, year=year).json_cache_paths()]
        for path in paths:
            self.storage.save(path, ContentFile(b'{}'))
        return paths

    def _run(self, *args):
        output = StringIO()
        call_command('cleanup_budget_json_files', *args, stdout=output)
        return output.getvalue()

    def test_command_lists_files_without_a_budget_and_deletes_nothing_by_default(self):
        Budget.objects.create(country=self.angola, year=2020)
        self._write_cache_files(self.angola, 2020)
        orphans = self._write_cache_files(self.angola, 2019)

        text = self._run()

        for path in orphans:
            self.assertIn(f'Would delete {path}', text)
            self.assertTrue(self.storage.exists(path))
        self.assertIn('Would delete 4 files.', text)

    def test_delete_removes_only_the_files_without_a_budget(self):
        Budget.objects.create(country=self.angola, year=2020)
        Budget.objects.create(country=self.angola, year=2021, is_active=False)
        Budget.objects.create(country=self.sao_tome, year=2019)
        kept = (
            self._write_cache_files(self.angola, 2020)
            + self._write_cache_files(self.angola, 2021)
            + self._write_cache_files(self.sao_tome, 2019)
        )
        # Same year as a São Tomé budget and same country as the Angola ones.
        orphans = self._write_cache_files(self.angola, 2019) + self._write_cache_files(self.sao_tome, 2020)
        # Names used before expenses and revenues existed.
        kept.append(self.storage.save('budgets/angola_functions_2020.json', ContentFile(b'{}')))
        orphans.append(self.storage.save('budgets/angola_agencies_2015.json', ContentFile(b'{}')))
        other = self.storage.save('budgets/notes.json', ContentFile(b'{}'))

        text = self._run('--delete')

        self.assertIn('Deleted 9 files.', text)
        self.assertIn('Left 1 file alone', text)
        for path in orphans:
            self.assertFalse(self.storage.exists(path), path)
        for path in kept + [other]:
            self.assertTrue(self.storage.exists(path), path)

        self.assertIn('No cache files without a budget found.', self._run('--delete'))

    def test_delete_refuses_when_most_cache_files_have_no_budget(self):
        # What a run against another environment's database looks like.
        orphans = self._write_cache_files(self.angola, 2020)

        with self.assertRaisesMessage(CommandError, 'Nothing was deleted. 4 of 4 cache files (100%)'):
            self._run('--delete')

        for path in orphans:
            self.assertTrue(self.storage.exists(path))
        self.assertIn('--delete would refuse', self._run())

        self._run('--delete', '--max-delete-percent', '100')

        for path in orphans:
            self.assertFalse(self.storage.exists(path))

    def test_command_finds_nothing_when_the_cache_folder_does_not_exist(self):
        self.assertIn('No cache files without a budget found.', self._run('--delete'))
