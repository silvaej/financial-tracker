from fastapi.templating import Jinja2Templates
from starlette.requests import Request

from app import crud
from app.config import settings


def _current_user_context(request: Request) -> dict[str, object]:
    # get_current_user (app/auth.py) stashes the resolved user on request.state
    # so every template render gets `current_user` (e.g. the rail's avatar)
    # without threading it through each router's own render context. None on
    # login.html/unauthenticated responses, where get_current_user never ran.
    user = getattr(request.state, "user", None)
    # Exposed globally so base.html can conditionally show the Admin nav
    # item -- see issue #65. Real enforcement is require_admin (app/auth.py)
    # on the actual /admin routes; this is just for hiding the link from
    # users who'd get a 404 anyway.
    is_admin = user is not None and user.email in settings.admin_email_set
    # Exposed globally (rather than threaded through every route's render
    # context) so macros.peso() and every hardcoded currency-prefix span in
    # the templates render in the signed-in user's chosen currency without
    # each call site having to pass it in.
    return {
        "current_user": user,
        "currency_symbol": crud.currency_symbol_for(user),
        # For the New Vista dialog, which every page carries.
        "currency_label": dict(crud.CURRENCY_OPTIONS).get(user.currency_code if user else "PHP"),
        "is_admin": is_admin,
    }


templates = Jinja2Templates(directory="app/templates", context_processors=[_current_user_context])
# Available in every template as `ordinal_label(day)` without an explicit
# import -- see crud.ordinal_label's docstring (issue #189).
templates.env.globals["ordinal_label"] = crud.ordinal_label
# The palettes the signed-out pages will accept from browser storage.
templates.env.globals["palette_keys"] = sorted(crud.PALETTE_KEYS)
# Used by the badge macros to pick white or black initials.
templates.env.globals["badge_text_is_white"] = crud.badge_text_is_white
# Available in every template as `month_label(year, month)` -- see
# crud.month_label's docstring (#240 phase 5a).
templates.env.globals["month_label"] = crud.month_label
# Available in every template as `expense_is_paid(expense, today)` -- see
# crud.expense_is_paid's docstring (#236). Callers must pass a `today` date
# from their own render context rather than this computing it itself, so a
# whole request/render uses one consistent "today".
templates.env.globals["expense_is_paid"] = crud.expense_is_paid
