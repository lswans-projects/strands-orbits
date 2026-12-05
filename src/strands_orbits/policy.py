"""Policies turn observations into simulated actions."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Callable, Mapping
from typing import Any

from .models import Action, Observation

PolicyResult = Action | Mapping[str, Any] | None
PolicyCallable = Callable[..., PolicyResult]


class Policy(ABC):
    """Base policy, mirroring the robots policy contract."""

    @abstractmethod
    def act(self, observation: Observation, *, instruction: str | None = None) -> Action | None:
        """Return one action, or None to hold."""

    def reset(self) -> None:
        """Reset policy state between runs. Stateless policies need no work."""

        return None

    def needs_observation(self, *, instruction: str | None = None) -> bool:
        return True

    def requirements(self) -> Mapping[str, Any]:
        return {}


class CallablePolicy(Policy):
    """Adapt a Python callable to the Policy interface."""

    def __init__(self, function: Callable[..., PolicyResult]) -> None:
        self.function = function

    def act(self, observation: Observation, *, instruction: str | None = None) -> Action | None:
        result = self.function(observation, instruction=instruction)
        if result is None:
            return None
        if isinstance(result, Action):
            return result
        if isinstance(result, Mapping):
            return Action(kind=str(result.get("kind", "action")), parameters=result)
        raise TypeError("a policy callable must return Action, a mapping, or None")
