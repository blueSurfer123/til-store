from rest_framework.permissions import SAFE_METHODS, BasePermission

from .models import User


class IsDeveloperOwner(BasePermission):
    def has_permission(self, request, view):
        if not request.user.is_authenticated:
            return False
        if getattr(view, 'action', None) == 'create':
            return getattr(request.user, 'role', None) == 'developer'
        return True

    def has_object_permission(self, request, view, obj):
        if request.user == obj.developer:
            return True
        else:
            return False


class IsDeveloper(BasePermission):
    message = "A developer account is required for this action."

    def has_permission(self, request, view):
        return bool(
            request.user.is_authenticated
            and request.user.role == User.Role.DEVELOPER
        )


class IsOwnerOrReadOnly(BasePermission):
    message = "Only the owner can modify this resource."

    def has_object_permission(self, request, view, obj):
        if request.method in SAFE_METHODS:
            return True
        owner = getattr(obj, "developer", None) or getattr(obj, "user", None)
        return owner == request.user

# Admin panel access comes from this group, not User.role, since users
# pick their own role at registration. Granted with: manage.py make_admin
ADMIN_GROUP = "Admins"


def is_admin(user):
    if not (user and user.is_authenticated and user.is_active):
        return False
    return any(group.name == ADMIN_GROUP for group in user.groups.all())


class IsAdmin(BasePermission):
    message = "An admin account is required for this action."

    def has_permission(self, request, view):
        return is_admin(request.user)