"""Assign newly-created local accounts to the default ARES organization."""

from django.contrib.auth import get_user_model
from django.db.models.signals import post_migrate, post_save


def ensure_default_organization(sender, app_config, using="default", **kwargs):
    """Recreate the single-workspace tenant after test/development DB flushes."""
    if app_config.label != "supply_chain":
        return
    from .models import Organization

    Organization._base_manager.using(using).get_or_create(
        slug="ares-default",
        defaults={
            "name": "ARES Default Organization",
            "active": True,
            "is_default": True,
            "is_demo": False,
        },
    )


def ensure_default_membership(sender, instance, created, raw=False, **kwargs):
    if raw or not created:
        return
    from .models import Organization, OrganizationMembership

    organization = Organization.objects.filter(is_default=True, active=True).first()
    if organization is None:
        return
    role = "organization_admin" if instance.is_staff or instance.is_superuser else "operator"
    OrganizationMembership.objects.get_or_create(
        organization=organization, user=instance,
        defaults={"role": role, "active": True},
    )


def connect_tenant_signals():
    post_save.connect(ensure_default_membership, sender=get_user_model(),
                      dispatch_uid="ares.default_organization_membership", weak=False)
    post_migrate.connect(ensure_default_organization,
                         dispatch_uid="ares.default_organization", weak=False)
