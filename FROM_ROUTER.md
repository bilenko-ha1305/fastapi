# Router dependency values: `Depends(name=...)` and `FromRouter`

> Fork addition on top of FastAPI 0.167.0. Not part of upstream FastAPI.

Dependencies declared in `dependencies=[...]` run for every *path operation* below
them, but their return value is discarded. If an endpoint needs that value (for
example the authenticated user), it normally has to declare the same
`Depends(...)` again.

With this fork you can **name** a router-level dependency and **read its value**
in any *path operation* below it:

```python
from typing import Annotated

from fastapi import APIRouter, Depends, FastAPI, FromRouter

users_router = APIRouter()


@users_router.get("/me")
async def me(user: Annotated[User, FromRouter("current_user")]):
    return user


protected_router = APIRouter(
    dependencies=[Depends(get_current_user, name="current_user")],
)
protected_router.include_router(users_router, prefix="/users", tags=["users"])

app = FastAPI()
app.include_router(protected_router)
```

`get_current_user` runs **once** per request, and `user` is the **same object**
it returned (`user is <returned value>`).

## `name=` on `Depends` and `Security`

```python
Depends(get_current_user, name="current_user")
Security(get_current_user, scopes=["me"], name="current_user")
Annotated[User, Depends(get_current_user, name="current_user")]  # in dependencies=[...]
```

* Optional. Without `name=` nothing changes.
* It only matters in `dependencies=[...]` lists: `FastAPI(dependencies=...)`,
  `APIRouter(dependencies=...)`, `include_router(..., dependencies=...)` and
  `@router.get(..., dependencies=...)`. On a dependency declared as a parameter
  it has no effect.
* Must be a non-empty string.

## `FromRouter(name)`

```python
user: Annotated[User, FromRouter("current_user")]   # recommended
user: User = FromRouter("current_user")             # also works
```

* The type checker sees the parameter as `User`.
* The name is looked up along the whole chain of the route:
  `FastAPI(dependencies=...)` → each enclosing `APIRouter(dependencies=...)` and
  `include_router(..., dependencies=...)` → the decorator's `dependencies=`.
* Works in endpoints, in sub-dependencies (any depth) and in WebSocket routes.
  A router-level dependency can read names declared **before** it in the chain.
* The parameter does not appear in OpenAPI. The rest of the schema is unchanged.

## Behavior

| Case | Result |
| --- | --- |
| `async def` / `def` dependency | Supported. |
| Dependency with `yield` | The parameter gets the yielded value. Teardown runs as usual. |
| Dependency with sub-dependencies, `Security` with `scopes` | Supported. Scopes are the ones declared on the router dependency. |
| `use_cache=False` | Still one call. Every `FromRouter` reads the value from that call. |
| `scope="lifespan"` | Supported. The parameter gets the startup value. |
| Dependency raises `HTTPException` | Same as before: the response is sent, the endpoint isn't called. |
| Dependency has validation errors (422) | Same as before. Each error is reported once. |
| `app.dependency_overrides[get_current_user] = ...` | `FromRouter` gets the override's value. |

## Errors

All of these are `fastapi.exceptions.FastAPIError`.

* **Unknown name**: raised at application startup (`with TestClient(app)`,
  uvicorn startup, or the first request when there is no lifespan). The
  message has the method and path, the parameter name and the available names:

  ```
  FromRouter('current_user') for parameter 'user' of GET /users/me: no dependency
  with this name is declared ... Available names: 'db'.
  ```

  A route is only checked as part of the app. A route defined in a router that
  is included later is not an error until the app starts.
* **One name used for different dependencies in one chain**: raised when the
  route is built, at `include_router()` or at startup. Declaring the *same*
  `Depends(...)` object (or an equal one) twice is allowed.
* `FromRouter` on a path parameter, or together with another FastAPI marker on
  the same parameter: `AssertionError` when the route is declared, as for other
  invalid parameter declarations.

## Limitations

* Routes added **after** the app has started aren't checked at startup. An
  unknown name there fails at request time with a clear `FastAPIError`.
* An `APIRouter` served as an ASGI app on its own, without `FastAPI`, has no
  startup check.
* A function used in `app.dependency_overrides` can use `FromRouter` only with
  names that the dependency it replaces already reads.
* `FromRouter` can't be used inside `scope="lifespan"` dependencies.
* A `yield` dependency with `scope="request"` that reads a router dependency with
  `scope="function"` gets the value. The value's teardown may run before its own
  teardown. This mirrors the rule FastAPI enforces for regular `Depends`, but it
  isn't checked here.
