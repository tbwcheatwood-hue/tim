"""Domain routers for Telemetry and Interface Module (T.I.M.).

`register_routers(app)` includes every core router plus any other module in
this package that exposes a `router` attribute (an APIRouter or a list of
them). New domain modules only need to define `router`; no edit to the main
entrypoint is needed.
"""

from __future__ import annotations

import importlib
import pkgutil

CORE_MODULES = ("pages", "settings", "vehicles", "manuals", "diagrams", "diagnostics", "ws")
_SKIP_MODULES = {"common", "__init__"}


def _router_module_names() -> list[str]:
    names = list(CORE_MODULES)
    for info in pkgutil.iter_modules(__path__):
        if info.name in names or info.name in _SKIP_MODULES or info.name.startswith("_"):
            continue
        names.append(info.name)
    return names


def register_routers(app) -> None:
    for name in _router_module_names():
        module = importlib.import_module(f"{__name__}.{name}")
        router = getattr(module, "router", None)
        if router is None:
            continue
        if isinstance(router, (list, tuple)):
            for item in router:
                app.include_router(item)
        else:
            app.include_router(router)
