from django.db import migrations


# (permiso nuevo, etiqueta, ruta, permiso del que se hereda)
NEW_PERMISSIONS = (
    (
        "sales:addendum_create",
        "Crear acta de adicional",
        "ventas/contrato/<uuid:pk>/adicionales/nuevo/",
        "sales:contract_edit_flow",
    ),
    (
        "sales:addendum_edit",
        "Editar acta de adicional",
        "ventas/contrato/<uuid:pk>/adicionales/<int:addendum_id>/editar/",
        "sales:contract_edit_flow",
    ),
    (
        "sales:addendum_preview",
        "Vista previa de cuotas del acta de adicional",
        "ventas/contrato/<uuid:pk>/adicionales/vista-previa/",
        "sales:contract_edit_flow",
    ),
    (
        "sales:addendum_detail",
        "Ver acta de adicional",
        "ventas/contrato/<uuid:pk>/adicionales/<int:addendum_id>/",
        "sales:contract_detail",
    ),
    (
        "sales:addendum_pdf",
        "Descargar PDF del acta de adicional",
        "ventas/contrato/<uuid:pk>/adicionales/<int:addendum_id>/acta.pdf",
        "sales:contract_detail",
    ),
    (
        "sales:addendum_signed_document",
        "Ver acta de adicional firmada",
        "ventas/contrato/<uuid:pk>/adicionales/<int:addendum_id>/acta-firmada.pdf",
        "sales:contract_detail",
    ),
    (
        "sales:addendum_sign",
        "Registrar acta de adicional firmada",
        "ventas/contrato/<uuid:pk>/adicionales/<int:addendum_id>/firmar/",
        "sales:contract_approve",
    ),
    (
        "sales:addendum_annul",
        "Anular acta de adicional",
        "ventas/contrato/<uuid:pk>/adicionales/<int:addendum_id>/anular/",
        "sales:contract_approve",
    ),
)


def grant_addendum_views(apps, schema_editor):
    """Actas de adicional.

    Crear y editar lo reciben los roles que ya pueden editar el contrato en el
    flujo de ventas; ver y descargar, los que ya ven el detalle del contrato;
    registrar la firma (que crea la obligación) y anular, los que aprueban
    contratos.
    """
    RolePermission = apps.get_model("users", "RolePermission")
    for key, label, path, source_key in NEW_PERMISSIONS:
        roles = set(
            RolePermission.objects.filter(permission_key=source_key, allowed=True)
            .values_list("role_code", flat=True)
        )
        for role_code in roles:
            RolePermission.objects.update_or_create(
                role_code=role_code,
                permission_key=key,
                defaults={"allowed": True, "label": label, "path": path},
            )


class Migration(migrations.Migration):

    dependencies = [
        ("users", "0014_grant_receipt_request_actions"),
    ]

    operations = [
        migrations.RunPython(grant_addendum_views, migrations.RunPython.noop),
    ]
