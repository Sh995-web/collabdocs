import re

from django.core.exceptions import ValidationError as DjangoValidationError
from django.core.validators import validate_email
from rest_framework import serializers

from .models import (
    AuditLog,
    Comment,
    Document,
    DocumentVersion,
    Tag,
    User,
    Workspace,
    WorkspaceMember,
)
from .permissions import EDIT_ROLES, get_role

PHONE_RE = re.compile(r"^\+?\d{10,14}$")


# ---------------------------------------------------------------------------
# Users
# ---------------------------------------------------------------------------
class UserMiniSerializer(serializers.ModelSerializer):
    full_name = serializers.CharField(read_only=True)

    class Meta:
        model = User
        fields = ["id", "full_name", "email"]


class UserSerializer(serializers.ModelSerializer):
    workspace_count = serializers.SerializerMethodField()

    class Meta:
        model = User
        fields = ["id", "first_name", "last_name", "email", "phone", "created_at", "workspace_count"]
        read_only_fields = ["id", "created_at"]
        # Duplicates are caught as IntegrityError and returned as 409 (see exceptions.py)
        # rather than DRF's default 400 from UniqueValidator.
        extra_kwargs = {"email": {"validators": []}, "phone": {"validators": []}}

    def get_workspace_count(self, obj):
        annotated = getattr(obj, "workspace_count", None)
        return annotated if annotated is not None else obj.memberships.count()

    def validate_first_name(self, value):
        value = value.strip()
        if not value:
            raise serializers.ValidationError("First name cannot be blank.")
        return value

    def validate_last_name(self, value):
        value = value.strip()
        if not value:
            raise serializers.ValidationError("Last name cannot be blank.")
        return value

    def validate_email(self, value):
        value = value.strip().lower()
        try:
            validate_email(value)
        except DjangoValidationError:
            raise serializers.ValidationError("Enter a valid email address, e.g. name@example.com.")
        return value

    def validate_phone(self, value):
        value = re.sub(r"[\s\-()]", "", value)
        if not PHONE_RE.match(value):
            raise serializers.ValidationError("Phone must be 10-14 digits, optionally starting with '+'.")
        return value


# ---------------------------------------------------------------------------
# Workspaces
# ---------------------------------------------------------------------------
class WorkspaceMiniSerializer(serializers.ModelSerializer):
    class Meta:
        model = Workspace
        fields = ["id", "name", "is_active"]


class InitialMemberSerializer(serializers.Serializer):
    user = serializers.PrimaryKeyRelatedField(queryset=User.objects.all())
    role = serializers.ChoiceField(choices=WorkspaceMember.Role.choices, default=WorkspaceMember.Role.VIEWER)


class WorkspaceSerializer(serializers.ModelSerializer):
    owner = serializers.PrimaryKeyRelatedField(queryset=User.objects.all())
    owner_detail = UserMiniSerializer(source="owner", read_only=True)
    member_count = serializers.SerializerMethodField()
    document_count = serializers.SerializerMethodField()
    # Optional extra members added in the same atomic block as the workspace.
    members = InitialMemberSerializer(many=True, write_only=True, required=False)

    class Meta:
        model = Workspace
        fields = [
            "id", "name", "owner", "owner_detail", "is_active", "created_at",
            "member_count", "document_count", "members",
        ]
        read_only_fields = ["id", "created_at"]

    def get_member_count(self, obj):
        annotated = getattr(obj, "member_count", None)
        return annotated if annotated is not None else obj.members.count()

    def get_document_count(self, obj):
        annotated = getattr(obj, "document_count", None)
        return annotated if annotated is not None else obj.documents.count()

    def validate_name(self, value):
        value = value.strip()
        if len(value) < 3:
            raise serializers.ValidationError("Workspace name must be at least 3 characters.")
        return value

    def validate(self, attrs):
        if self.instance is not None and "owner" in attrs and attrs["owner"] != self.instance.owner:
            raise serializers.ValidationError({"owner": ["Workspace owner cannot be changed."]})
        if self.instance is not None and "members" in attrs:
            raise serializers.ValidationError(
                {"members": ["Use POST /workspaces/{id}/members/ to add members to an existing workspace."]}
            )

        owner = attrs.get("owner") or getattr(self.instance, "owner", None)
        name = attrs.get("name")
        if owner and name:
            clash = Workspace.objects.filter(owner=owner, name__iexact=name, is_active=True)
            if self.instance is not None:
                clash = clash.exclude(pk=self.instance.pk)
            if clash.exists():
                raise serializers.ValidationError({"name": ["You already own an active workspace with this name."]})
        return attrs


class WorkspaceMemberSerializer(serializers.ModelSerializer):
    user = serializers.PrimaryKeyRelatedField(queryset=User.objects.all())
    user_detail = UserMiniSerializer(source="user", read_only=True)
    # Plain CharField so we can normalise case and give a clear message in validate_role().
    role = serializers.CharField(required=False, default=WorkspaceMember.Role.VIEWER)

    def validate_role(self, value):
        value = value.strip().lower()
        if value not in WorkspaceMember.Role.values:
            raise serializers.ValidationError(
                f"'{value}' is not a valid role. Choose one of: {', '.join(WorkspaceMember.Role.values)}."
            )
        return value

    def validate(self, attrs):
        # The view passes the target workspace in the serializer context.
        workspace = self.context.get("workspace")
        if workspace is not None and not workspace.is_active:
            raise serializers.ValidationError("Cannot add members to an inactive workspace.")
        # Duplicate members are NOT checked here on purpose: the UniqueConstraint
        # raises IntegrityError, which services.add_workspace_member() turns into 409.
        return attrs

    class Meta:
        model = WorkspaceMember
        fields = ["id", "workspace", "user", "user_detail", "role", "joined_at"]
        read_only_fields = ["id", "workspace", "joined_at"]
        # DRF 3.16+ can auto-generate a validator from the model's UniqueConstraint.
        # Disable it so a duplicate member reaches the database, raises IntegrityError,
        # and is returned as 409 Conflict by services.add_workspace_member().
        validators = []


# ---------------------------------------------------------------------------
# Documents
# ---------------------------------------------------------------------------
class DocumentSerializer(serializers.ModelSerializer):
    workspace = serializers.PrimaryKeyRelatedField(queryset=Workspace.objects.all())
    created_by = serializers.PrimaryKeyRelatedField(queryset=User.objects.all())
    workspace_detail = WorkspaceMiniSerializer(source="workspace", read_only=True)
    created_by_detail = UserMiniSerializer(source="created_by", read_only=True)
    tags = serializers.SlugRelatedField(many=True, read_only=True, slug_field="name")
    tag_ids = serializers.ListField(child=serializers.UUIDField(), write_only=True, required=False)
    comment_count = serializers.SerializerMethodField()
    latest_version = serializers.SerializerMethodField()

    class Meta:
        model = Document
        fields = [
            "id", "title", "content", "status",
            "workspace", "workspace_detail", "created_by", "created_by_detail",
            "tags", "tag_ids", "comment_count", "latest_version", "created_at", "updated_at",
        ]
        read_only_fields = ["id", "created_at", "updated_at"]

    def get_comment_count(self, obj):
        annotated = getattr(obj, "comment_count", None)
        return annotated if annotated is not None else obj.comments.count()

    def get_latest_version(self, obj):
        annotated = getattr(obj, "latest_version", None)
        if annotated is not None:
            return annotated
        return obj.versions.values_list("version_number", flat=True).first() or 0

    def validate_title(self, value):
        value = value.strip()
        if not value:
            raise serializers.ValidationError("Title cannot be blank.")
        return value

    def validate(self, attrs):
        if self.instance is None:
            workspace = attrs["workspace"]
            creator = attrs["created_by"]
            if not workspace.is_active:
                raise serializers.ValidationError({"workspace": ["Cannot add documents to an inactive workspace."]})
            role = get_role(workspace.pk, creator)
            if role is None:
                raise serializers.ValidationError({"created_by": ["User is not a member of this workspace."]})
            if role not in EDIT_ROLES:
                raise serializers.ValidationError(
                    {"created_by": [f"Role '{role}' cannot create documents. Must be admin or editor."]}
                )
        else:
            if "workspace" in attrs and attrs["workspace"] != self.instance.workspace:
                raise serializers.ValidationError({"workspace": ["A document cannot be moved to another workspace."]})
            if "created_by" in attrs and attrs["created_by"] != self.instance.created_by:
                raise serializers.ValidationError({"created_by": ["created_by cannot be changed."]})
            if self.instance.status == Document.Status.ARCHIVED and attrs.get("status", "archived") == "archived":
                raise serializers.ValidationError(
                    {"status": ["Archived documents are read-only. Set status to draft or published to edit."]}
                )
        return attrs


class DocumentVersionSerializer(serializers.ModelSerializer):
    saved_by_detail = UserMiniSerializer(source="saved_by", read_only=True)

    class Meta:
        model = DocumentVersion
        fields = ["id", "document", "version_number", "content", "saved_by", "saved_by_detail", "saved_at"]
        read_only_fields = fields


class DocumentTagsSerializer(serializers.Serializer):
    """
    Body for POST /documents/{id}/tags/. Send either or both:
        {"tags": ["python", "api"]}          names - created if they don't exist yet
        {"tag_ids": ["<uuid>", "<uuid>"]}    existing tags - 400 if any id is unknown
    """
    tags = serializers.ListField(child=serializers.CharField(max_length=100), required=False)
    tag_ids = serializers.ListField(child=serializers.UUIDField(), required=False)

    def validate_tag_ids(self, value):
        wanted = set(value)
        found = set(Tag.objects.filter(id__in=wanted).values_list("id", flat=True))
        missing = wanted - found
        if missing:
            raise serializers.ValidationError(f"Unknown tag id(s): {', '.join(sorted(map(str, missing)))}.")
        return list(wanted)

    def validate(self, attrs):
        if not attrs.get("tags") and not attrs.get("tag_ids"):
            raise serializers.ValidationError("Provide at least one tag in 'tags' (names) or 'tag_ids'.")
        if attrs.get("tag_ids"):
            attrs["tag_objects"] = list(Tag.objects.filter(id__in=attrs["tag_ids"]))
        return attrs

    def validate_tags(self, value):
        cleaned = []
        for name in value:
            name = name.strip().lower()
            if not name:
                raise serializers.ValidationError("Tag names cannot be blank.")
            if name not in cleaned:
                cleaned.append(name)
        return cleaned


# ---------------------------------------------------------------------------
# Comments
# ---------------------------------------------------------------------------
class CommentSerializer(serializers.ModelSerializer):
    document = serializers.PrimaryKeyRelatedField(queryset=Document.objects.all())
    author = serializers.PrimaryKeyRelatedField(queryset=User.objects.all())
    parent = serializers.PrimaryKeyRelatedField(queryset=Comment.objects.all(), required=False, allow_null=True)
    author_detail = UserMiniSerializer(source="author", read_only=True)
    replies = serializers.SerializerMethodField()
    reply_count = serializers.SerializerMethodField()

    class Meta:
        model = Comment
        fields = [
            "id", "document", "author", "author_detail", "content", "parent",
            "reply_count", "replies", "created_at",
        ]
        read_only_fields = ["id", "created_at"]

    def get_replies(self, obj):
        # Threaded replies, recursively. Prefetched in the view to avoid N+1 on the first level.
        return CommentSerializer(obj.replies.all(), many=True, context=self.context).data

    def get_reply_count(self, obj):
        annotated = getattr(obj, "reply_count", None)
        return annotated if annotated is not None else obj.replies.count()

    def validate_content(self, value):
        value = value.strip()
        if not value:
            raise serializers.ValidationError("Comment cannot be empty.")
        if len(value) > 5000:
            raise serializers.ValidationError("Comment cannot exceed 5000 characters.")
        return value

    def validate(self, attrs):
        document = attrs.get("document") or getattr(self.instance, "document", None)
        author = attrs.get("author") or getattr(self.instance, "author", None)
        parent = attrs.get("parent")

        if self.instance is not None:
            if "document" in attrs and attrs["document"] != self.instance.document:
                raise serializers.ValidationError({"document": ["A comment cannot be moved to another document."]})
            if "author" in attrs and attrs["author"] != self.instance.author:
                raise serializers.ValidationError({"author": ["Comment author cannot be changed."]})

        if parent is not None:
            if parent.document_id != document.pk:
                raise serializers.ValidationError({"parent": ["Parent comment belongs to a different document."]})
            if self.instance is not None and parent.pk == self.instance.pk:
                raise serializers.ValidationError({"parent": ["A comment cannot reply to itself."]})

        if self.instance is None and get_role(document.workspace_id, author) is None:
            raise serializers.ValidationError({"author": ["Only workspace members can comment on this document."]})
        return attrs


# ---------------------------------------------------------------------------
# Tags & Audit logs
# ---------------------------------------------------------------------------
class TagSerializer(serializers.ModelSerializer):
    document_count = serializers.SerializerMethodField()

    class Meta:
        model = Tag
        fields = ["id", "name", "document_count"]
        read_only_fields = ["id"]
        extra_kwargs = {"name": {"validators": []}}  # duplicate -> 409 via IntegrityError

    def get_document_count(self, obj):
        annotated = getattr(obj, "document_count", None)
        return annotated if annotated is not None else obj.documents.count()

    def validate_name(self, value):
        value = value.strip().lower()
        if not value:
            raise serializers.ValidationError("Tag name cannot be blank.")
        if not re.match(r"^[a-z0-9][a-z0-9\-_ ]*$", value):
            raise serializers.ValidationError("Tag names may contain letters, digits, spaces, '-' and '_'.")
        return value


class AuditLogSerializer(serializers.ModelSerializer):
    actor_detail = UserMiniSerializer(source="actor", read_only=True)

    class Meta:
        model = AuditLog
        fields = ["id", "actor", "actor_detail", "action", "model_name", "object_id", "timestamp"]
        read_only_fields = fields
