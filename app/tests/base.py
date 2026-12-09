from django.apps import apps
from django.core.files.storage import InMemoryStorage
from django.db.models import FileField
from django.test import TestCase

from users.models import RoleCode, RolePermission

from .factories import Factory


def _remote_file_fields():
    """FileFields guardados en S3/MinIO: en pruebas nunca deben tocar la red."""
    from storages.backends.s3boto3 import S3Boto3Storage

    for model in apps.get_models():
        for field in model._meta.get_fields():
            if isinstance(field, FileField) and isinstance(field.storage, S3Boto3Storage):
                yield field


class BaseAppTestCase(TestCase):
    default_password = "pass1234"

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._swapped_storages = []
        for field in _remote_file_fields():
            cls._swapped_storages.append((field, field.storage))
            field.storage = InMemoryStorage()

    @classmethod
    def tearDownClass(cls):
        for field, storage in cls._swapped_storages:
            field.storage = storage
        super().tearDownClass()

    def make_user(self, *, role=RoleCode.ADMIN, **kwargs):
        return Factory.user(role=role, password=self.default_password, **kwargs)

    def login_as(self, user):
        self.client.force_login(user)
        return user

    def grant_permissions(self, role_code, permission_keys):
        for key in permission_keys:
            RolePermission.objects.update_or_create(
                role_code=role_code,
                permission_key=key,
                defaults={"allowed": True, "label": key, "path": ""},
            )
