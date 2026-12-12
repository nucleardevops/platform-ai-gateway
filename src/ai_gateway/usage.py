"""Daily token budgets and answer feedback, stored in PostgreSQL."""

from dataclasses import dataclass

from ai_gateway.config import LimitsConfig
from ai_gateway.database import Database


@dataclass(frozen=True)
class BudgetStatus:
    """Whether a user may make another model call today, and why not."""

    allowed: bool
    reason: str


class UsageStore:
    """Records token usage per user per day and enforces daily budgets.

    The check happens before a request and the usage is recorded after it, so one
    request can overshoot a budget slightly. That is acceptable for cost protection.
    Days are counted in UTC.
    """

    def __init__(self, database: Database, limits: LimitsConfig) -> None:
        self._database = database
        self._limits = limits

    def check_budget(self, user_oid: str) -> BudgetStatus:
        """Return whether the user and the whole service are still within today's budgets."""
        query = """
            SELECT
                COALESCE(SUM(input_tokens + output_tokens) FILTER (WHERE user_oid = %(user)s), 0),
                COALESCE(SUM(input_tokens + output_tokens), 0)
            FROM usage_daily
            WHERE usage_date = (now() AT TIME ZONE 'utc')::date
        """
        with self._database.connect(register_vector_type=False) as connection:
            row = connection.execute(query, {"user": user_oid}).fetchone()
        user_tokens, total_tokens = (int(row[0]), int(row[1])) if row else (0, 0)

        if total_tokens >= self._limits.global_daily_tokens:
            return BudgetStatus(allowed=False, reason="The assistant has reached its daily usage limit.")
        if user_tokens >= self._limits.user_daily_tokens:
            return BudgetStatus(allowed=False, reason="You have reached your daily usage limit.")
        return BudgetStatus(allowed=True, reason="")

    def record(self, user_oid: str, input_tokens: int, output_tokens: int) -> None:
        """Add one request and its tokens to today's totals."""
        statement = """
            INSERT INTO usage_daily (user_oid, usage_date, requests, input_tokens, output_tokens)
            VALUES (%(user)s, (now() AT TIME ZONE 'utc')::date, 1, %(input)s, %(output)s)
            ON CONFLICT (user_oid, usage_date) DO UPDATE SET
                requests = usage_daily.requests + 1,
                input_tokens = usage_daily.input_tokens + EXCLUDED.input_tokens,
                output_tokens = usage_daily.output_tokens + EXCLUDED.output_tokens
        """
        parameters = {"user": user_oid, "input": input_tokens, "output": output_tokens}
        with self._database.connect(register_vector_type=False) as connection:
            connection.execute(statement, parameters)

    def save_feedback(self, request_id: str, user_oid: str, rating: int, comment: str) -> None:
        """Store or update a user's rating of one answer."""
        statement = """
            INSERT INTO feedback (request_id, user_oid, rating, comment)
            VALUES (%(request_id)s, %(user)s, %(rating)s, %(comment)s)
            ON CONFLICT (request_id, user_oid) DO UPDATE SET
                rating = EXCLUDED.rating, comment = EXCLUDED.comment, created_at = now()
        """
        parameters = {"request_id": request_id, "user": user_oid, "rating": rating, "comment": comment}
        with self._database.connect(register_vector_type=False) as connection:
            connection.execute(statement, parameters)
