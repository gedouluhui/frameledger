"""Shared validation and operation-wide cooperative deadlines."""
import math
import time

from .errors import BudgetExhausted, InputError

MAX_SECONDS = 86400


def validate_budgets(*, max_frames=250000, max_pixels=16777216, max_seconds=120.0):
    if any(type(value) is not int or value <= 0 for value in (max_frames, max_pixels)):
        raise InputError('frame and pixel budgets must be positive integers')
    if (not isinstance(max_seconds, (int, float)) or isinstance(max_seconds, bool) or
            not 0 < max_seconds <= MAX_SECONDS or not math.isfinite(max_seconds)):
        raise InputError('cooperative time budget must be finite and in (0,86400] seconds')


class Budget:
    """One deadline spanning all decode and evidence checks for an operation."""

    def __init__(self, *, max_frames=250000, max_pixels=16777216, max_seconds=120.0):
        validate_budgets(max_frames=max_frames, max_pixels=max_pixels, max_seconds=max_seconds)
        self.max_frames = max_frames
        self.max_pixels = max_pixels
        self.max_seconds = max_seconds
        self.deadline = time.monotonic() + max_seconds

    def remaining_seconds(self):
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise BudgetExhausted(
                'seconds', self.max_seconds,
                'decode incomplete: cooperative time budget exceeded')
        return remaining

    def check(self):
        self.remaining_seconds()
