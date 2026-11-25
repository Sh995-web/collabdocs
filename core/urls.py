from rest_framework.routers import DefaultRouter

from .views import AuditLogViewSet, CommentViewSet, DocumentViewSet, TagViewSet, UserViewSet, WorkspaceViewSet

router = DefaultRouter()
# Make the trailing slash optional so /api/users and /api/users/ both work.
# Without this, a POST to /api/users (no slash) makes Django's APPEND_SLASH
# raise a 500 in DEBUG, because it cannot redirect a POST body.
# Note: it must be set as an attribute - DefaultRouter(trailing_slash="/?")
# only checks truthiness and would still require the slash.
router.trailing_slash = "/?"

router.register("users", UserViewSet, basename="user")
router.register("workspaces", WorkspaceViewSet, basename="workspace")
router.register("documents", DocumentViewSet, basename="document")
router.register("comments", CommentViewSet, basename="comment")
router.register("tags", TagViewSet, basename="tag")
router.register("audit-logs", AuditLogViewSet, basename="auditlog")

urlpatterns = router.urls