import re
from typing import Union

import cxxfilt


class StringModifier:
    def evaluate(self, value: str) -> bool:
        raise NotImplementedError


class fuzzy(StringModifier):
    def __init__(self, pattern: str):
        self.pattern = pattern
        self.regex = re.compile(pattern)

    def evaluate(self, value: str) -> bool:
        return self.regex.search(value) is not None


class demangle(StringModifier):
    def __init__(self, expected: Union[str, StringModifier]):
        self.expected = expected

    def evaluate(self, value: str) -> bool:
        try:
            demangled = cxxfilt.demangle(value)
        except Exception:
            demangled = value

        if isinstance(self.expected, StringModifier):
            return self.expected.evaluate(demangled)
        return bool(demangled == self.expected)
