"""
End-to-end API tests. Run with:  python manage.py test core
Django creates a throwaway PostgreSQL test database using the .env credentials.
"""
import uuid

from rest_framework import status
from rest_framework.test import APITestCase

from core.models import AuditLog, Comment, Document, DocumentVersion, Tag, User, Workspace, WorkspaceMember


class BaseAPITest(APITestCase):
    def make_user(self, n):
        return User.objects.create(
            first_name=f"User{n}", last_name="Test", email=f"user{n}@example.com", phone=f"98765432{n:02d}"
        )

    def setUp(self):
        self.owner = self.make_user(1)
        self.editor = self.make_user(2)
        self.viewer = self.make_user(3)
        self.outsider = self.make_user(4)

        res = self.client.post("/api/workspaces/", {"name": "Engineering", "owner": str(self.owner.id)}, format="json")
        self.assertEqual(res.status_code, status.HTTP_201_CREATED, res.data)
        self.ws = Workspace.objects.get(pk=res.data["id"])
        WorkspaceMember.objects.create(workspace=self.ws, user=self.editor, role="editor")
        WorkspaceMember.objects.create(workspace=self.ws, user=self.viewer, role="viewer")

    def as_user(self, user):
        return {"HTTP_X_USER_ID": str(user.id)}

    def create_doc(self, title="Design Doc", content="first draft", by=None, **extra):
        body = {"title": title, "content": content, "workspace": str(self.ws.id),
                "created_by": str((by or self.owner).id), **extra}
        res = self.client.post("/api/documents/", body, format="json")
        self.assertEqual(res.status_code, status.HTTP_201_CREATED, res.data)
        return Document.objects.get(pk=res.data["id"])


class UserTests(BaseAPITest):
    def test_create_user(self):
        res = self.client.post("/api/users/", {
            "first_name": "Asha", "last_name": "Rao", "email": "ASHA@Example.com", "phone": "+919876500000"
        }, format="json")
        self.assertEqual(res.status_code, 201, res.data)
        self.assertEqual(res.data["email"], "asha@example.com")
        self.assertEqual(res.data["workspace_count"], 0)

    def test_url_without_trailing_slash_works(self):
        res = self.client.post("/api/users", {
            "first_name": "No", "last_name": "Slash", "email": "noslash@example.com", "phone": "9000011111"
        }, format="json")
        self.assertEqual(res.status_code, 201, res.data)
        self.assertEqual(self.client.get(f"/api/users/{res.data['id']}").status_code, 200)

    def test_invalid_email_and_phone_return_400(self):
        res = self.client.post("/api/users/", {
            "first_name": "A", "last_name": "B", "email": "not-an-email", "phone": "12"
        }, format="json")
        self.assertEqual(res.status_code, 400)
        self.assertIn("email", res.data["details"])
        self.assertIn("phone", res.data["details"])

    def test_duplicate_email_returns_409(self):
        res = self.client.post("/api/users/", {
            "first_name": "Dup", "last_name": "User", "email": self.owner.email, "phone": "9000000000"
        }, format="json")
        self.assertEqual(res.status_code, 409)
        self.assertIn("error", res.data)

    def test_search_filter(self):
        res = self.client.get("/api/users/?search=user2")
        self.assertEqual(res.status_code, 200)
        self.assertEqual([u["id"] for u in res.data], [str(self.editor.id)])

    def test_unknown_user_returns_404(self):
        res = self.client.get(f"/api/users/{uuid.uuid4()}/")
        self.assertEqual(res.status_code, 404)
        self.assertEqual(res.data["error"], "Resource not found.")


class WorkspaceTests(BaseAPITest):
    def test_owner_is_added_as_admin(self):
        member = WorkspaceMember.objects.get(workspace=self.ws, user=self.owner)
        self.assertEqual(member.role, WorkspaceMember.Role.ADMIN)

    def test_workspace_creation_rolls_back_on_duplicate_member(self):
        before = Workspace.objects.count()
        res = self.client.post("/api/workspaces/", {
            "name": "Rollback Demo",
            "owner": str(self.owner.id),
            "members": [{"user": str(self.editor.id), "role": "editor"},
                        {"user": str(self.editor.id), "role": "viewer"}],
        }, format="json")
        self.assertEqual(res.status_code, 409)
        self.assertEqual(Workspace.objects.count(), before)
        self.assertFalse(Workspace.objects.filter(name="Rollback Demo").exists())

    def test_add_member_and_duplicate_returns_409(self):
        url = f"/api/workspaces/{self.ws.id}/members/"
        res = self.client.post(url, {"user": str(self.outsider.id), "role": "viewer"}, format="json",
                               **self.as_user(self.owner))
        self.assertEqual(res.status_code, 201, res.data)
        res = self.client.post(url, {"user": str(self.outsider.id), "role": "editor"}, format="json",
                               **self.as_user(self.owner))
        self.assertEqual(res.status_code, 409)

    def test_member_role_custom_validation(self):
        url = f"/api/workspaces/{self.ws.id}/members/"
        res = self.client.post(url, {"user": str(self.outsider.id), "role": "superuser"}, format="json",
                               **self.as_user(self.owner))
        self.assertEqual(res.status_code, 400)
        self.assertIn("not a valid role", str(res.data["details"]["role"]))
        res = self.client.post(url, {"user": str(self.outsider.id), "role": " Editor "}, format="json",
                               **self.as_user(self.owner))
        self.assertEqual(res.status_code, 201, res.data)
        self.assertEqual(res.data["role"], "editor")

    def test_cannot_add_member_to_inactive_workspace(self):
        Workspace.objects.filter(pk=self.ws.pk).update(is_active=False)
        res = self.client.post(f"/api/workspaces/{self.ws.id}/members/", {"user": str(self.outsider.id)},
                               format="json", **self.as_user(self.owner))
        self.assertEqual(res.status_code, 400)
        self.assertIn("inactive", str(res.data["details"]))

    def test_non_admin_cannot_add_member(self):
        res = self.client.post(f"/api/workspaces/{self.ws.id}/members/",
                               {"user": str(self.outsider.id)}, format="json", **self.as_user(self.editor))
        self.assertEqual(res.status_code, 403)

    def test_missing_actor_header_returns_400(self):
        res = self.client.post(f"/api/workspaces/{self.ws.id}/members/",
                               {"user": str(self.outsider.id)}, format="json")
        self.assertEqual(res.status_code, 400)

    def test_retrieve_has_member_count(self):
        res = self.client.get(f"/api/workspaces/{self.ws.id}/")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.data["member_count"], 3)

    def test_list_members_nested_user(self):
        res = self.client.get(f"/api/workspaces/{self.ws.id}/members/")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(len(res.data), 3)
        self.assertIn("email", res.data[0]["user_detail"])

    def test_summary(self):
        doc = self.create_doc("A")
        self.create_doc("B", status="published")
        Comment.objects.create(document=doc, author=self.viewer, content="hi")
        res = self.client.get(f"/api/workspaces/{self.ws.id}/summary/")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.data["member_count"], 3)
        self.assertEqual(res.data["document_count"], 2)
        self.assertEqual(res.data["total_comments"], 1)
        self.assertEqual(res.data["members_by_role"], {"admin": 1, "editor": 1, "viewer": 1})
        self.assertEqual(res.data["documents_by_status"]["draft"], 1)
        self.assertEqual(res.data["documents_by_status"]["published"], 1)
        self.assertEqual(res.data["total_versions"], 2)

    def test_list_annotations_and_filters(self):
        res = self.client.get(f"/api/workspaces/?name=engin&member={self.viewer.id}")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(len(res.data), 1)
        self.assertEqual(res.data[0]["member_count"], 3)


class DocumentTests(BaseAPITest):
    def test_create_writes_version_1_and_audit_log(self):
        doc = self.create_doc()
        self.assertEqual(doc.versions.count(), 1)
        self.assertEqual(doc.versions.first().version_number, 1)
        log = AuditLog.objects.get(object_id=str(doc.id))
        self.assertEqual((log.action, log.model_name, log.actor_id), ("created", "Document", self.owner.id))

    def test_viewer_cannot_create(self):
        res = self.client.post("/api/documents/", {
            "title": "X", "workspace": str(self.ws.id), "created_by": str(self.viewer.id)
        }, format="json")
        self.assertEqual(res.status_code, 400)
        self.assertIn("created_by", res.data["details"])

    def test_update_increments_version_and_logs_updated(self):
        doc = self.create_doc()
        res = self.client.patch(f"/api/documents/{doc.id}/", {"content": "second draft"}, format="json",
                                **self.as_user(self.editor))
        self.assertEqual(res.status_code, 200, res.data)
        self.assertEqual(res.data["latest_version"], 2)
        self.assertEqual(sorted(doc.versions.values_list("version_number", flat=True)), [1, 2])
        log = AuditLog.objects.filter(object_id=str(doc.id)).first()  # newest first
        self.assertEqual(log.action, "updated")
        self.assertEqual(log.actor_id, self.editor.id)

    def test_update_rolls_back_on_unknown_tag(self):
        doc = self.create_doc()
        logs_before = AuditLog.objects.count()
        res = self.client.patch(f"/api/documents/{doc.id}/", {
            "content": "should not persist", "tag_ids": [str(uuid.uuid4())]
        }, format="json", **self.as_user(self.owner))
        self.assertEqual(res.status_code, 400)
        doc.refresh_from_db()
        self.assertEqual(doc.content, "first draft")
        self.assertEqual(doc.versions.count(), 1)
        self.assertEqual(AuditLog.objects.count(), logs_before)

    def test_viewer_cannot_update(self):
        doc = self.create_doc()
        res = self.client.patch(f"/api/documents/{doc.id}/", {"content": "x"}, format="json",
                                **self.as_user(self.viewer))
        self.assertEqual(res.status_code, 403)

    def test_list_filters(self):
        self.create_doc("Python guide", "intro")
        self.create_doc("Notes", "all about python", status="published")
        self.create_doc("Other", "nothing", status="archived")

        res = self.client.get("/api/documents/?search=python")
        self.assertEqual(len(res.data), 2)  # title OR content via Q
        res = self.client.get("/api/documents/?status=draft,published")
        self.assertEqual(len(res.data), 2)
        res = self.client.get("/api/documents/?status=bogus")
        self.assertEqual(res.status_code, 400)

    def test_tags_and_filter_by_tag(self):
        doc = self.create_doc()
        existing = Tag.objects.create(name="api")
        res = self.client.post(f"/api/documents/{doc.id}/tags/",
                               {"tags": ["Python", "django"], "tag_ids": [str(existing.id)]}, format="json",
                               **self.as_user(self.owner))
        self.assertEqual(res.status_code, 200, res.data)
        self.assertEqual(sorted(t["name"] for t in res.data["tags"]), ["api", "django", "python"])
        res = self.client.get("/api/documents/?tag=pyth")
        self.assertEqual([d["id"] for d in res.data], [str(doc.id)])

    def test_add_tags_validation(self):
        doc = self.create_doc()
        url = f"/api/documents/{doc.id}/tags/"
        self.assertEqual(self.client.post(url, {}, format="json", **self.as_user(self.owner)).status_code, 400)
        res = self.client.post(url, {"tag_ids": [str(uuid.uuid4())]}, format="json", **self.as_user(self.owner))
        self.assertEqual(res.status_code, 400)
        res = self.client.post(url, {"tags": ["x"]}, format="json", **self.as_user(self.viewer))
        self.assertEqual(res.status_code, 403)

    def test_versions_and_stats(self):
        doc = self.create_doc()
        self.client.patch(f"/api/documents/{doc.id}/", {"content": "v2 text here"}, format="json",
                          **self.as_user(self.owner))
        res = self.client.get(f"/api/documents/{doc.id}/versions/")
        self.assertEqual([v["version_number"] for v in res.data], [1, 2])
        Comment.objects.create(document=doc, author=self.viewer, content="hi")
        res = self.client.get(f"/api/documents/{doc.id}/stats/")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.data["version_count"], 2)
        self.assertEqual(res.data["comment_count"], 1)
        self.assertEqual(res.data["contributor_count"], 2)  # owner saved, viewer commented
        self.assertEqual(res.data["word_count"], 3)

    def test_versions_range_filter_and_versions_by_user(self):
        doc = self.create_doc()
        for i in range(3):  # v2, v3, v4
            self.client.patch(f"/api/documents/{doc.id}/", {"content": f"edit {i}"}, format="json",
                              **self.as_user(self.editor if i else self.owner))
        res = self.client.get(f"/api/documents/{doc.id}/versions/?from_version=2&to_version=3")
        self.assertEqual([v["version_number"] for v in res.data], [2, 3])
        res = self.client.get(f"/api/documents/{doc.id}/versions/?saved_by={self.editor.id}")
        self.assertEqual([v["version_number"] for v in res.data], [3, 4])
        self.assertEqual(self.client.get(f"/api/documents/{doc.id}/versions/?from_version=x").status_code, 400)

        res = self.client.get(f"/api/documents/{doc.id}/stats/")
        by_user = {row["user"]: row["versions"] for row in res.data["versions_by_user"]}
        self.assertEqual(by_user, {self.owner.id: 2, self.editor.id: 2})

    def test_put_requires_full_body(self):
        doc = self.create_doc()
        res = self.client.put(f"/api/documents/{doc.id}/", {"content": "only content"}, format="json",
                              **self.as_user(self.owner))
        self.assertEqual(res.status_code, 400)
        self.assertIn("title", res.data["details"])

    def test_delete_logs_deleted(self):
        doc = self.create_doc(by=self.editor)
        res = self.client.delete(f"/api/documents/{doc.id}/", **self.as_user(self.editor))
        self.assertEqual(res.status_code, 204)
        self.assertTrue(AuditLog.objects.filter(object_id=str(doc.id), action="deleted").exists())


class CommentTests(BaseAPITest):
    def test_threaded_replies(self):
        doc = self.create_doc()
        res = self.client.post("/api/comments/", {
            "document": str(doc.id), "author": str(self.viewer.id), "content": "Looks good"
        }, format="json")
        self.assertEqual(res.status_code, 201, res.data)
        parent_id = res.data["id"]
        res = self.client.post("/api/comments/", {
            "document": str(doc.id), "author": str(self.editor.id), "content": "Thanks!", "parent": parent_id
        }, format="json")
        self.assertEqual(res.status_code, 201, res.data)

        res = self.client.get(f"/api/comments/?document={doc.id}")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(len(res.data), 1)  # only the top-level comment; reply is nested
        self.assertEqual(res.data[0]["reply_count"], 1)
        self.assertEqual(res.data[0]["replies"][0]["content"], "Thanks!")

    def test_parent_from_other_document_rejected(self):
        doc1, doc2 = self.create_doc("one"), self.create_doc("two")
        parent = Comment.objects.create(document=doc1, author=self.owner, content="x")
        res = self.client.post("/api/comments/", {
            "document": str(doc2.id), "author": str(self.owner.id), "content": "y", "parent": str(parent.id)
        }, format="json")
        self.assertEqual(res.status_code, 400)
        self.assertIn("parent", res.data["details"])

    def test_outsider_cannot_comment(self):
        doc = self.create_doc()
        res = self.client.post("/api/comments/", {
            "document": str(doc.id), "author": str(self.outsider.id), "content": "hi"
        }, format="json")
        self.assertEqual(res.status_code, 400)


class TagAndAuditTests(BaseAPITest):
    def test_duplicate_tag_returns_409(self):
        self.assertEqual(self.client.post("/api/tags/", {"name": "python"}, format="json").status_code, 201)
        self.assertEqual(self.client.post("/api/tags/", {"name": " Python "}, format="json").status_code, 409)

    def test_tag_document_count(self):
        doc = self.create_doc()
        tag = Tag.objects.create(name="api")
        tag.documents.add(doc)
        res = self.client.get("/api/tags/?min_documents=1")
        self.assertEqual(res.data[0]["document_count"], 1)

    def test_audit_log_filters(self):
        doc = self.create_doc()
        self.client.patch(f"/api/documents/{doc.id}/", {"title": "Renamed"}, format="json",
                          **self.as_user(self.owner))
        res = self.client.get(f"/api/audit-logs/?object_id={doc.id}&action=updated")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(len(res.data), 1)
        self.assertEqual(res.data[0]["model_name"], "Document")

    def test_audit_log_actor_and_date_range(self):
        from django.utils import timezone
        self.create_doc()
        today = timezone.now().date().isoformat()
        res = self.client.get(f"/api/audit-logs/?actor={self.owner.id}&start_date={today}&end_date={today}")
        self.assertEqual(res.status_code, 200)
        self.assertGreaterEqual(len(res.data), 1)
        self.assertTrue(all(str(log["actor"]) == str(self.owner.id) for log in res.data))
        res = self.client.get(f"/api/audit-logs/?actor={self.owner.id}&start_date=2000-01-01&end_date=2000-01-02")
        self.assertEqual(res.data, [])
        res = self.client.get("/api/audit-logs/?start_date=2026-12-31&end_date=2026-01-01")
        self.assertEqual(res.status_code, 400)
        res = self.client.get("/api/audit-logs/?start_date=not-a-date")
        self.assertEqual(res.status_code, 400)


class MiddlewareTests(BaseAPITest):
    def test_request_is_logged_with_status_and_timing(self):
        with self.assertLogs("collabdocs.requests", level="INFO") as captured:
            self.client.get("/api/users/")
        line = captured.output[-1]
        self.assertIn("GET /api/users/ -> 200", line)
        self.assertIn("ms)", line)

    def test_middleware_prints_to_console(self):
        import io
        from contextlib import redirect_stdout
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.client.get("/api/tags/")
        self.assertRegex(buf.getvalue(), r"\[REQUEST\] GET /api/tags/ -> 200 \(\d+\.\d{2} ms\)")

    def test_response_time_header(self):
        res = self.client.get("/api/tags/")
        self.assertIn("X-Response-Time-ms", res)
