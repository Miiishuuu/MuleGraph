"""Directed transaction graph construction using pandas aggregation."""

from __future__ import annotations

import networkx as nx
import pandas as pd


def build_graph(df: pd.DataFrame) -> nx.DiGraph:
    """Build a directed graph with edge attributes cnt, amt_sum, first_ts, and last_ts."""
    graph = nx.DiGraph()
    if df.empty:
        return graph

    agg = (
        df.groupby(["src", "dst"], sort=False)
        .agg(
            cnt=("amt", "count"),
            amt_sum=("amt", "sum"),
            first_ts=("ts", "min"),
            last_ts=("ts", "max"),
        )
        .reset_index()
    )

    for row in agg.itertuples(index=False):
        graph.add_edge(
            row.src,
            row.dst,
            cnt=int(row.cnt),
            amt_sum=float(row.amt_sum),
            first_ts=row.first_ts,
            last_ts=row.last_ts,
        )
    return graph
