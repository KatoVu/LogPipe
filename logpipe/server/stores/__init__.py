"""Log store adapters: each backend's UI reads and query compiler behind one interface
(:class:`~.base.StoreReads`, :class:`~.base.Compiler`).

The one place that maps a store to what the server builds on it: its reads, its metrics series
and its control-docs sink. A new backend adds a branch to :func:`_kind` and to each function."""

from __future__ import annotations

from .base import FACETS, Compiler, StoreReads, level


def _kind(store) -> str:
    from ...storage.memory import MemoryStore
    from ..dataplane import RemoteStore

    if isinstance(store, RemoteStore):  # first: it answers for the client's real store
        return "remote"
    if isinstance(store, MemoryStore):
        return "memory"
    if hasattr(store, "client"):  # the ClickHouse store
        return "clickhouse"
    raise ValueError(f"no reads for store {type(store).__name__}")


def reads_for(store) -> StoreReads:
    kind = _kind(store)
    if kind == "remote":
        return store.reads()
    if kind == "memory":
        from .memory import MemoryReads

        return MemoryReads(store)
    from .clickhouse import ClickHouseReads

    return ClickHouseReads(store)


def series_for(store):
    """Where the server's own metrics samples go."""
    from ..metrics import ClickHouseSeries, MemorySeries

    kind = _kind(store)
    if kind == "remote":
        from ..dataplane import Remote

        return Remote(store.tunnel, "series")
    if kind == "memory":
        return MemorySeries()
    return ClickHouseSeries(store.client)


def service_series_for(store):
    """Where the services' own metrics (``POST /v1/metrics``) are kept, or None: the memory store
    keeps them only in the server's window (:class:`~..baro.MetricStore`)."""
    from ..metrics import ClickHouseSeries

    kind = _kind(store)
    if kind == "remote":
        from ..dataplane import Remote

        return Remote(store.tunnel, "service_series")
    if kind == "memory":
        return None
    return ClickHouseSeries(store.client, "service_metrics", digits=9)


def docs_for(store):
    """The control plane's sink, or None to keep control docs in memory only."""
    kind = _kind(store)
    if kind == "remote":
        from ..dataplane import Remote

        return Remote(store.tunnel, "docs")
    if kind == "memory":
        # shortcut: the memory store keeps control docs in memory too; agents, keys and models are lost on restart.
        return None
    from ..control import ClickHouseDocs

    return ClickHouseDocs(store.client)


__all__ = [
    "FACETS",
    "Compiler",
    "StoreReads",
    "docs_for",
    "level",
    "reads_for",
    "series_for",
    "service_series_for",
]
