"""What this package promises.

`__all__` is the promise; `dir()` still shows everything the module happens to
hold, because Python does not hide attributes. So these check the two things
that matter: every promised name exists, and `import *` brings in nothing this
package did not define.

The failure this prevents is quiet. Before `__all__`, `prism_climate.np` was a
working import path, so a caller could come to depend on it -- and re-ordering
an import in `__init__.py` would break them, with no version change signalling
anything.
"""

from __future__ import annotations

import re
import types
from pathlib import Path

import prism_climate


def test_every_promised_name_exists() -> None:
    missing = [name for name in prism_climate.__all__ if not hasattr(prism_climate, name)]
    assert not missing, f"__all__ names that do not resolve: {missing}"


def test_nothing_is_promised_twice() -> None:
    duplicates = {n for n in prism_climate.__all__ if prism_climate.__all__.count(n) > 1}
    assert not duplicates, f"listed more than once: {sorted(duplicates)}"


def test_star_import_brings_in_only_this_package() -> None:
    """The concrete regression: `from prism_climate import *` used to import
    numpy, xarray, json, hashlib and Path into the caller's namespace."""
    namespace: dict[str, object] = {}
    exec("from prism_climate import *", namespace)  # noqa: S102

    # Type aliases (`GeometryInput`, `MaskMode`, ...) are values rather than
    # classes and carry no `__module__`, so they are judged by being listed
    # rather than by where they claim to come from.
    promised = set(prism_climate.__all__)

    foreign = []
    for name, value in namespace.items():
        if name.startswith("__") or name in promised:
            continue
        if isinstance(value, types.ModuleType):
            foreign.append(name)
            continue
        module = getattr(value, "__module__", None)
        if module is not None and not module.startswith("prism_climate"):
            foreign.append(name)

    assert not foreign, f"star import leaked names beyond __all__: {sorted(foreign)}"


def test_nothing_promised_comes_from_another_package() -> None:
    """The other direction: `__all__` must not re-export someone else's symbol.
    `UTC`, `Path` and `MemoryFile` are stdlib or third-party and were reachable
    here only because this module imports them.

    Checked by finding where each name is *defined in the source*, not by
    `__module__`: a `TypeAlias` is a value rather than a class, and reports the
    module of its first member -- so `GeometryInput` claims `shapely` and would
    look foreign while being entirely this package's.
    """
    package_dir = Path(prism_climate.__file__).parent
    source = "".join(path.read_text(encoding="utf-8") for path in sorted(package_dir.glob("*.py")))
    defined = set(re.findall(r"^(?:class |def |)(\w+)(?:\s*[:=]|\()", source, re.MULTILINE))
    # `__version__` is assigned inside a try/except, so it never starts a line. Indented
    # matches are accepted only for dunders, so an ordinary local variable in some function
    # cannot quietly vouch for a name in `__all__`.
    defined |= set(re.findall(r"^\s+(__\w+__)\s*=", source, re.MULTILINE))
    # A submodule -- `testing` -- is this package's own code as much as any class here, and
    # is imported rather than defined, so no assignment names it.
    defined |= {path.stem for path in package_dir.glob("*.py")}

    borrowed = [name for name in prism_climate.__all__ if name not in defined]
    assert not borrowed, f"__all__ re-exports names this package does not define: {borrowed}"


def test_the_documented_entry_points_are_promised() -> None:
    """The module docstring names these as the public surface, so a reader
    following it must not find them missing from `__all__`."""
    for name in ("fetch", "open", "provisional_boundary", "Destination"):
        assert name in prism_climate.__all__, name
