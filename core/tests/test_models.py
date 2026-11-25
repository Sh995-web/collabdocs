from django.db import IntegrityError, transaction
from django.test import TestCase

from core import services
from core.models import AuditLog, Document, DocumentVersion, User, WorkspaceMember


class ModelConstraintTests(TestCase):
    def setUp(self):
        self.user = User.objects.create(first_name="A", last_name="B", email="a@b.com", phone="9999999999")
        self.ws = services.create_workspace(name="WS1", owner=self.user)

    def test_unique_workspace_member(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            WorkspaceMember.objects.create(workspace=self.ws, user=self.user, role="viewer")

    def test_versions_are_numbered_per_document(self):
        d1 = Document(title="d1", content="x", workspace=self.ws, created_by=self.user)
        d2 = Document(title="d2", content="y", workspace=self.ws, created_by=self.user)
        services.save_document_with_version(document=d1, saved_by=self.user)
        services.save_document_with_version(document=d2, saved_by=self.user)
        d1.content = "x2"
        services.save_document_with_version(document=d1, saved_by=self.user)
        self.assertEqual(sorted(d1.versions.values_list("version_number", flat=True)), [1, 2])
        self.assertEqual(list(d2.versions.values_list("version_number", flat=True)), [1])
        self.assertEqual(DocumentVersion.objects.get(document=d1, version_number=2).content, "x2")

    def test_signal_detects_create_vs_update(self):
        doc = Document(title="t", content="c", workspace=self.ws, created_by=self.user)
        services.save_document_with_version(document=doc, saved_by=self.user)
        doc.title = "t2"
        services.save_document_with_version(document=doc, saved_by=self.user)
        actions = list(AuditLog.objects.filter(object_id=str(doc.id)).order_by("timestamp")
                       .values_list("action", flat=True))
        self.assertEqual(actions, ["created", "updated"])

    def test_comment_parent_set_null_on_delete(self):
        from core.models import Comment
        doc = Document(title="t", content="c", workspace=self.ws, created_by=self.user)
        services.save_document_with_version(document=doc, saved_by=self.user)
        parent = Comment.objects.create(document=doc, author=self.user, content="p")
        reply = Comment.objects.create(document=doc, author=self.user, content="r", parent=parent)
        parent.delete()
        reply.refresh_from_db()
        self.assertIsNone(reply.parent)
