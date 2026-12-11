from collections.abc import AsyncGenerator, Generator
from dataclasses import dataclass, field
from typing import Annotated, Any

import pytest
from fastapi import (
    APIRouter,
    Depends,
    FastAPI,
    FromRouter,
    Header,
    HTTPException,
    Security,
    WebSocket,
)
from fastapi.exceptions import FastAPIError
from fastapi.security import OAuth2PasswordBearer, SecurityScopes
from fastapi.testclient import TestClient
from inline_snapshot import snapshot


@dataclass(eq=False)
class User:
    name: str
    scopes: list[str] = field(default_factory=list)


class Recorder:
    def __init__(self) -> None:
        self.created: list[Any] = []
        self.received: list[Any] = []
        self.events: list[str] = []


def make_user_dependency(recorder: Recorder):
    async def get_current_user(
        authorization: Annotated[str | None, Header()] = None,
    ) -> User:
        if authorization != "Bearer token":
            raise HTTPException(status_code=401, detail="Not authenticated")
        user = User(name="alice")
        recorder.created.append(user)
        return user

    return get_current_user


def test_endpoint_receives_router_dependency_value():
    recorder = Recorder()
    get_current_user = make_user_dependency(recorder)

    users_router = APIRouter()

    @users_router.get("/me")
    async def me(user: Annotated[User, FromRouter("current_user")]):
        recorder.received.append(user)
        return {"name": user.name}

    protected_router = APIRouter(
        dependencies=[Depends(get_current_user, name="current_user")]
    )
    protected_router.include_router(users_router, prefix="/users", tags=["users"])
    api_router = APIRouter()
    api_router.include_router(protected_router)
    app = FastAPI()
    app.include_router(api_router)

    with TestClient(app) as client:
        response = client.get("/users/me", headers={"Authorization": "Bearer token"})
    assert response.status_code == 200, response.text
    assert response.json() == {"name": "alice"}
    assert len(recorder.created) == 1
    assert recorder.received[0] is recorder.created[0]


def test_unauthorized_does_not_call_endpoint():
    recorder = Recorder()
    get_current_user = make_user_dependency(recorder)
    router = APIRouter(dependencies=[Depends(get_current_user, name="current_user")])

    @router.get("/me")
    async def me(user: Annotated[User, FromRouter("current_user")]):
        recorder.received.append(user)  # pragma: no cover

    app = FastAPI()
    app.include_router(router)
    with TestClient(app) as client:
        response = client.get("/me")
    assert response.status_code == 401, response.text
    assert response.json() == {"detail": "Not authenticated"}
    assert recorder.received == []


def test_three_levels_and_app_dependencies():
    calls: list[str] = []

    def make(label: str):
        def dependency() -> str:
            calls.append(label)
            return f"value-{label}"

        dependency.__name__ = f"dep_{label}"
        return dependency

    app = FastAPI(dependencies=[Depends(make("app"), name="app")])
    level1 = APIRouter(dependencies=[Depends(make("level1"), name="level1")])
    level2 = APIRouter(dependencies=[Depends(make("level2"), name="level2")])
    level3 = APIRouter(dependencies=[Depends(make("level3"), name="level3")])

    @level3.get(
        "/items",
        dependencies=[Depends(make("decorator"), name="decorator")],
    )
    def read_items(
        app_value: Annotated[str, FromRouter("app")],
        level1_value: Annotated[str, FromRouter("level1")],
        level2_value: Annotated[str, FromRouter("level2")],
        include_value: Annotated[str, FromRouter("include")],
        level3_value: Annotated[str, FromRouter("level3")],
        decorator_value: Annotated[str, FromRouter("decorator")],
    ):
        return [
            app_value,
            level1_value,
            level2_value,
            include_value,
            level3_value,
            decorator_value,
        ]

    level2.include_router(
        level3,
        prefix="/l3",
        dependencies=[Depends(make("include"), name="include")],
    )
    level1.include_router(level2, prefix="/l2")
    app.include_router(level1, prefix="/l1")

    with TestClient(app) as client:
        response = client.get("/l1/l2/l3/items")
    assert response.status_code == 200, response.text
    expected = ["app", "level1", "level2", "include", "level3", "decorator"]
    assert response.json() == [f"value-{label}" for label in expected]
    assert calls == ["app", "level1", "level2", "include", "level3", "decorator"]


def test_route_added_after_include_router():
    recorder = Recorder()
    get_current_user = make_user_dependency(recorder)
    users_router = APIRouter()
    protected_router = APIRouter(
        dependencies=[Depends(get_current_user, name="current_user")]
    )
    protected_router.include_router(users_router, prefix="/users")
    app = FastAPI()
    app.include_router(protected_router)

    @users_router.get("/late")
    async def late(user: Annotated[User, FromRouter("current_user")]):
        recorder.received.append(user)
        return {"name": user.name}

    with TestClient(app) as client:
        response = client.get("/users/late", headers={"Authorization": "Bearer token"})
    assert response.status_code == 200, response.text
    assert len(recorder.created) == 1
    assert recorder.received[0] is recorder.created[0]


def test_yield_dependency_value_and_teardown():
    recorder = Recorder()

    async def get_session() -> AsyncGenerator[dict[str, bool]]:
        session = {"open": True}
        recorder.events.append("setup")
        recorder.created.append(session)
        yield session
        session["open"] = False
        recorder.events.append("teardown")

    router = APIRouter(dependencies=[Depends(get_session, name="session")])

    @router.get("/session")
    async def read_session(session: Annotated[dict, FromRouter("session")]):
        recorder.events.append("endpoint")
        recorder.received.append(session)
        return session

    app = FastAPI()
    app.include_router(router)
    with TestClient(app) as client:
        response = client.get("/session")
    assert response.status_code == 200, response.text
    assert response.json() == {"open": True}
    assert recorder.events == ["setup", "endpoint", "teardown"]
    assert recorder.received[0] is recorder.created[0]
    assert recorder.created[0] == {"open": False}


def test_sync_dependency():
    recorder = Recorder()

    def get_settings() -> dict[str, str]:
        settings = {"env": "test"}
        recorder.created.append(settings)
        return settings

    def get_sync_resource() -> Generator[list[str]]:
        resource: list[str] = []
        yield resource
        recorder.events.append("closed")

    router = APIRouter(
        dependencies=[
            Depends(get_settings, name="settings"),
            Depends(get_sync_resource, name="resource"),
        ]
    )

    @router.get("/settings")
    def read_settings(
        settings: Annotated[dict, FromRouter("settings")],
        resource: Annotated[list, FromRouter("resource")],
    ):
        recorder.received.append(settings)
        return {"settings": settings, "resource": resource}

    app = FastAPI()
    app.include_router(router)
    with TestClient(app) as client:
        response = client.get("/settings")
    assert response.status_code == 200, response.text
    assert response.json() == {"settings": {"env": "test"}, "resource": []}
    assert recorder.received[0] is recorder.created[0]
    assert recorder.events == ["closed"]


def test_security_with_scopes():
    oauth2_scheme = OAuth2PasswordBearer(
        tokenUrl="token", scopes={"me": "Read me", "items": "Read items"}
    )
    created: list[User] = []

    def get_current_user(
        security_scopes: SecurityScopes,
        token: Annotated[str, Depends(oauth2_scheme)],
    ) -> User:
        user = User(name=token, scopes=security_scopes.scopes)
        created.append(user)
        return user

    def build_app(*, from_router: bool) -> FastAPI:
        router = APIRouter(
            dependencies=[Security(get_current_user, scopes=["me"], name="user")]
        )
        route = router.get(
            "/me", dependencies=[Security(oauth2_scheme, scopes=["items"])]
        )
        if from_router:

            @route
            def me(user: Annotated[User, FromRouter("user")]):
                assert user is created[0]
                return {"name": user.name, "scopes": user.scopes}

        else:

            @route
            def me():
                pass  # pragma: no cover

        app = FastAPI()
        app.include_router(router)
        return app

    app = build_app(from_router=True)
    with TestClient(app) as client:
        response = client.get("/me", headers={"Authorization": "Bearer alice"})
        assert response.status_code == 200, response.text
        assert response.json() == {"name": "alice", "scopes": ["me"]}
        assert len(created) == 1
        unauthorized = client.get("/me")
        assert unauthorized.status_code == 401, unauthorized.text
    assert len(created) == 1
    schema = app.openapi()
    assert schema == build_app(from_router=False).openapi()
    operation = schema["paths"]["/me"]["get"]
    assert "parameters" not in operation
    assert operation["security"] == [{"OAuth2PasswordBearer": ["me", "items"]}]


def test_openapi_has_no_extra_parameters():
    recorder = Recorder()
    get_current_user = make_user_dependency(recorder)

    def build_app(*, from_router: bool) -> FastAPI:
        router = APIRouter(
            dependencies=[Depends(get_current_user, name="current_user")]
        )
        if from_router:

            @router.post("/items/{item_id}")
            def create_item(
                item_id: int,
                user: Annotated[User, FromRouter("current_user")],
                q: str | None = None,
            ):
                pass  # pragma: no cover

        else:

            @router.post("/items/{item_id}")
            def create_item(item_id: int, q: str | None = None):
                pass  # pragma: no cover

        app = FastAPI()
        app.include_router(router)
        return app

    schema = build_app(from_router=True).openapi()
    assert schema == build_app(from_router=False).openapi()
    assert schema["paths"] == snapshot(
        {
            "/items/{item_id}": {
                "post": {
                    "summary": "Create Item",
                    "operationId": "create_item_items__item_id__post",
                    "parameters": [
                        {
                            "name": "item_id",
                            "in": "path",
                            "required": True,
                            "schema": {"type": "integer", "title": "Item Id"},
                        },
                        {
                            "name": "q",
                            "in": "query",
                            "required": False,
                            "schema": {
                                "anyOf": [{"type": "string"}, {"type": "null"}],
                                "title": "Q",
                            },
                        },
                        {
                            "name": "authorization",
                            "in": "header",
                            "required": False,
                            "schema": {
                                "anyOf": [{"type": "string"}, {"type": "null"}],
                                "title": "Authorization",
                            },
                        },
                    ],
                    "responses": {
                        "200": {
                            "description": "Successful Response",
                            "content": {"application/json": {"schema": {}}},
                        },
                        "422": {
                            "description": "Validation Error",
                            "content": {
                                "application/json": {
                                    "schema": {
                                        "$ref": "#/components/schemas/HTTPValidationError"
                                    }
                                }
                            },
                        },
                    },
                }
            }
        }
    )


def test_missing_name_fails_at_startup():
    def get_db() -> str:
        return "db"  # pragma: no cover

    users_router = APIRouter()

    @users_router.get("/me")
    def me(current_user: Annotated[User, FromRouter("current_user")]):
        pass  # pragma: no cover

    protected_router = APIRouter(dependencies=[Depends(get_db, name="db")])
    protected_router.include_router(users_router, prefix="/users")
    app = FastAPI()
    app.include_router(protected_router)

    with pytest.raises(FastAPIError) as exc_info:
        with TestClient(app):
            pass  # pragma: no cover
    message = str(exc_info.value)
    assert "FromRouter('current_user')" in message
    assert "parameter 'current_user'" in message
    assert "GET /users/me" in message
    assert "Available names: 'db'." in message


def test_missing_name_on_app_route_fails_at_startup():
    app = FastAPI()

    @app.get("/me")
    def me(user: Annotated[User, FromRouter("current_user")]):
        pass  # pragma: no cover

    with pytest.raises(FastAPIError, match=r"Available names: none\."):
        with TestClient(app):
            pass  # pragma: no cover


def test_missing_name_raises_at_request_for_route_added_after_startup():
    router = APIRouter()
    app = FastAPI()
    app.include_router(router, prefix="/r")
    with TestClient(app) as client:

        @router.get("/me")
        def me(user: Annotated[User, FromRouter("current_user")]):
            pass  # pragma: no cover

        with pytest.raises(FastAPIError, match="No router dependency named"):
            client.get("/r/me")


def test_conflicting_names_in_same_router():
    def first() -> int:
        return 1  # pragma: no cover

    def second() -> int:
        return 2  # pragma: no cover

    router = APIRouter(dependencies=[Depends(first, name="value")])
    with pytest.raises(FastAPIError, match="used by more than one dependency"):

        @router.get("/", dependencies=[Depends(second, name="value")])
        def read():
            pass  # pragma: no cover


def _conflicting_routers() -> tuple[APIRouter, APIRouter]:
    def first() -> int:
        return 1  # pragma: no cover

    def second() -> int:
        return 2  # pragma: no cover

    inner = APIRouter(dependencies=[Depends(second, name="value")])

    @inner.get("/")
    def read(value: Annotated[int, FromRouter("value")]):
        pass  # pragma: no cover

    outer = APIRouter(dependencies=[Depends(first, name="value")])
    return outer, inner


def test_conflicting_names_across_routers_fail_at_include():
    # Without a prefix include_router() already builds the nested included routes.
    outer, inner = _conflicting_routers()
    outer.include_router(inner)
    app = FastAPI()
    with pytest.raises(FastAPIError, match="'value' is used by more than one"):
        app.include_router(outer)


def test_conflicting_names_across_routers_fail_at_startup():
    outer, inner = _conflicting_routers()
    outer.include_router(inner, prefix="/inner")
    app = FastAPI()
    app.include_router(outer, prefix="/api")
    with pytest.raises(FastAPIError, match="'value' is used by more than one"):
        with TestClient(app):
            pass  # pragma: no cover


def test_same_declaration_twice_is_not_a_conflict():
    calls: list[str] = []

    def get_value() -> list[str]:
        calls.append("called")
        return calls

    named = Depends(get_value, name="value")
    inner = APIRouter(dependencies=[named])

    @inner.get("/")
    def read(value: Annotated[list, FromRouter("value")]):
        assert value is calls
        return value

    outer = APIRouter(dependencies=[named])
    outer.include_router(inner)
    app = FastAPI()
    app.include_router(outer)
    with TestClient(app) as client:
        response = client.get("/")
    assert response.status_code == 200, response.text
    assert response.json() == ["called"]


def test_use_cache_false_runs_once_and_shares_object():
    created: list[object] = []

    def get_value() -> object:
        value = object()
        created.append(value)
        return value

    def sub_dependency(value: Annotated[object, FromRouter("value")]) -> object:
        return value

    router = APIRouter(dependencies=[Depends(get_value, use_cache=False, name="value")])

    @router.get("/")
    def read(
        value: Annotated[object, FromRouter("value")],
        again: Annotated[object, FromRouter("value")],
        from_sub: Annotated[object, Depends(sub_dependency)],
    ):
        assert value is created[0]
        assert again is value
        assert from_sub is value
        return len(created)

    app = FastAPI()
    app.include_router(router)
    with TestClient(app) as client:
        response = client.get("/")
    assert response.status_code == 200, response.text
    assert response.json() == 1


def test_from_router_in_sub_dependencies():
    recorder = Recorder()
    get_current_user = make_user_dependency(recorder)

    def get_permissions(user: Annotated[User, FromRouter("current_user")]) -> str:
        return f"perms-for-{user.name}"

    def get_audit(
        user: Annotated[User, FromRouter("current_user")],
    ) -> User:
        return user

    router = APIRouter(
        dependencies=[
            Depends(get_current_user, name="current_user"),
            # A router dependency can read names declared before it.
            Depends(get_audit, name="audit"),
        ]
    )

    @router.get("/")
    def read(
        permissions: Annotated[str, Depends(get_permissions)],
        audit_user: Annotated[User, FromRouter("audit")],
    ):
        assert audit_user is recorder.created[0]
        return permissions

    app = FastAPI()
    app.include_router(router)
    with TestClient(app) as client:
        response = client.get("/", headers={"Authorization": "Bearer token"})
    assert response.status_code == 200, response.text
    assert response.json() == "perms-for-alice"
    assert len(recorder.created) == 1


def test_router_dependency_cannot_read_a_later_name():
    def first(value: Annotated[int, FromRouter("second")]) -> int:
        return value  # pragma: no cover

    def second() -> int:
        return 2  # pragma: no cover

    router = APIRouter(
        dependencies=[
            Depends(first, name="first"),
            Depends(second, name="second"),
        ]
    )

    @router.get("/")
    def read():
        pass  # pragma: no cover

    app = FastAPI()
    app.include_router(router)
    with pytest.raises(FastAPIError, match="Available names: 'first', 'second'"):
        with TestClient(app):
            pass  # pragma: no cover


def test_validation_errors_are_not_duplicated():
    def get_token(x_token: Annotated[str, Header()]) -> str:
        return x_token  # pragma: no cover

    def use_token(token: Annotated[str, FromRouter("token")]) -> str:
        return token  # pragma: no cover

    router = APIRouter(dependencies=[Depends(get_token, name="token")])

    @router.get("/")
    def read(
        token: Annotated[str, FromRouter("token")],
        used: Annotated[str, Depends(use_token)],
    ):
        pass  # pragma: no cover

    app = FastAPI()
    app.include_router(router)
    with TestClient(app) as client:
        response = client.get("/")
    assert response.status_code == 422, response.text
    assert response.json() == snapshot(
        {
            "detail": [
                {
                    "type": "missing",
                    "loc": ["header", "x-token"],
                    "msg": "Field required",
                    "input": None,
                }
            ]
        }
    )


def test_dependency_overrides_apply_to_from_router():
    recorder = Recorder()
    get_current_user = make_user_dependency(recorder)
    override_user = User(name="override")

    router = APIRouter(dependencies=[Depends(get_current_user, name="current_user")])

    @router.get("/me")
    def me(user: Annotated[User, FromRouter("current_user")]):
        assert user is override_user
        return {"name": user.name}

    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_current_user] = lambda: override_user
    with TestClient(app) as client:
        response = client.get("/me")
    assert response.status_code == 200, response.text
    assert response.json() == {"name": "override"}


def test_default_value_syntax_and_annotated_dependencies():
    def get_value() -> str:
        return "value"

    router = APIRouter(
        dependencies=[Annotated[str, Depends(get_value, name="value")]],
    )

    @router.get("/")
    def read(value: str = FromRouter("value")):
        return value

    app = FastAPI()
    app.include_router(router)
    with TestClient(app) as client:
        response = client.get("/")
    assert response.status_code == 200, response.text
    assert response.json() == "value"


def test_lifespan_dependency():
    created: list[object] = []

    def get_pool() -> object:
        pool = object()
        created.append(pool)
        return pool

    router = APIRouter(
        dependencies=[Depends(get_pool, scope="lifespan", name="pool")],
    )

    @router.get("/")
    def read(pool: Annotated[object, FromRouter("pool")]):
        return pool is created[0]

    app = FastAPI()
    app.include_router(router)
    with TestClient(app) as client:
        assert client.get("/").json() is True
        assert client.get("/").json() is True
    assert len(created) == 1


def test_websocket():
    def get_user() -> User:
        return User(name="ws")

    router = APIRouter(dependencies=[Depends(get_user, name="user")])

    @router.websocket("/ws")
    async def ws(websocket: WebSocket, user: Annotated[User, FromRouter("user")]):
        await websocket.accept()
        await websocket.send_text(user.name)
        await websocket.close()

    app = FastAPI()
    app.include_router(router, prefix="/api")
    with TestClient(app) as client:
        with client.websocket_connect("/api/ws") as websocket:
            assert websocket.receive_text() == "ws"


def test_websocket_missing_name_fails_at_startup():
    router = APIRouter()

    @router.websocket("/ws")
    async def ws(websocket: WebSocket, user: Annotated[User, FromRouter("user")]):
        pass  # pragma: no cover

    app = FastAPI()
    app.include_router(router)
    with pytest.raises(FastAPIError, match=r"WEBSOCKET /ws"):
        with TestClient(app):
            pass  # pragma: no cover


@pytest.mark.parametrize("bad_name", ["", 1])
def test_invalid_names(bad_name: Any):
    with pytest.raises(ValueError, match="non-empty"):
        FromRouter(bad_name)
    with pytest.raises(ValueError, match="non-empty"):
        Depends(lambda: None, name=bad_name)


def test_from_router_cannot_be_combined_with_other_markers():
    app = FastAPI()
    with pytest.raises(AssertionError, match="`FromRouter` as a default value"):

        @app.get("/")
        def read(value: Annotated[str, Depends(lambda: "x")] = FromRouter("value")):
            pass  # pragma: no cover


def test_from_router_cannot_be_a_path_parameter():
    app = FastAPI()
    with pytest.raises(AssertionError, match="cannot use FromRouter"):

        @app.get("/{value}")
        def read(value: Annotated[str, FromRouter("value")]):
            pass  # pragma: no cover


def test_name_has_no_effect_on_parameter_dependencies():
    def get_value() -> str:
        return "value"

    app = FastAPI()

    @app.get("/")
    def read(value: Annotated[str, Depends(get_value, name="ignored")]):
        return value

    with TestClient(app) as client:
        assert client.get("/").json() == "value"


def test_dependency_overrides_with_from_router_in_sub_dependencies():
    recorder = Recorder()
    get_current_user = make_user_dependency(recorder)

    def unrelated() -> str:
        return "original"  # pragma: no cover

    def get_name(user: Annotated[User, FromRouter("current_user")]) -> str:
        return user.name

    def get_audit(user: Annotated[User, FromRouter("current_user")]) -> User:
        return user

    router = APIRouter(
        dependencies=[
            Depends(get_current_user, name="current_user"),
            Depends(get_audit, name="audit"),
        ]
    )

    @router.get("/")
    def read(
        name: Annotated[str, Depends(get_name)],
        audit: Annotated[User, FromRouter("audit")],
        other: Annotated[str, Depends(unrelated)],
    ):
        assert audit is recorder.created[0]
        return [name, other]

    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[unrelated] = lambda: "overridden"
    with TestClient(app) as client:
        response = client.get("/", headers={"Authorization": "Bearer token"})
    assert response.status_code == 200, response.text
    assert response.json() == ["alice", "overridden"]
    assert len(recorder.created) == 1
