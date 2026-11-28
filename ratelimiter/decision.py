from dataclasses import dataclass


@dataclass(frozen=True)
class Decision:
    """The answer to "may this request go through?".

    Every algorithm returns this same shape, so the middleware (and later the
    LLM gateway) doesn't care which algorithm made the decision.
    frozen=True makes it immutable: once decided, nobody can change it by accident.
    """

    allowed: bool
    limit: int            # the configured maximum per window
    remaining: int        # how many more units fit in the current window
    reset_after_s: float  # seconds until the current window ends
    retry_after_s: float  # seconds the client should wait; 0.0 when allowed
