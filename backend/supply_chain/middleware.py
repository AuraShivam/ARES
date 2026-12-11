"""Ensure organization context never leaks between HTTP requests."""

from .tenant_context import reset_organization_context, set_current_organization_id


class OrganizationContextMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        token = set_current_organization_id(None)
        try:
            return self.get_response(request)
        finally:
            reset_organization_context(token)
