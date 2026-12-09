from django.db import migrations

NEW_KEY = "inventory:house_type_finishes"
LABEL = "Configurar acabados del tipo de casa"
PATH = "inventario/proyectos/<int:project_id>/tipos-casa/<int:pk>/acabados/"
SOURCE_KEY = "inventory:house_type_edit"


def grant(apps, schema_editor):
    """La pestaña Acabados la reciben los roles que ya editan tipos de casa."""
    RolePermission = apps.get_model("users", "RolePermission")
    roles = set(
        RolePermission.objects.filter(permission_key=SOURCE_KEY, allowed=True)
        .values_list("role_code", flat=True)
    )
    for role_code in roles:
        RolePermission.objects.update_or_create(
            role_code=role_code,
            permission_key=NEW_KEY,
            defaults={"allowed": True, "label": LABEL, "path": PATH},
        )


class Migration(migrations.Migration):

    dependencies = [
        ("users", "0015_grant_addendum_views"),
    ]

    operations = [
        migrations.RunPython(grant, migrations.RunPython.noop),
    ]
