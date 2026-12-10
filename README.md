# CollabDocs API

Backend API for CollabDocs, a simplified Notion/Google Docs. Users create workspaces, invite collaborators with roles, write versioned documents, leave threaded comments and tag documents. Every document change is recorded in an audit log. Built with Django, Django REST Framework and PostgreSQL. Postman is the client.

**Demo video:** https://drive.google.com/file/d/1ZzbTGgESxqS2QEjvkTopPPrD6W0aUDWV/view?usp=drive_link

---

## 1. Setup

Requirements: Python 3.10+ (Django 5.2 minimum; 3.12/3.13 recommended), PostgreSQL 14+.
Pinned stack: Django 5.2.19, Django REST Framework 3.18.3, psycopg2-binary 2.9.13 (see `requirements.txt`).

```bash
git clone <your-repo-url> collabdocs
cd collabdocs

python -m venv .venv
source .venv/bin/activate            # Windows: .venv\Scripts\activate
pip install -r requirements.txt

cp .env.example .env                 # Windows: copy .env.example .env
# edit .env: set DJANGO_SECRET_KEY and your PostgreSQL credentials
```

Create the database (once):

```bash
psql -U postgres -c "CREATE DATABASE collabdocs;"
```

## 2. Apply migrations

```bash
python manage.py migrate
```

All migrations are committed in `core/migrations/` and apply cleanly on an empty database.

## 3. Run the server

```bash
python manage.py runserver
```

The API is served at `http://127.0.0.1:8000/api/`. The custom middleware prints one line per request in the terminal (method, path, status code, time in ms):

```
[REQUEST] POST /api/workspaces/ -> 201 (14.27 ms)
[REQUEST] POST /api/workspaces/<id>/members/ -> 409 (6.03 ms)
```

The same lines are also written to `logs/collabdocs.log`.

## 4. Run the tests

```bash
python manage.py test core -v 2
```

Django creates and drops a temporary PostgreSQL test database, so the DB user in `.env` needs the `CREATEDB` privilege (`ALTER USER postgres CREATEDB;`).

## 5. Postman

Import `CollabDocs.postman_collection.json` from the repo root. The folders are Users, Workspaces, Documents, Comments, Tags and Audit Logs.

Run the whole collection in order with the **Collection Runner**. Each request saves the ids it creates (`owner_id`, `workspace_id`, `document_id`, …) into collection variables for the requests after it. Every request has `pm.test` assertions for status code, response shape and response time. Emails and phones get a unique suffix on each run, so you can re-run the collection without resetting the database.

### Identifying the acting user

There is no login. Requests that change an existing resource send the acting user's id in a header:

```
X-User-Id: <user uuid>
```

Workspace roles decide what that user may do:

| Role   | Read | Comment | Create/edit documents | Manage members / workspace |
|--------|------|---------|-----------------------|----------------------------|
| admin  | ✓    | ✓       | ✓                     | ✓                          |
| editor | ✓    | ✓       | ✓                     |                            |
| viewer | ✓    | ✓       |                       |                            |

## 6. Endpoints (the 17 required)

Base URL: `http://127.0.0.1:8000/api`. Numbers match the Postman request names.

| # | Method | Endpoint | What it does | How it's implemented |
|---|---|---|---|---|
| 1 | POST | `/users/` | Create a user | `UserViewSet` (ModelViewSet) + `UserSerializer` validation; duplicate email/phone → 409 |
| 2 | GET | `/users/{id}/` | Get user by ID | UUID PK lookup; unknown id → 404 |
| 3 | POST | `/workspaces/` | Create workspace + owner as admin | Overridden `create()` → `services.create_workspace` in one `transaction.atomic()` |
| 4 | GET | `/workspaces/{id}/` | Workspace with member count | `annotate(member_count=Count("members"))` |
| 5 | POST | `/workspaces/{id}/members/` | Add a member with a role | `@action`; admin only (`X-User-Id`); custom validation in `WorkspaceMemberSerializer` (role, inactive workspace → 400); `IntegrityError` on the UniqueConstraint → 409 |
| 6 | GET | `/workspaces/{id}/members/` | List members with roles | `@action`; `select_related("user")` + nested `user_detail` |
| 7 | GET | `/workspaces/{id}/summary/` | Doc count, member count, total comments | `@action`; `aggregate()` + `annotate()` with `Count` |
| 8 | POST | `/documents/` | Create document + first version | Overridden `create()`; Document + version 1 + AuditLog in one atomic block |
| 9 | PUT | `/documents/{id}/` | Update content, save new version | Overridden `update()`; `version_number = versions.count() + 1` in the atomic block |
| 10 | GET | `/documents/` | Filter by workspace, status, tag; search title | `?workspace=`, `?status=draft,published` (`__in`), `?tag=` (`tags__name__icontains`), `?search=` (`Q(title__icontains) \| Q(content__icontains)`), `?updated_after=`/`?updated_before=` (`gte`/`lte`) |
| 11 | GET | `/documents/{id}/versions/` | All versions in order | `@action`; reverse FK `document.versions` + `filter()` (`?from_version=` `__gte`, `?to_version=` `__lte`, `?saved_by=`) + `order_by("version_number")` |
| 12 | GET | `/documents/{id}/stats/` | Version, comment, contributor counts | `@action`; `aggregate()` with `Count`; `values().annotate(Count)` for `versions_by_user`; contributors from `values_list()` |
| 13 | POST | `/documents/{id}/tags/` | Add one or more tags | `@action`; `document.tags.add(...)`; body `{"tags": [names]}` and/or `{"tag_ids": [ids]}` |
| 14 | POST | `/comments/` | Top-level comment or reply | Set `parent` for a reply (self-referential FK); `replies` SerializerMethodField |
| 15 | GET | `/comments/?document={id}` | Threaded comments for a document | Roots only, replies nested; `select_related("author", "document", "parent")` |
| 16 | POST | `/tags/` | Create a tag | Name trimmed + lower-cased; duplicate → 409 |
| 17 | GET | `/audit-logs/` | Filter by actor and date range | `?actor=`, `?start_date=` (`timestamp__gte`), `?end_date=` (`timestamp__lte`); also `?action=`, `?model_name=`, `?object_id=` |

**Filtering approach.** Each list endpoint filters in its own `get_queryset()` with explicit `filter()` calls (`__icontains`, `__in`, `__gte`, `__lte`) and `Q` objects, so every lookup the rubric asks for is visible in the code. Bad values (an unknown status, a malformed UUID or date, `start_date` after `end_date`) return 400 with a message. `django-filter` is in `requirements.txt` to match the course stack but is not needed for these endpoints.

| List endpoint | Query params → lookup |
|---|---|
| `GET /documents/` | `search` → `Q(title__icontains) \| Q(content__icontains)`; `status` → `status__in`; `tag` → `tags__name__icontains`; `workspace`, `created_by` → exact; `updated_after` → `updated_at__gte`; `updated_before` → `updated_at__lte` |
| `GET /comments/` | `document` (threaded roots), `author`; `search` → `content__icontains`; `created_after`/`created_before` → `gte`/`lte` |
| `GET /audit-logs/` | `actor`; `start_date` → `timestamp__gte`; `end_date` → `timestamp__lte`; `action` → `action__in`; `model_name`, `object_id` |
| `GET /workspaces/{id}/members/` | `role` → `role__in` |

Because these are ModelViewSets, the standard routes (list, retrieve, PATCH, DELETE) also exist for each resource, but the 17 above are the graded ones.

### Error format

Every error has the same shape and the correct HTTP status:

```json
{
  "error": "Validation failed.",
  "status_code": 400,
  "details": { "email": ["Enter a valid email address, e.g. name@example.com."] }
}
```

| Code | When |
|---|---|
| 400 | Validation errors, bad query parameters, missing `X-User-Id` |
| 403 | The acting user's role does not allow the action |
| 404 | Unknown id (`DoesNotExist` / `Http404`) |
| 409 | Unique constraint violated (`IntegrityError`): duplicate member, email, phone or tag |

## 7. Marking rubric → code

| Rubric area | Where it is |
|---|---|
| **Models & migrations (20)**: field types, UUID PKs, TextChoices, UniqueConstraint, M2M, self FK, clean migrations | `core/models.py`: every PK `UUIDField(default=uuid.uuid4, editable=False)`; `WorkspaceMember.Role`, `Document.Status`, `AuditLog.Action` are TextChoices; `unique_workspace_member` in `Meta.constraints`; `Tag.documents` M2M (`related_name="tags"`); `Comment.parent = ForeignKey("self", related_name="replies")`. `core/migrations/0001_initial.py` |
| **Serializers & validation (15)**: ModelSerializer, ≥2 SerializerMethodField, custom validators, messages, codes | `core/serializers.py`: SerializerMethodFields `workspace_count`, `member_count`, `document_count`, `comment_count`, `latest_version`, `replies`, `reply_count`. Custom `validate_*` / `validate()` in User, Workspace, Document, Comment, Tag and DocumentTags serializers. Uniform errors in `core/exceptions.py` (400/403/404/409) |
| **ViewSets & routing (15)**: ModelViewSet, @action, overridden create()/update(), DefaultRouter | `core/views.py`: `WorkspaceViewSet.create`, `DocumentViewSet.create` / `update` overridden; `@action` for members, summary, versions, stats, tags. `core/urls.py` uses `DefaultRouter` |
| **QuerySets & filtering (15)**: select_related, `__` lookups incl. `__icontains`, Q, values_list, query params | `get_queryset()` of each viewset; Q search on documents; `values_list` in `permissions.get_role`, `services.set_document_tags`, `DocumentTagsSerializer`, document stats, workspace `?member=` filter |
| **Aggregations (10)**: aggregate/annotate with Count in ≥3 endpoints | Workspace detail (#4), workspace summary (#7), document stats (#12); also user, workspace, document and tag lists |
| **Transactions & integrity (10)**: atomic workspace + document flows, AuditLog in same block, DoesNotExist/IntegrityError | `core/services.py`; signal fires inside the block; `IntegrityError` → 409 in `services.add_workspace_member` and `views.save_or_conflict`; `DoesNotExist` → 404 in `permissions.get_actor` and `exceptions.py` |
| **Middleware & signals (10)** | `core/middleware.py` prints method, path, status, ms for every request (first entry in `settings.MIDDLEWARE`); `core/signals.py` connected in `CoreConfig.ready()`, app registered as `core.apps.CoreConfig` in `INSTALLED_APPS` |
| **Code quality & setup (5)** | This README, `.env.example`, pinned `requirements.txt`, tests in `core/tests/` |

**Note on `_state.adding`.** Django sets `instance._state.adding = False` *before* it sends `post_save`, so reading it inside the `post_save` handler would always say "updated". `signals.py` therefore reads `instance._state.adding` in a `pre_save` handler, stores it on the instance, and the `post_save` handler uses that value to choose `created` or `updated`.

## 8. Demo video script (5–10 min)

1. Start `runserver` with the terminal visible; point out the middleware log line for each request.
2. **Users**: create owner, editor and viewer; show the 409 for a duplicate email and the 400 for invalid data.
3. **Workspaces**: create one (#3) and show the owner listed as admin (#6). Add members (#5); show the duplicate-member 409 and the non-admin 403.
4. **Atomic rollback (workspace)**: run *Demo: ROLLBACK on workspace create*. It returns 409, and the test shows the workspace was not saved.
5. **Documents**: create (#8, v1), PUT (#9, v2), add tags (#13), filtered list (#10), `/versions/` (#11).
6. **Atomic rollback (document)**: run *Demo: ROLLBACK on document update*. It returns 400; `/versions/` still shows only 2 versions.
7. **Signal**: run the second #17 request and show the `created` and `updated` rows written by the `post_save` signal. Point at `core/signals.py`.
8. **Aggregation**: `/workspaces/{id}/summary/` (#7) and `/documents/{id}/stats/` (#12), after adding comments (#14, #15).
9. Throughout, keep the `runserver` terminal visible to show the middleware log lines.

## 9. Project layout

```
config/            settings, urls, wsgi/asgi
core/
  models.py        8 models
  serializers.py   validation + SerializerMethodFields
  views.py         ModelViewSets + @action endpoints
  services.py      atomic business operations
  signals.py       pre_save/post_save -> AuditLog
  middleware.py    request logging
  permissions.py   X-User-Id + role checks
  exceptions.py    uniform error responses (400/403/404/409)
  filters.py       query-param parsing helpers
  migrations/
  tests/           API and model tests
CollabDocs.postman_collection.json
```
