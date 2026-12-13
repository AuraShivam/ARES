"""Request and worker organization context for tenant-isolated ORM access."""

from contextlib import contextmanager
from contextvars import ContextVar


_organization_id = ContextVar("ares_organization_id", default=None)


def current_organization_id():
    return _organization_id.get()


def set_current_organization_id(value):
    return _organization_id.set(str(value) if value else None)


def reset_organization_context(token):
    _organization_id.reset(token)


@contextmanager
def organization_scope(organization_id):
    token = set_current_organization_id(organization_id)
    try:
        yield
    finally:
        reset_organization_context(token)


def default_organization_id():
    from .models import Organization

    return Organization.objects.filter(is_default=True, active=True).values_list("id", flat=True).first()


def active_organization_ids():
    """Return IDs for active organizations so background workers can scope work."""
    from .models import Organization

    return Organization.objects.filter(active=True).order_by("id").values_list("id", flat=True)


def effective_organization_id():
    return current_organization_id() or default_organization_id()


def organization_dashboard_group(organization_id):
    return f"ares.dashboard.events.{organization_id}"
