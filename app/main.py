import os
from collections.abc import Awaitable, Callable

from fastapi import Depends, FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exception_handlers import http_exception_handler as default_http_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import ValidationError
from slowapi.errors import RateLimitExceeded
from slowapi.middleware import SlowAPIMiddleware
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.sessions import SessionMiddleware

from app import crud, models
from app.auth import SESSION_COOKIE_MAX_AGE_SECONDS, NotAuthenticated, get_current_user
from app.config import settings
from app.csrf import csrf_protect
from app.database import get_db
from app.oauth import OAUTH_REDIRECT_ORIGINS
from app.rate_limit import limiter
from app.routers import (
    admin,
    assets,
    auth,
    calendar,
    cashflow,
    channels,
    credit,
    expense_categories,
    expenses,
    export,
    goal_contributions,
    goals,
    oauth,
    onboarding,
    one_time_expenses,
    overview,
    payout_templates,
    transfers,
    vista,
)
from app.templating import templates

app = FastAPI(title="Vantage", dependencies=[Depends(csrf_protect)])
app.state.limiter = limiter
app.add_middleware(SlowAPIMiddleware)

# Vercel sets VERCEL=1 on every deployed invocation (production and preview);
# it's unset locally (Docker/Compose), which still runs over plain http.
app.add_middleware(
    SessionMiddleware,
    secret_key=settings.secret_key,
    session_cookie="ft_session",
    max_age=SESSION_COOKIE_MAX_AGE_SECONDS,
    # "strict" would drop this cookie on the redirect an OAuth provider sends
    # back to /auth/<provider>/callback (a cross-site top-level navigation),
    # breaking authlib's state/nonce check every time -- "lax" is still sent
    # on top-level GET redirects but not cross-site subresource/form
    # requests, and app/csrf.py's own token check doesn't rely on SameSite
    # anyway, so this doesn't weaken CSRF protection.
    same_site="lax",
    https_only=os.environ.get("VERCEL") == "1",
)

# CSP audited against this app's actual resource usage (see #73): htmx from
# unpkg, the compiled Tailwind stylesheet + Google Fonts, and same-origin
# everything else (channel logos/avatars are served through app routes, not
# data: URIs). 'unsafe-inline' on script-src/style-src is a real, deliberate
# gap, not an oversight -- the app relies throughout on inline onclick/
# onchange/oninput handlers and a few inline style="width: {{ pct }}%"
# attributes (progress bars, dynamic channel colors) that would need a
# larger template refactor (nonces don't cover inline *event handler*
# attributes at all) to remove. Still meaningfully restricts remote script/
# object/frame sources and exfiltration paths even with that gap.
_CSP = (
    "default-src 'self'; "
    "script-src 'self' 'unsafe-inline' https://unpkg.com; "
    "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
    "font-src 'self' https://fonts.gstatic.com; "
    "img-src 'self'; "
    "connect-src 'self'; "
    "frame-ancestors 'none'; "
    "base-uri 'self'; "
    # The OAuth provider origins are required here, not optional hardening
    # slack: the login form submits to /auth/{provider}/start, which 302s to
    # the provider, and Chrome checks form-action against every redirect hop
    # -- omitting them blocks login outright (issue #129). Still restricts
    # submissions to arbitrary third-party origins, which is the exfiltration
    # path this directive exists to close.
    "form-action 'self' " + " ".join(OAUTH_REDIRECT_ORIGINS)
)


@app.middleware("http")
async def security_headers(
    request: Request, call_next: Callable[[Request], Awaitable[Response]]
) -> Response:
    response = await call_next(request)
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "same-origin"
    response.headers["Content-Security-Policy"] = _CSP
    if os.environ.get("VERCEL") == "1":
        response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
    return response


app.mount("/static", StaticFiles(directory="app/static"), name="static")


@app.exception_handler(NotAuthenticated)
def not_authenticated_handler(request: Request, exc: NotAuthenticated) -> Response:
    # An invite link opened while signed out is picked up again after login.
    if request.url.path.startswith("/vista/join/"):
        request.session["pending_join"] = request.url.path.rsplit("/", 1)[-1][:64]
    if request.headers.get("HX-Request") == "true":
        return Response(status_code=200, headers={"HX-Redirect": "/login"})
    return RedirectResponse(url="/login", status_code=303)


@app.exception_handler(RateLimitExceeded)
def rate_limit_exceeded_handler(request: Request, exc: RateLimitExceeded) -> Response:
    # slowapi's own default handler responds with {"error": ...}, not
    # {"detail": ...} -- base.html's global htmx:responseError listener does
    # `alertMessage.textContent = data.detail` for every error path in this
    # app (see ValidationError/OwnershipError/ChannelInUseError below/
    # elsewhere), so a mismatched key would render as "undefined" instead of
    # a real message on a rate-limited htmx request.
    return JSONResponse(
        status_code=429, content={"detail": "Too many requests. Please wait and try again."}
    )


@app.exception_handler(StarletteHTTPException)
async def http_exception_handler(request: Request, exc: StarletteHTTPException) -> Response:
    # Only genuinely unmatched routes get the custom 404 page below -- every
    # app-raised HTTPException(404) (ownership checks, admin gating, a
    # missing avatar/logo, ...) has already matched a real route by the time
    # its handler raises, so FastAPI's own APIRoute.matches() has stamped
    # scope["route"] with that route before we ever see the exception here.
    # Starlette's router only reaches its own not_found() -- the actual
    # "nothing matched this path/method at all" case this issue is about --
    # without ever setting scope["route"]. Delegating those app-raised 404s
    # (and every non-404 status) to FastAPI's default handler preserves their
    # specific `detail` message for base.html's global htmx:responseError
    # toast instead of silently swapping in a generic "not found" page.
    if exc.status_code != 404 or request.scope.get("route") is not None:
        return await default_http_exception_handler(request, exc)
    if request.headers.get("HX-Request") == "true":
        # 200, not 404: htmx doesn't swap non-2xx responses, so a boosted nav
        # click to an unmatched route needs a success status for #page-content
        # to actually receive this fragment (mirrors every mutating route's
        # own always-200-on-success convention elsewhere in this app).
        return templates.TemplateResponse(request, "partials/not_found_page.html", {})
    return templates.TemplateResponse(request, "not_found.html", {}, status_code=404)


@app.exception_handler(RequestValidationError)
@app.exception_handler(ValidationError)
def schema_validation_error_handler(
    request: Request, exc: ValidationError | RequestValidationError
) -> Response:
    # Routers build app/schemas.py models by hand from individually-parsed
    # Form(...) fields (see CLAUDE.md's "Optional FK form fields" note) rather
    # than declaring the schema itself as a FastAPI request-body dependency,
    # so FastAPI's own automatic RequestValidationError -> 422 handling never
    # kicks in for a gt=0/min_length violation raised inside a route body --
    # without this handler it would surface as an unhandled 500 instead.
    # FastAPI's own RequestValidationError gets the same shape: its default
    # list would show as "[object Object]".
    #
    # `detail` must be a plain string, not FastAPI's default list-of-dicts
    # shape: base.html's global `htmx:responseError` listener does
    # `alertMessage.textContent = data.detail` for every error path in this
    # app (see OwnershipError -> 404, ChannelInUseError -> 409, both plain
    # strings) -- assigning an array there would render as "[object Object]".
    message = "; ".join(f"{err['loc'][-1]}: {err['msg']}" for err in exc.errors())
    return JSONResponse(status_code=422, content=jsonable_encoder({"detail": message}))


@app.exception_handler(crud.AmountError)
@app.exception_handler(crud.GoalEditError)
def rejected_value_handler(request: Request, exc: Exception) -> Response:
    return JSONResponse(status_code=422, content={"detail": str(exc)})


@app.exception_handler(crud.NameTakenError)
def name_taken_handler(request: Request, exc: crud.NameTakenError) -> Response:
    return JSONResponse(status_code=409, content={"detail": str(exc)})


app.include_router(auth.router)
app.include_router(vista.router)
app.include_router(oauth.router)
app.include_router(channels.router)
app.include_router(payout_templates.router)
app.include_router(expense_categories.router)
app.include_router(expenses.router)
app.include_router(one_time_expenses.router)
app.include_router(transfers.router)
app.include_router(goal_contributions.router)
app.include_router(assets.router)
app.include_router(goals.router)
app.include_router(credit.router)
app.include_router(overview.router)
app.include_router(cashflow.router)
app.include_router(calendar.router)
app.include_router(export.router)
app.include_router(onboarding.router)
app.include_router(admin.router)


@app.get("/health")
def health(db: Session = Depends(get_db)) -> JSONResponse:
    try:
        db.execute(text("SELECT 1"))
    except SQLAlchemyError:
        return JSONResponse({"status": "error"}, status_code=503)
    return JSONResponse({"status": "ok"})


@app.get("/")
def index(
    request: Request,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
) -> Response:
    return overview.index(request, db, current_user)
