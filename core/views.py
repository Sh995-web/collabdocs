import logging

from django.db import IntegrityError, transaction
from django.db.models import Count, Max, Prefetch, Q
from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.response import Response

from . import services
from .exceptions import ConflictError
from .filters import parse_bool, parse_csv, parse_dt, parse_uuid
from .models import AuditLog, Comment, Document, DocumentVersion, Tag, User, Workspace, WorkspaceMember
from .permissions import ALL_ROLES, EDIT_ROLES, Role, get_actor, require_role
from .serializers import (
    AuditLogSerializer,
    CommentSerializer,
    DocumentSerializer,
    DocumentTagsSerializer,
    DocumentVersionSerializer,
    TagSerializer,
    UserSerializer,
    WorkspaceMemberSerializer,
    WorkspaceSerializer,
)

logger = logging.getLogger("collabdocs")


def save_or_conflict(serializer, message):
    """Save inside a savepoint; turn unique-constraint violations into 409 Conflict."""
    try:
        with transaction.atomic():
            return serializer.save()
    except IntegrityError:
        raise ConflictError(message)


# ---------------------------------------------------------------------------
# Users
# ---------------------------------------------------------------------------
class UserViewSet(viewsets.ModelViewSet):
    """
    /api/users/          GET list, POST create
    /api/users/{id}/     GET, PUT, PATCH, DELETE

    Filters: ?search= (first/last name or email, icontains), ?created_after=, ?created_before=
    """
    serializer_class = UserSerializer

    def get_queryset(self):
        qs = User.objects.annotate(workspace_count=Count("memberships", distinct=True))
        p = self.request.query_params
        if search := p.get("search"):
            qs = qs.filter(
                Q(first_name__icontains=search) | Q(last_name__icontains=search) | Q(email__icontains=search)
            )
        if after := parse_dt(p, "created_after"):
            qs = qs.filter(created_at__gte=after)
        if before := parse_dt(p, "created_before", end_of_day=True):
            qs = qs.filter(created_at__lte=before)
        return qs

    def perform_create(self, serializer):
        user = save_or_conflict(serializer, "A user with this email or phone already exists.")
        logger.info("User %s created", user.pk)

    def perform_update(self, serializer):
        save_or_conflict(serializer, "Another user already has this email or phone.")


# ---------------------------------------------------------------------------
# Workspaces
# ---------------------------------------------------------------------------
class WorkspaceViewSet(viewsets.ModelViewSet):
    """
    /api/workspaces/                    GET list, POST create (owner becomes admin, atomically)
    /api/workspaces/{id}/               GET, PUT, PATCH, DELETE (admin only, X-User-Id)
    /api/workspaces/{id}/members/       GET list, POST add (admin only)  -> 409 on duplicate
    /api/workspaces/{id}/summary/       GET doc count, member count, total comments

    Filters: ?name= (icontains), ?is_active=, ?owner=, ?member=, ?created_after=, ?created_before=
    """
    serializer_class = WorkspaceSerializer

    def get_queryset(self):
        qs = Workspace.objects.select_related("owner").annotate(
            member_count=Count("members", distinct=True),
            document_count=Count("documents", distinct=True),
        )
        p = self.request.query_params
        if name := p.get("name"):
            qs = qs.filter(name__icontains=name)
        if (active := parse_bool(p, "is_active")) is not None:
            qs = qs.filter(is_active=active)
        if owner := parse_uuid(p, "owner"):
            qs = qs.filter(owner_id=owner)
        if member := parse_uuid(p, "member"):
            ids = WorkspaceMember.objects.filter(user_id=member).values_list("workspace_id", flat=True)
            qs = qs.filter(id__in=ids)
        if after := parse_dt(p, "created_after"):
            qs = qs.filter(created_at__gte=after)
        if before := parse_dt(p, "created_before", end_of_day=True):
            qs = qs.filter(created_at__lte=before)
        return qs

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        workspace = services.create_workspace(
            name=data["name"],
            owner=data["owner"],
            is_active=data.get("is_active", True),
            initial_members=data.get("members"),
        )
        out = self.get_serializer(self.get_queryset().get(pk=workspace.pk))
        return Response(out.data, status=status.HTTP_201_CREATED)

    def update(self, request, *args, **kwargs):
        workspace = self.get_object()
        require_role(workspace.pk, get_actor(request), (Role.ADMIN,))
        return super().update(request, *args, **kwargs)

    def destroy(self, request, *args, **kwargs):
        workspace = self.get_object()
        actor = get_actor(request)
        if actor.pk != workspace.owner_id:
            raise PermissionDenied("Only the workspace owner can delete it.")
        return super().destroy(request, *args, **kwargs)

    @action(detail=True, methods=["get", "post"])
    def members(self, request, pk=None):
        workspace = self.get_object()

        if request.method == "GET":
            qs = WorkspaceMember.objects.filter(workspace=workspace).select_related("user")
            if roles := parse_csv(request.query_params, "role", allowed=Role.values):
                qs = qs.filter(role__in=roles)
            return Response(WorkspaceMemberSerializer(qs, many=True).data)

        require_role(workspace.pk, get_actor(request), (Role.ADMIN,))
        serializer = WorkspaceMemberSerializer(data=request.data, context={"workspace": workspace})
        serializer.is_valid(raise_exception=True)  # custom validation: role, inactive workspace
        member = services.add_workspace_member(    # IntegrityError on duplicate -> 409
            workspace=workspace,
            user=serializer.validated_data["user"],
            role=serializer.validated_data["role"],
        )
        member = WorkspaceMember.objects.select_related("user").get(pk=member.pk)
        return Response(WorkspaceMemberSerializer(member).data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=["get"])
    def summary(self, request, pk=None):
        """GET /api/workspaces/{id}/summary/ - doc count, member count, total comments (+ breakdowns)."""
        workspace = self.get_object()  # already annotated with member_count / document_count
        docs = Document.objects.filter(workspace=workspace)

        # aggregate(): one row of totals across every document in the workspace
        totals = docs.aggregate(
            total_versions=Count("versions", distinct=True),
            total_comments=Count("comments", distinct=True),
        )

        # annotate() on values(): GROUP BY breakdowns
        by_status = {s: 0 for s in Document.Status.values}
        for row in docs.values("status").annotate(total=Count("id")):
            by_status[row["status"]] = row["total"]

        by_role = {r: 0 for r in Role.values}
        for row in workspace.members.values("role").annotate(total=Count("id")):
            by_role[row["role"]] = row["total"]

        top_contributors = (
            User.objects.filter(created_documents__workspace=workspace)
            .annotate(documents=Count("created_documents", filter=Q(created_documents__workspace=workspace)))
            .order_by("-documents")
            .values("id", "first_name", "last_name", "documents")[:5]
        )

        return Response(
            {
                "workspace": {"id": workspace.id, "name": workspace.name, "is_active": workspace.is_active},
                "document_count": workspace.document_count,
                "member_count": workspace.member_count,
                "total_comments": totals["total_comments"],
                "total_versions": totals["total_versions"],
                "documents_by_status": by_status,
                "members_by_role": by_role,
                "top_contributors": list(top_contributors),
            }
        )


# ---------------------------------------------------------------------------
# Documents
# ---------------------------------------------------------------------------
class DocumentViewSet(viewsets.ModelViewSet):
    """
    /api/documents/                     GET list (filters), POST create (+ v1, + AuditLog, atomic)
    /api/documents/{id}/                GET, PUT, PATCH (+ new version, + AuditLog, atomic), DELETE
    /api/documents/{id}/versions/       GET version history (oldest first)
    /api/documents/{id}/stats/          GET version, comment and contributor counts
    /api/documents/{id}/tags/           POST add one or more tags

    Filters: ?search= (title OR content, Q objects), ?status=draft,published (in),
             ?workspace=, ?created_by=, ?tag=python (tag name, icontains), ?tags=python,django (in),
             ?updated_after= (gte), ?updated_before= (lte)
    Writes to an existing document need the X-User-Id header (admin or editor).
    """
    serializer_class = DocumentSerializer

    def base_queryset(self):
        return (
            Document.objects.select_related("workspace", "created_by")
            .prefetch_related("tags")
            .annotate(
                comment_count=Count("comments", distinct=True),
                latest_version=Max("versions__version_number"),
            )
        )

    def get_queryset(self):
        qs = self.base_queryset()
        p = self.request.query_params
        if search := p.get("search"):
            qs = qs.filter(Q(title__icontains=search) | Q(content__icontains=search))
        if statuses := parse_csv(p, "status", allowed=Document.Status.values):
            qs = qs.filter(status__in=statuses)
        if workspace := parse_uuid(p, "workspace"):
            qs = qs.filter(workspace_id=workspace)
        if creator := parse_uuid(p, "created_by"):
            qs = qs.filter(created_by_id=creator)
        if tag := p.get("tag"):
            qs = qs.filter(tags__name__icontains=tag.strip()).distinct()
        if tags := parse_csv(p, "tags"):
            qs = qs.filter(tags__name__in=[t.lower() for t in tags]).distinct()
        if after := parse_dt(p, "updated_after"):
            qs = qs.filter(updated_at__gte=after)
        if before := parse_dt(p, "updated_before", end_of_day=True):
            qs = qs.filter(updated_at__lte=before)
        return qs

    def _respond(self, document, code=status.HTTP_200_OK):
        fresh = self.base_queryset().get(pk=document.pk)
        return Response(self.get_serializer(fresh).data, status=code)

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = dict(serializer.validated_data)
        tag_ids = data.pop("tag_ids", None)
        document = Document(**data)
        services.save_document_with_version(document=document, saved_by=data["created_by"], tag_ids=tag_ids)
        return self._respond(document, status.HTTP_201_CREATED)

    def update(self, request, *args, **kwargs):
        partial = kwargs.pop("partial", False)
        document = self.get_object()
        actor = get_actor(request)
        require_role(document.workspace_id, actor, EDIT_ROLES)

        serializer = self.get_serializer(document, data=request.data, partial=partial)
        serializer.is_valid(raise_exception=True)
        data = dict(serializer.validated_data)
        tag_ids = data.pop("tag_ids", None)
        for field, value in data.items():
            setattr(document, field, value)
        services.save_document_with_version(document=document, saved_by=actor, tag_ids=tag_ids)
        return self._respond(document)

    def destroy(self, request, *args, **kwargs):
        document = self.get_object()
        actor = get_actor(request)
        role = require_role(document.workspace_id, actor, ALL_ROLES)
        if role != Role.ADMIN and document.created_by_id != actor.pk:
            raise PermissionDenied("Only a workspace admin or the document's creator can delete it.")
        with transaction.atomic():
            doc_id = str(document.pk)
            document.delete()
            AuditLog.objects.create(
                actor=actor, action=AuditLog.Action.DELETED, model_name="Document", object_id=doc_id
            )
        return Response(status=status.HTTP_204_NO_CONTENT)

    @action(detail=True, methods=["get"])
    def versions(self, request, pk=None):
        """GET /api/documents/{id}/versions/ - full history, oldest first (v1, v2, ...).
        Optional filters: ?from_version= (gte), ?to_version= (lte), ?saved_by=<user id>."""
        document = self.get_object()
        # FK reverse lookup: document.versions is the related_name of DocumentVersion.document
        qs = document.versions.select_related("saved_by")
        p = request.query_params
        # Optional range: ?from_version=2&to_version=5
        for param, lookup in (("from_version", "version_number__gte"), ("to_version", "version_number__lte")):
            raw = p.get(param)
            if raw is not None:
                if not raw.isdigit():
                    raise ValidationError({param: ["Must be a positive integer."]})
                qs = qs.filter(**{lookup: int(raw)})
        if saved_by := parse_uuid(p, "saved_by"):
            qs = qs.filter(saved_by_id=saved_by)
        qs = qs.order_by("version_number")  # v1, v2, v3 ...
        return Response(DocumentVersionSerializer(qs, many=True).data)

    @action(detail=True, methods=["post"])
    def tags(self, request, pk=None):
        """POST /api/documents/{id}/tags/ - add one or more tags (by name and/or id) with M2M .add()."""
        document = self.get_object()
        require_role(document.workspace_id, get_actor(request), EDIT_ROLES)
        body = DocumentTagsSerializer(data=request.data)
        body.is_valid(raise_exception=True)

        with transaction.atomic():
            tags = list(body.validated_data.get("tag_objects", []))
            for name in body.validated_data.get("tags", []):
                tags.append(Tag.objects.get_or_create(name=name)[0])
            document.tags.add(*tags)  # ManyToManyField.add() - existing links are ignored

        qs = document.tags.annotate(document_count=Count("documents", distinct=True))
        return Response({"document": document.id, "tags": TagSerializer(qs, many=True).data})

    @action(detail=True, methods=["get"])
    def stats(self, request, pk=None):
        """GET /api/documents/{id}/stats/ - version count, comment count, contributor count."""
        document = self.get_object()

        version_stats = document.versions.aggregate(
            version_count=Count("id"),
            latest_version=Max("version_number"),
            editors=Count("saved_by", distinct=True),
            last_saved_at=Max("saved_at"),
        )
        comment_stats = document.comments.aggregate(
            comment_count=Count("id"),
            top_level=Count("id", filter=Q(parent__isnull=True)),
            replies=Count("id", filter=Q(parent__isnull=False)),
            commenters=Count("author", distinct=True),
        )
        # annotate(): how many versions each user saved (GROUP BY saved_by)
        versions_by_user = list(
            document.versions.exclude(saved_by=None)
            .values("saved_by", "saved_by__first_name", "saved_by__last_name")
            .annotate(versions=Count("id"))
            .order_by("-versions")
        )
        # Contributors = anyone who saved a version OR commented. values_list() pulls only the ids.
        editor_ids = set(document.versions.exclude(saved_by=None).values_list("saved_by_id", flat=True))
        commenter_ids = set(document.comments.exclude(author=None).values_list("author_id", flat=True))

        return Response(
            {
                "id": document.id,
                "title": document.title,
                "status": document.status,
                "version_count": version_stats["version_count"],
                "comment_count": comment_stats["comment_count"],
                "contributor_count": len(editor_ids | commenter_ids),
                "latest_version": version_stats["latest_version"],
                "last_saved_at": version_stats["last_saved_at"],
                "comments": {k: comment_stats[k] for k in ("top_level", "replies", "commenters")},
                "editors": version_stats["editors"],
                "versions_by_user": [
                    {
                        "user": row["saved_by"],
                        "name": f"{row['saved_by__first_name']} {row['saved_by__last_name']}".strip(),
                        "versions": row["versions"],
                    }
                    for row in versions_by_user
                ],
                "tags": list(document.tags.values_list("name", flat=True)),
                "word_count": len(document.content.split()),
            }
        )


# ---------------------------------------------------------------------------
# Comments
# ---------------------------------------------------------------------------
class CommentViewSet(viewsets.ModelViewSet):
    """
    /api/comments/                  POST create (set "parent" to reply)
    /api/comments/?document={id}    GET threaded: top-level comments with nested "replies"
    /api/comments/{id}/             GET, PUT, PATCH, DELETE (author only, X-User-Id)

    Filters: ?document=, ?author=, ?search= (content icontains), ?flat=true (no threading),
             ?created_after= (gte), ?created_before= (lte)
    """
    serializer_class = CommentSerializer

    def get_queryset(self):
        replies_qs = Comment.objects.select_related("author").annotate(reply_count=Count("replies"))
        qs = (
            Comment.objects.select_related("author", "document", "parent")
            .prefetch_related(
                Prefetch("replies", queryset=replies_qs),
                Prefetch("replies__replies", queryset=replies_qs),
            )
            .annotate(reply_count=Count("replies"))
        )
        p = self.request.query_params
        if document := parse_uuid(p, "document"):
            qs = qs.filter(document_id=document)
            if self.action == "list" and not parse_bool(p, "flat"):
                # Threaded view: only roots; replies are nested by CommentSerializer.get_replies
                qs = qs.filter(parent__isnull=True)
        if author := parse_uuid(p, "author"):
            qs = qs.filter(author_id=author)
        if search := p.get("search"):
            qs = qs.filter(content__icontains=search)
        if after := parse_dt(p, "created_after"):
            qs = qs.filter(created_at__gte=after)
        if before := parse_dt(p, "created_before", end_of_day=True):
            qs = qs.filter(created_at__lte=before)
        return qs

    def _require_author(self, comment):
        actor = get_actor(self.request)
        if comment.author_id != actor.pk:
            raise PermissionDenied("Only the comment's author can change or delete it.")

    def perform_update(self, serializer):
        self._require_author(serializer.instance)
        serializer.save()

    def perform_destroy(self, instance):
        self._require_author(instance)
        instance.delete()


# ---------------------------------------------------------------------------
# Tags & Audit logs
# ---------------------------------------------------------------------------
class TagViewSet(viewsets.ModelViewSet):
    """
    /api/tags/              GET list (with document_count), POST create (409 on duplicate)
    /api/tags/{id}/         GET, PUT, PATCH, DELETE

    Filters: ?name= (icontains), ?min_documents= (gte)
    """
    serializer_class = TagSerializer

    def get_queryset(self):
        qs = Tag.objects.annotate(document_count=Count("documents", distinct=True))
        p = self.request.query_params
        if name := p.get("name"):
            qs = qs.filter(name__icontains=name)
        if (min_docs := p.get("min_documents")) is not None:
            if not min_docs.isdigit():
                raise ValidationError({"min_documents": ["Must be a non-negative integer."]})
            qs = qs.filter(document_count__gte=int(min_docs))
        return qs

    def perform_create(self, serializer):
        save_or_conflict(serializer, f"Tag '{serializer.validated_data['name']}' already exists.")

    def perform_update(self, serializer):
        save_or_conflict(serializer, f"Tag '{serializer.validated_data.get('name')}' already exists.")


class AuditLogViewSet(viewsets.ReadOnlyModelViewSet):
    """
    /api/audit-logs/        GET list
    /api/audit-logs/{id}/   GET

    Filters: ?actor=, ?start_date= (gte), ?end_date= (lte), ?action=created,updated (in),
             ?model_name=, ?object_id=   (?from= / ?to= also accepted for the date range)
    """
    serializer_class = AuditLogSerializer

    def get_queryset(self):
        qs = AuditLog.objects.select_related("actor")
        p = self.request.query_params
        if actor := parse_uuid(p, "actor"):
            qs = qs.filter(actor_id=actor)
        if actions := parse_csv(p, "action", allowed=AuditLog.Action.values):
            qs = qs.filter(action__in=actions)
        if model_name := p.get("model_name"):
            qs = qs.filter(model_name__iexact=model_name)
        if object_id := p.get("object_id"):
            qs = qs.filter(object_id=object_id)
        start = parse_dt(p, "start_date") or parse_dt(p, "from")
        end = parse_dt(p, "end_date", end_of_day=True) or parse_dt(p, "to", end_of_day=True)
        if start and end and start > end:
            raise ValidationError({"start_date": ["start_date must be on or before end_date."]})
        if start:
            qs = qs.filter(timestamp__gte=start)
        if end:
            qs = qs.filter(timestamp__lte=end)
        return qs
