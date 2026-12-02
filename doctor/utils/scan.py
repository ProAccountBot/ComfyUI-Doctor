from __future__ import annotations

import re
from typing import Any, Callable, Iterable

URL_PATTERN = re.compile(r"https?://[^\s\"']+")


def iter_strings(value: Any) -> Iterable[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from iter_strings(item)
    elif isinstance(value, (list, tuple, set)):
        for item in value:
            yield from iter_strings(item)


def iter_string_leaves(
    value: Any,
    path: tuple[Any, ...] = (),
    *,
    skip_paths: Callable[[tuple[Any, ...], Any], bool] | Iterable[tuple[Any, ...]] | None = None,
    collect_trace: bool = False,
) -> Iterable[str] | Iterable[tuple[str, tuple[Any, ...]]]:
    def should_skip(path_value: tuple[Any, ...], child_value: Any) -> bool:
        if skip_paths is None:
            return False
        if callable(skip_paths):
            return bool(skip_paths(path_value, child_value))
        for prefix in skip_paths:
            if path_value[: len(prefix)] == prefix:
                return True
        return False

    if should_skip(path, value):
        return
    if isinstance(value, str):
        if collect_trace:
            yield value, path
        else:
            yield value
        return
    if isinstance(value, dict):
        for key, item in value.items():
            yield from iter_string_leaves(
                item,
                path + (key,),
                skip_paths=skip_paths,
                collect_trace=collect_trace,
            )
    elif isinstance(value, (list, tuple, set)):
        for index, item in enumerate(value):
            yield from iter_string_leaves(
                item,
                path + (index,),
                skip_paths=skip_paths,
                collect_trace=collect_trace,
            )


def extract_urls(strings: Iterable[str]) -> list[str]:
    urls: list[str] = []
    for item in strings:
        for match in URL_PATTERN.findall(item):
            urls.append(match)
    return urls
