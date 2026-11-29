"""Bounded LATS-inspired MCTS over simulated plan states, never live tool calls."""

from dataclasses import dataclass, field
from math import log, sqrt


@dataclass
class Node:
    order: tuple[str, ...]
    parent: "Node | None" = None
    children: list["Node"] = field(default_factory=list)
    visits: int = 0
    value: float = 0.0

    def uct(self):
        if not self.visits:
            return float("inf")
        return self.value / self.visits + sqrt(2 * log(max(1, self.parent.visits)) / self.visits)


def search(steps, blocked=(), iterations=48, memory_priors=None):
    """Selection, expansion, deterministic rollout, reward and backpropagation."""
    lookup = {step["id"]: step for step in steps}
    root = Node(())
    blocked = set(blocked)
    priors = {key: min(1.0, max(0.0, float(value))) for key, value in (memory_priors or {}).items()}
    reflections = []
    best_order, best_value = (), -1.0

    def ready(order):
        done = set(order)
        return [
            key
            for key, step in lookup.items()
            if key not in done and key not in blocked and set(step["dependsOn"]) <= done
        ]

    def reward(order):
        if not lookup:
            return 1.0
        coverage = len(order) / len(lookup)
        early = sum(
            (len(order) - i) / len(lookup)
            for i, key in enumerate(order)
            if lookup[key]["tool"] in ("resumes.match", "jobs.search")
        ) / max(1, len(lookup))
        if not priors:
            return round(0.85 * coverage + 0.15 * early, 6)
        # Prior is a bounded preference over legal ready actions, never a permission.
        utility = sum(
            priors.get(lookup[key]["tool"], 0) * (len(order) - i) / len(lookup)
            for i, key in enumerate(order)
        ) / max(1, len(lookup))
        return round(0.80 * coverage + 0.15 * early + 0.05 * utility, 6)

    for _ in range(max(1, min(iterations, 64))):
        node = root
        while True:
            options = ready(node.order)
            unexplored = [key for key in options if key not in [c.order[-1] for c in node.children]]
            if unexplored:
                child = Node(node.order + (unexplored[0],), node)
                node.children.append(child)
                node = child
                break
            if not node.children:
                break
            node = max(node.children, key=lambda c: c.uct())
        rollout = node.order
        while options := ready(rollout):
            key = min(
                options,
                key=lambda k: (
                    -priors.get(lookup[k]["tool"], 0),
                    lookup[k]["tool"] not in ("resumes.match", "jobs.search"),
                    k,
                ),
            )
            rollout += (key,)
        value = reward(rollout)
        if value > best_value:
            best_order, best_value = rollout, value
        if len(rollout) < len(lookup):
            missing = sorted(set(lookup) - set(rollout))
            note = {
                "kind": "blocked_branch",
                "steps": missing,
                "feedback": "Missing prerequisite or disabled tool; do not execute this branch.",
            }
            if note not in reflections:
                reflections.append(note)
        while node is not None:
            node.visits += 1
            node.value += value
            node = node.parent
    return {
        "algorithm": "LATS-inspired UCT",
        "iterations": root.visits,
        "score": best_value,
        "order": list(best_order),
        "branches": [
            {
                "firstStep": child.order[0],
                "visits": child.visits,
                "meanValue": round(child.value / child.visits, 6),
            }
            for child in root.children
        ],
        "reflections": reflections,
        "memoryPriors": priors,
    }
