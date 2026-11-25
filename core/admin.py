from django.contrib import admin

from .models import AuditLog, Comment, Document, DocumentVersion, Tag, User, Workspace, WorkspaceMember


@admin.register(User)
class UserAdmin(admin.ModelAdmin):
    list_display = ("email", "first_name", "last_name", "phone", "created_at")
    search_fields = ("email", "first_name", "last_name")


class MemberInline(admin.TabularInline):
    model = WorkspaceMember
    extra = 0


@admin.register(Workspace)
class WorkspaceAdmin(admin.ModelAdmin):
    list_display = ("name", "owner", "is_active", "created_at")
    list_select_related = ("owner",)
    inlines = [MemberInline]


@admin.register(Document)
class DocumentAdmin(admin.ModelAdmin):
    list_display = ("title", "workspace", "status", "created_by", "updated_at")
    list_filter = ("status",)
    list_select_related = ("workspace", "created_by")


admin.site.register(DocumentVersion)
admin.site.register(Comment)
admin.site.register(Tag)


@admin.register(AuditLog)
class AuditLogAdmin(admin.ModelAdmin):
    list_display = ("timestamp", "action", "model_name", "object_id", "actor")
    list_filter = ("action", "model_name")
