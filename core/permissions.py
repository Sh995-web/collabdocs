"""
Role-based access helpers.

There is no login in this API. The caller identifies the acting user with
the `X-User-Id` header (a User UUID). Workspace roles then decide what that
user may do:

    admin  - everything, including managing members
    editor - create / edit documents, comment
    viewer - read and comment only
"""
import uuid

from rest_framework.exceptions import NotFound, PermissionDenied, ValidationError

from .models import User, WorkspaceMember

Role = WorkspaceMember.Role
EDIT_ROLES = (Role.ADMIN, Role.EDITOR)
ALL_ROLES = (Role.ADMIN, Role.EDITOR, Role.VIEWER)


def get_actor(request, required=True):
    raw = request.headers.get("X-User-Id")
    if not raw:
        if required:
            raise ValidationError({"X-User-Id": ["Header is required to identify the acting user."]})
        return None
    try:
        user_id = uuid.UUID(raw)
    except ValueError:
        raise ValidationError({"X-User-Id": ["Must be a valid UUID."]})
    try:
        return User.objects.get(pk=user_id)
    except User.DoesNotExist:
        raise NotFound(f"Acting user {raw} does not exist.")


def get_role(workspace_id, user):
    return (
        WorkspaceMember.objects.filter(workspace_id=workspace_id, user=user)
        .values_list("role", flat=True)
        .first()
    )


def require_role(workspace_id, user, allowed):
    role = get_role(workspace_id, user)
    if role is None:
        raise PermissionDenied("You are not a member of this workspace.")
    if role not in allowed:
        raise PermissionDenied(
            f"Your role '{role}' cannot perform this action. Required: {', '.join(allowed)}."
        )
    return role
