"""
Business operations that must be atomic.

Views stay thin and call these functions. Each function wraps all of its
writes in a single transaction.atomic() block so that a failure anywhere
rolls everything back.
"""
import logging

from django.db import IntegrityError, transaction
from rest_framework.exceptions import ValidationError

from .exceptions import ConflictError
from .models import Document, DocumentVersion, Tag, Workspace, WorkspaceMember

logger = logging.getLogger("collabdocs")


def create_workspace(*, name, owner, is_active=True, initial_members=None):
    """
    Create a workspace and add the owner as an admin member in ONE atomic block.

    `initial_members` is an optional list of {"user": User, "role": str}.
    If any of them fails (e.g. duplicate), the workspace itself is rolled back.
    """
    with transaction.atomic():
        workspace = Workspace.objects.create(name=name, owner=owner, is_active=is_active)
        WorkspaceMember.objects.create(workspace=workspace, user=owner, role=WorkspaceMember.Role.ADMIN)

        for member in initial_members or []:
            try:
                # Savepoint so the IntegrityError doesn't poison the outer block;
                # we then re-raise to roll the whole thing back.
                with transaction.atomic():
                    WorkspaceMember.objects.create(workspace=workspace, user=member["user"], role=member["role"])
            except IntegrityError:
                raise ConflictError(
                    f"User {member['user'].pk} is listed more than once (or is the owner). "
                    "Workspace was not created."
                )

    logger.info("Workspace %s created by %s", workspace.pk, owner.pk)
    return workspace


def add_workspace_member(*, workspace, user, role):
    try:
        with transaction.atomic():
            return WorkspaceMember.objects.create(workspace=workspace, user=user, role=role)
    except IntegrityError:
        raise ConflictError(f"User {user.pk} is already a member of this workspace.")


def save_document_with_version(*, document, saved_by, tag_ids=None):
    """
    Save a Document and write a new DocumentVersion in ONE atomic block.

    The post_save signal writes the AuditLog row inside this same block.
    If `tag_ids` is given and any id is unknown, everything is rolled back:
    no document change, no version, no audit log.
    """
    with transaction.atomic():
        is_new = document._state.adding
        if not is_new:
            # Lock the row so two concurrent saves can't get the same version_number.
            Document.objects.select_for_update().only("id").get(pk=document.pk)

        document._actor = saved_by  # read by the post_save signal
        document.save()

        version_number = document.versions.count() + 1
        version = DocumentVersion.objects.create(
            document=document,
            content=document.content,
            version_number=version_number,
            saved_by=saved_by,
        )

        if tag_ids is not None:
            set_document_tags(document, tag_ids)

    logger.info("Document %s saved as v%s", document.pk, version.version_number)
    return document, version


def set_document_tags(document, tag_ids):
    """Replace a document's tags. Must be called inside an atomic block."""
    wanted = {str(t) for t in tag_ids}
    found = {str(pk) for pk in Tag.objects.filter(id__in=wanted).values_list("id", flat=True)}
    missing = sorted(wanted - found)
    if missing:
        # Raising here undoes everything done earlier in the enclosing atomic block.
        raise ValidationError({"tag_ids": [f"Unknown tag id(s): {', '.join(missing)}. Changes rolled back."]})
    document.tags.set(list(found))
