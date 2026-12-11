from django.conf import settings
from django.db import migrations


DEFAULT_ORGANIZATION_NAME = "ARES Default Organization"
DEFAULT_ORGANIZATION_SLUG = "ares-default"


def backfill_default_organization(apps, schema_editor):
    """Attach legacy single-workspace data to a tenant before tenant-aware APIs run."""
    alias = schema_editor.connection.alias
    Organization = apps.get_model("supply_chain", "Organization")
    OrganizationMembership = apps.get_model("supply_chain", "OrganizationMembership")
    organization, _ = Organization.objects.using(alias).get_or_create(
        slug=DEFAULT_ORGANIZATION_SLUG,
        defaults={"name": DEFAULT_ORGANIZATION_NAME, "active": True, "is_default": True, "is_demo": False},
    )

    for model in apps.get_models():
        if model._meta.app_label != "supply_chain" or model._meta.model_name == "organizationmembership":
            continue
        try:
            field = model._meta.get_field("organization")
        except Exception:
            continue
        if not getattr(field.remote_field, "model", None) or field.remote_field.model._meta.label_lower != "supply_chain.organization":
            continue
        model._base_manager.using(alias).filter(organization_id__isnull=True).update(organization_id=organization.pk)

    User = apps.get_model(*settings.AUTH_USER_MODEL.split("."))
    for user in User.objects.using(alias).all().iterator():
        role = "organization_admin" if user.is_staff or user.is_superuser else "operator"
        OrganizationMembership.objects.using(alias).get_or_create(
            organization_id=organization.pk,
            user_id=user.pk,
            defaults={"role": role, "active": True},
        )


class Migration(migrations.Migration):
    dependencies = [
        ("supply_chain", "0026_organization_organizationmembership_and_more"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.RunPython(backfill_default_organization, migrations.RunPython.noop),
    ]
