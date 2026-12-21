"""Backend registry — register and create by id."""

from __future__ import annotations

from typing import Any, Callable, TypeVar

from .base import Backend

_T = TypeVar("_T", bound=Backend)

_REGISTRY: dict[str, Callable[[], Backend]] = {}


def register_backend(backend_id: str) -> Callable[[type[_T]], type[_T]]:
    """Decorator: `@register_backend("fake")` on a Backend class."""

    def deco(cls: type[_T]) -> type[_T]:
        _REGISTRY[backend_id] = cls  # type: ignore[assignment]
        cls.id = backend_id  # type: ignore[attr-defined]
        return cls

    return deco


def available_backends() -> list[str]:
    return sorted(_REGISTRY)


def get_backend_class(backend_id: str) -> Callable[[], Backend]:
    if backend_id not in _REGISTRY:
        known = ", ".join(available_backends()) or "(none)"
        raise KeyError(f"Unknown backend {backend_id!r}. Known: {known}")
    return _REGISTRY[backend_id]


def create_backend(backend_id: str, settings: dict[str, Any] | None = None) -> Backend:
    factory = get_backend_class(backend_id)
    backend = factory()
    if settings:
        backend.configure(settings)
    return backend
