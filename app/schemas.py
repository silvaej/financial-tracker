from datetime import date
from datetime import date as DateType
from typing import Annotated

from pydantic import BaseModel, Field, StringConstraints

# A name/label field that must be non-empty once surrounding whitespace is
# stripped -- StringConstraints(strip_whitespace=True) strips *before* the
# min_length check runs, so a whitespace-only value (e.g. "   ") is rejected
# rather than passing as a "non-empty" 3-character string. See issue #69.
# The lengths match the VARCHAR columns in app/models.py, which Postgres enforces
# with a 500 and SQLite ignores.
ShortName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
NonEmptyStr = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=255)]
Color = Annotated[str, StringConstraints(max_length=7)]
ChannelType = Annotated[str, StringConstraints(max_length=30)]

# The dates and calendar years accepted. Far outside them, month arithmetic
# leaves what datetime.date can hold.
MIN_DATE = date(2000, 1, 1)
MAX_DATE = date(2100, 12, 31)

# The most a money column, Numeric(10, 2), can hold. Postgres rejects anything
# larger with a 500; SQLite doesn't.
MAX_MONEY = 99_999_999.99

# 100 years. A goal's months is a Postgres integer, so an unbounded value is a
# 500 there; SQLite doesn't care.
MAX_GOAL_MONTHS = 1200


class ChannelCreate(BaseModel):
    name: ShortName
    color: Color = "#8a8a8a"
    channel_type: ChannelType | None = None
    badge_label: str | None = None
    current_amount: float = Field(default=0, ge=-MAX_MONEY, le=MAX_MONEY)


class ChannelUpdate(BaseModel):
    name: ShortName
    color: Color
    channel_type: ChannelType | None = None
    current_amount: float = Field(default=0, ge=-MAX_MONEY, le=MAX_MONEY)


class ChannelBalanceUpdate(BaseModel):
    current_amount: float = Field(ge=-MAX_MONEY, le=MAX_MONEY)


class PayoutTemplateCreate(BaseModel):
    # 0 is legitimate here -- a brand-new payout template with no income
    # configured yet.
    income_amount: float = Field(default=0, ge=0, le=MAX_MONEY)
    receiving_channel_id: int | None = None
    payout_day: int = Field(ge=1, le=31)


class PayoutTemplateUpdate(BaseModel):
    income_amount: float = Field(ge=0, le=MAX_MONEY)
    receiving_channel_id: int | None = None
    payout_day: int = Field(ge=1, le=31)


class ExpenseCategoryCreate(BaseModel):
    name: ShortName
    color: Color = "#8a8a8a"


class ExpenseCategoryUpdate(BaseModel):
    name: ShortName
    color: Color


class ExpenseCreate(BaseModel):
    name: NonEmptyStr
    amount: float = Field(gt=0, le=MAX_MONEY)
    channel_id: int
    payout_template_id: int
    category_id: int | None = None
    due_day: int | None = Field(default=None, ge=1, le=31)


class ExpenseUpdate(BaseModel):
    name: NonEmptyStr
    amount: float = Field(gt=0, le=MAX_MONEY)
    channel_id: int
    payout_template_id: int
    category_id: int | None = None
    due_day: int | None = Field(default=None, ge=1, le=31)


class OneTimeExpenseCreate(BaseModel):
    name: NonEmptyStr
    amount: float = Field(gt=0, le=MAX_MONEY)
    channel_id: int
    payout_template_id: int
    category_id: int | None = None
    date: DateType = Field(ge=MIN_DATE, le=MAX_DATE)


class OneTimeExpenseUpdate(BaseModel):
    name: NonEmptyStr
    amount: float = Field(gt=0, le=MAX_MONEY)
    channel_id: int
    payout_template_id: int
    category_id: int | None = None
    date: DateType = Field(ge=MIN_DATE, le=MAX_DATE)


class TransferCreate(BaseModel):
    payout_id: int
    from_channel_id: int
    to_channel_id: int
    amount: float = Field(gt=0, le=MAX_MONEY)


class TransferUpdate(BaseModel):
    amount: float = Field(gt=0, le=MAX_MONEY)


class AssetCreate(BaseModel):
    name: NonEmptyStr
    amount: float = Field(gt=0, le=MAX_MONEY)
    channel_id: int | None = None


class AssetUpdate(BaseModel):
    name: NonEmptyStr
    amount: float = Field(gt=0, le=MAX_MONEY)
    channel_id: int | None = None


class GoalCreate(BaseModel):
    name: NonEmptyStr
    target: float = Field(gt=0, le=MAX_MONEY)
    # A starting balance for a goal that already had real-world progress
    # before being tracked here (see issue #207). Goal.allocated is
    # otherwise a running total of starting_allocated + sum(GoalContribution
    # amounts) (crud._recompute_goal_allocated) -- this seeds that total at
    # creation. It can also be edited later via GoalUpdate (#238), which
    # re-solves starting_allocated to keep the invariant intact rather than
    # letting allocated drift from it.
    allocated: float = Field(default=0, ge=0, le=MAX_MONEY)
    months: int = Field(default=1, gt=0, le=MAX_GOAL_MONTHS)
    channel_id: int | None = None
    round_up_to_hundred: bool = False


class GoalUpdate(BaseModel):
    name: NonEmptyStr
    target: float = Field(gt=0, le=MAX_MONEY)
    # Freely editable (#238), unlike a plain derived field: crud.update_goal
    # re-solves starting_allocated = allocated - current_contributions_total
    # so that starting_allocated + sum(GoalContribution amounts) still
    # equals this value afterward, and any later contribution add/edit/
    # delete (crud._recompute_goal_allocated) correctly lands back on it
    # plus whatever the contribution changed.
    # crud.update_goal refuses a change that would go negative, but accepts an
    # already-negative value resubmitted by an edit of another field.
    allocated: float = Field(ge=-MAX_MONEY, le=MAX_MONEY)
    # The column's limit; crud.update_goal holds a changed value to
    # MAX_GOAL_MONTHS.
    months: int = Field(gt=0, le=2**31 - 1)
    channel_id: int | None = None


class GoalContributionCreate(BaseModel):
    goal_id: int
    channel_id: int
    payout_id: int
    amount: float = Field(gt=0, le=MAX_MONEY)


class GoalContributionUpdate(BaseModel):
    amount: float = Field(gt=0, le=MAX_MONEY)


# A canvas position in pixels. The bounds are far past any real board; they only
# keep nonsense (and NaN/Infinity, which JSON parsing lets through) out.
Coordinate = Annotated[float, Field(ge=-100_000, le=100_000, allow_inf_nan=False)]


class PlacementUpdate(BaseModel):
    payout_id: int
    x: Coordinate
    y: Coordinate


class CanvasChannelPlacementIn(BaseModel):
    channel_id: int
    # None leaves the position to the server.
    x: Coordinate | None = None
    y: Coordinate | None = None
    # Where the channel's Expenses card was dragged to; None means it follows
    # the channel.
    expense_x: Coordinate | None = None
    expense_y: Coordinate | None = None


class CanvasGoalPlacementIn(BaseModel):
    goal_id: int
    x: Coordinate | None = None
    y: Coordinate | None = None


class CanvasTransferIn(BaseModel):
    from_channel_id: int
    to_channel_id: int
    amount: float


class CanvasGoalContributionIn(BaseModel):
    channel_id: int
    goal_id: int
    amount: float


class CanvasSaveIn(BaseModel):
    channel_placements: list[CanvasChannelPlacementIn] = []
    goal_placements: list[CanvasGoalPlacementIn] = []
    transfers: list[CanvasTransferIn] = []
    goal_contributions: list[CanvasGoalContributionIn] = []


class CanvasPreviewOut(BaseModel):
    channel_balances: dict[int, float]
    goal_contributed: dict[int, float]
    unfunded_channel_ids: list[int]
    underfunded_goal_ids: list[int]


class CreditLineCreate(BaseModel):
    name: NonEmptyStr
    limit: float = Field(gt=0, le=MAX_MONEY)
    # 0 is legitimate here -- a brand-new credit line with nothing charged
    # to it yet.
    used: float = Field(default=0, ge=0, le=MAX_MONEY)
    channel_id: int | None = None


class CreditLineUpdate(BaseModel):
    name: NonEmptyStr
    limit: float = Field(gt=0, le=MAX_MONEY)
    used: float = Field(ge=0, le=MAX_MONEY)
    channel_id: int | None = None


class SignupKeyCreate(BaseModel):
    max_uses: int = Field(default=1, ge=1, le=1_000_000)
    expires_days: int | None = Field(default=None, ge=1, le=36_500)
