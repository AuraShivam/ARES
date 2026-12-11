from rest_framework.permissions import BasePermission


class OrganizationRolePermission(BasePermission):
    message = "Your ARES organization role is read-only."

    def has_permission(self, request, view):
        if request.method in {"GET", "HEAD", "OPTIONS"}:
            return True
        return getattr(request, "ares_organization_role", None) != "viewer"


class IsSupplyChainApprover(BasePermission):
    message = "Approval decisions require the ARES approver role."

    def has_permission(self, request, view):
        user = request.user
        return bool(
            user
            and user.is_authenticated
            and (
                user.is_staff
                or user.groups.filter(name="ares_approvers").exists()
                or getattr(request, "ares_organization_role", None) in {"organization_admin", "risk_analyst"}
            )
        )
