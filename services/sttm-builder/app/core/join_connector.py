"""How a join condition attaches to the previous one.

The first condition has no connector. A missing connector is AND, which is the
predicate every existing join already compiles to. OR is significant only on a
later condition, so all-AND identities stay the same.
"""

from typing import Any


def join_connector(value: Any, *, applies: bool) -> str:
    if not applies:
        return "AND"
    token = str(value or "AND").strip().upper()
    return token if token in {"AND", "OR"} else "AND"


def later_condition_uses_or(conditions: list[Any]) -> bool:
    return any(
        isinstance(item, dict) and join_connector(item.get("connector"), applies=index > 0) == "OR"
        for index, item in enumerate(conditions)
    )
