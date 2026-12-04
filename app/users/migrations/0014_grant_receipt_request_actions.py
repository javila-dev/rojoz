from django.db import migrations


SOURCE_KEY = "finance:receipt_request_generate_action"

NEW_PERMISSIONS = (
    (
        "finance:receipt_request_approve_action",
        "Aprobar solicitud de recibo",
        "finanzas/solicitudes-recibo/<str:solicitud_id>/aprobar/",
    ),
    (
        "finance:receipt_request_reject_action",
        "Rechazar solicitud de recibo",
        "finanzas/solicitudes-recibo/<str:solicitud_id>/rechazar/",
    ),
    (
        "finance:receipt_request_delete",
        "Eliminar solicitud de recibo",
        "finanzas/solicitudes-recibo/<str:solicitud_id>/eliminar/",
    ),
)


def grant_receipt_request_actions(apps, schema_editor):
    """Aprobar, rechazar y eliminar solicitudes de recibo.

    Los reciben los roles que ya podían generar el recibo desde una solicitud
    (la pantalla de aprobación), para no ampliar ni recortar quién decide.
    """
    RolePermission = apps.get_model("users", "RolePermission")
    roles = set(
        RolePermission.objects.filter(permission_key=SOURCE_KEY, allowed=True)
        .values_list("role_code", flat=True)
    )
    for role_code in roles:
        for key, label, path in NEW_PERMISSIONS:
            RolePermission.objects.update_or_create(
                role_code=role_code,
                permission_key=key,
                defaults={"allowed": True, "label": label, "path": path},
            )


class Migration(migrations.Migration):

    dependencies = [
        ("users", "0013_grant_contract_list"),
    ]

    operations = [
        migrations.RunPython(grant_receipt_request_actions, migrations.RunPython.noop),
    ]
