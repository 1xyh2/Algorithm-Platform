from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import inspect, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.models.problem import TopicTag


@dataclass(frozen=True)
class SeedTopicTagSpec:
    slug: str
    name: str
    aliases: tuple[str, ...]
    sort_order: int
    children: tuple[tuple[str, str, tuple[str, ...], int], ...] = ()


DEFAULT_TOPIC_TAG_TAXONOMY: tuple[SeedTopicTagSpec, ...] = (
    SeedTopicTagSpec(
        slug="basic-algorithms",
        name="基础算法",
        aliases=("Basic Algorithms", "基础"),
        sort_order=10,
        children=(
            ("simulation", "模拟", ("Simulation",), 11),
            ("greedy", "贪心", ("Greedy",), 12),
            ("binary-search", "二分", ("Binary Search", "二分答案"), 13),
            ("two-pointers", "双指针", ("Two Pointers", "尺取法"), 14),
            ("prefix-sum", "前缀和与差分", ("Prefix Sum", "Difference Array"), 15),
            ("divide-and-conquer", "分治", ("Divide and Conquer",), 16),
        ),
    ),
    SeedTopicTagSpec(
        slug="search",
        name="搜索",
        aliases=("Search",),
        sort_order=20,
        children=(
            ("dfs", "深度优先搜索", ("DFS",), 21),
            ("bfs", "广度优先搜索", ("BFS",), 22),
            ("backtracking", "剪枝与回溯", ("Backtracking", "Pruning"), 23),
            ("meet-in-the-middle", "折半搜索", ("Meet in the Middle",), 24),
        ),
    ),
    SeedTopicTagSpec(
        slug="dynamic-programming",
        name="动态规划",
        aliases=("DP", "Dynamic Programming"),
        sort_order=30,
        children=(
            ("linear-dp", "线性 DP", ("Linear DP",), 31),
            ("knapsack-dp", "背包 DP", ("Knapsack", "01背包"), 32),
            ("interval-dp", "区间 DP", ("Interval DP",), 33),
            ("tree-dp", "树形 DP", ("Tree DP",), 34),
            ("bitmask-dp", "状压 DP", ("Bitmask DP",), 35),
            ("digit-dp", "数位 DP", ("Digit DP",), 36),
        ),
    ),
    SeedTopicTagSpec(
        slug="graph-theory",
        name="图论",
        aliases=("Graph Theory", "Graphs"),
        sort_order=40,
        children=(
            ("shortest-path", "最短路", ("Shortest Path", "Dijkstra", "SPFA", "Floyd"), 41),
            ("mst", "最小生成树", ("MST", "Kruskal", "Prim"), 42),
            ("topological-sort", "拓扑排序", ("Topological Sort", "DAG"), 43),
            ("tree-algorithms", "树论", ("Trees", "LCA", "树链剖分"), 44),
            ("tarjan-scc", "强连通分量与割点", ("Tarjan", "SCC", "Bridges"), 45),
            ("network-flow", "网络流与二分图", ("Network Flow", "Bipartite Matching"), 46),
        ),
    ),
    SeedTopicTagSpec(
        slug="data-structures",
        name="数据结构",
        aliases=("Data Structures", "DS"),
        sort_order=50,
        children=(
            ("dsu", "并查集", ("DSU", "Union Find"), 51),
            ("fenwick-tree", "树状数组", ("BIT", "Fenwick Tree", "Binary Indexed Tree"), 52),
            ("segment-tree", "线段树", ("Segment Tree",), 53),
            ("monotonic-stack-queue", "单调栈与单调队列", ("Monotonic Stack", "Monotonic Queue"), 54),
            ("heap", "堆与优先队列", ("Heap", "Priority Queue"), 55),
            ("sparse-table", "ST 表", ("Sparse Table", "RMQ"), 56),
        ),
    ),
    SeedTopicTagSpec(
        slug="strings",
        name="字符串",
        aliases=("Strings", "String"),
        sort_order=60,
        children=(
            ("kmp", "KMP", ("Prefix Function",), 61),
            ("trie", "字典树", ("Trie",), 62),
            ("string-hashing", "字符串哈希", ("String Hashing", "Rolling Hash"), 63),
            ("ac-automaton", "AC 自动机", ("Aho-Corasick",), 64),
        ),
    ),
    SeedTopicTagSpec(
        slug="mathematics",
        name="数学",
        aliases=("Math", "Mathematics"),
        sort_order=70,
        children=(
            ("number-theory", "数论", ("Number Theory", "GCD", "Primes", "逆元"), 71),
            ("combinatorics", "组合数学", ("Combinatorics", "排列组合"), 72),
            ("bit-manipulation", "位运算", ("Bit Manipulation", "Bitwise"), 73),
            ("probability-expectation", "概率与期望", ("Probability", "Expectation"), 74),
            ("matrix-exponentiation", "矩阵快速幂", ("Matrix Exponentiation",), 75),
        ),
    ),
)


def _ensure_tag(
    session: Session,
    *,
    slug: str,
    name: str,
    aliases: tuple[str, ...],
    sort_order: int,
    parent_id: int | None,
) -> tuple[TopicTag, bool]:
    existing = session.execute(select(TopicTag).where(TopicTag.slug == slug)).scalar_one_or_none()
    if existing is not None:
        return existing, False

    tag = TopicTag(
        parent_id=parent_id,
        slug=slug,
        name=name,
        aliases_json=list(aliases),
        sort_order=sort_order,
    )
    try:
        with session.begin_nested():
            session.add(tag)
            session.flush()
        return tag, True
    except IntegrityError:
        concurrent = session.execute(
            select(TopicTag).where(TopicTag.slug == slug)
        ).scalar_one_or_none()
        if concurrent is not None:
            return concurrent, False
        raise


def seed_topic_tags(session: Session, _settings: Settings) -> tuple[str, str]:
    bind = session.get_bind()
    if bind is None or not inspect(bind).has_table("topic_tags"):
        return "unchanged", "topic_tags table not present yet"

    created_count = 0
    for category in DEFAULT_TOPIC_TAG_TAXONOMY:
        cat_row, cat_created = _ensure_tag(
            session,
            slug=category.slug,
            name=category.name,
            aliases=category.aliases,
            sort_order=category.sort_order,
            parent_id=None,
        )
        if cat_created:
            created_count += 1
        for child_slug, child_name, child_aliases, child_order in category.children:
            _, child_created = _ensure_tag(
                session,
                slug=child_slug,
                name=child_name,
                aliases=child_aliases,
                sort_order=child_order,
                parent_id=cat_row.id,
            )
            if child_created:
                created_count += 1

    if created_count == 0:
        return "unchanged", "topic_tags taxonomy already seeded"
    return "applied", f"seeded {created_count} topic tags"
