class InputError(ValueError):
    """Invalid, unsupported or incomplete evidence; CLI exit code 2."""


class BudgetExhausted(InputError):
    """A valid positive budget stopped evidence collection before completion."""

    def __init__(self, budget, limit, detail):
        self.budget = budget
        self.limit = limit
        super().__init__(detail)
