"""
post_save receiver on Document that writes an AuditLog row.

Because services.save_document_with_version() calls document.save() inside a
transaction.atomic() block, this receiver runs inside that same block: if
anything later in the block fails, the AuditLog row is rolled back together
with the document and its version.
"""
import logging

from django.db.models.signals import post_save, pre_save
from django.dispatch import receiver

from .models import AuditLog, Document

logger = logging.getLogger("collabdocs")


@receiver(pre_save, sender=Document)
def remember_if_new(sender, instance, **kwargs):
    # By post_save, Django has already flipped _state.adding to False, so we
    # capture it here. post_save then reads instance._was_adding.
    instance._was_adding = instance._state.adding


@receiver(post_save, sender=Document)
def write_document_audit_log(sender, instance, created, raw=False, **kwargs):
    if raw:  # skip fixture loading
        return

    was_adding = getattr(instance, "_was_adding", created)
    action = AuditLog.Action.CREATED if was_adding else AuditLog.Action.UPDATED

    # Spec: actor is created_by. If the service layer attached the user who
    # actually performed this save (e.g. an editor updating someone else's
    # doc), prefer that so the log is accurate.
    actor = getattr(instance, "_actor", None) or instance.created_by

    AuditLog.objects.create(
        actor=actor,
        action=action,
        model_name="Document",
        object_id=str(instance.pk),
    )
    logger.info("AuditLog: %s Document %s by %s", action, instance.pk, getattr(actor, "pk", None))
