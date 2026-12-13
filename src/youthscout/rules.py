"""Named policy facade; Erasmus is the compatibility default, not universal policy."""
from datetime import date
from .future_formats import FutureErasmusFormats
from .models import Decision, Post, SourceRule
from .policies.erasmus import RuleEngine as ErasmusPolicy, normalize
# Compatibility helpers used by preserved form/external evidence extraction.
from .policies.erasmus import _dates_in, _program_dates


class RuleEngine:
    def __init__(self, today: date | None = None, *, policy: str = "erasmus",
                 future_erasmus_formats: FutureErasmusFormats = FutureErasmusFormats(),
                 historical_guard=None):
        if policy != "erasmus":
            raise ValueError(f"unknown policy: {policy}")
        self.policy = ErasmusPolicy(today, future_erasmus_formats=future_erasmus_formats,
                                    historical_guard=historical_guard)

    def decide(self, post: Post, rule: SourceRule) -> Decision:
        return self.policy.decide(post, rule)
