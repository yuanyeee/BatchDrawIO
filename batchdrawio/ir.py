"""Unified Intermediate Representation (IR) for A-AUTO and JP1 job schedules."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Optional


class NodeType(Enum):
    GROUP = "group"           # JP1 ジョブグループ / 業務ドメイン
    NET = "net"               # JP1 ジョブネット / A-AUTO Network
    JOB = "job"               # 通常実行ジョブ (PC / Unix / OS Job)
    RECOVERY = "recovery"     # 異常回復ジョブ (JP1 Recovery Job)
    CONDITION = "condition"   # 判断・分岐・監視・コネクタ (Event / File / Trigger)
    EXTERNAL = "external"     # 跨ネットワーク依存の外部仮想ノード


class EdgeType(Enum):
    NORMAL = "normal"         # 正常先行-後行 (seq)
    RECOVERY = "recovery"     # 異常終了トリガー
    CONDITIONAL = "cond"      # 条件分岐 (con)
    CROSS_NET = "cross_net"   # 跨 Network / Jobnet 連携


LEAF_NODE_TYPES = {NodeType.JOB, NodeType.RECOVERY, NodeType.CONDITION}


@dataclass
class JobNode:
    id: str
    name: str
    node_type: NodeType
    parent_id: Optional[str] = None
    grid_x: Optional[int] = None
    grid_y: Optional[int] = None
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "node_type": self.node_type.value,
            "parent_id": self.parent_id,
            "grid_x": self.grid_x,
            "grid_y": self.grid_y,
            "metadata": self.metadata,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "JobNode":
        return cls(
            id=data["id"],
            name=data["name"],
            node_type=NodeType(data["node_type"]),
            parent_id=data.get("parent_id"),
            grid_x=data.get("grid_x"),
            grid_y=data.get("grid_y"),
            metadata=dict(data.get("metadata") or {}),
        )


@dataclass
class JobEdge:
    source_id: str
    target_id: str
    edge_type: EdgeType = EdgeType.NORMAL
    label: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        out = {
            "source_id": self.source_id,
            "target_id": self.target_id,
            "edge_type": self.edge_type.value,
            "label": self.label,
        }
        if self.metadata:
            out["metadata"] = self.metadata
        return out

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "JobEdge":
        return cls(
            source_id=data["source_id"],
            target_id=data["target_id"],
            edge_type=EdgeType(data.get("edge_type", EdgeType.NORMAL.value)),
            label=data.get("label", ""),
            metadata=dict(data.get("metadata") or {}),
        )


@dataclass
class JobGraph:
    nodes: dict[str, JobNode] = field(default_factory=dict)
    edges: list[JobEdge] = field(default_factory=list)
    source_system: str = "unknown"
    metadata: dict[str, Any] = field(default_factory=dict)

    def add_node(self, node: JobNode) -> None:
        self.nodes[node.id] = node

    def add_edge(self, edge: JobEdge) -> None:
        # Deduplicate identical edges while preserving order
        for existing in self.edges:
            if (
                existing.source_id == edge.source_id
                and existing.target_id == edge.target_id
                and existing.edge_type == edge.edge_type
                and existing.label == edge.label
            ):
                return
        self.edges.append(edge)

    def get_children(self, parent_id: Optional[str]) -> list[JobNode]:
        return [n for n in self.nodes.values() if n.parent_id == parent_id]

    def get_groups(self) -> list[JobNode]:
        return [n for n in self.nodes.values() if n.node_type == NodeType.GROUP]

    def get_nets(self) -> list[JobNode]:
        return [n for n in self.nodes.values() if n.node_type == NodeType.NET]

    def get_root_nets(self) -> list[JobNode]:
        """Return NET nodes whose immediate parent is NOT another NET (top-level jobnets)."""
        roots: list[JobNode] = []
        for n in self.nodes.values():
            if n.node_type != NodeType.NET:
                continue
            parent = self.nodes.get(n.parent_id) if n.parent_id else None
            if parent is None or parent.node_type != NodeType.NET:
                roots.append(n)
        return roots

    def get_ancestor_group_id(self, node_id: str) -> Optional[str]:
        """Return the closest GROUP ancestor ID for a node."""
        cur = self.nodes.get(node_id)
        visited: set[str] = set()
        while cur is not None and cur.id not in visited:
            visited.add(cur.id)
            if cur.node_type == NodeType.GROUP:
                return cur.id
            if cur.parent_id is None:
                break
            cur = self.nodes.get(cur.parent_id)
        return None

    def get_net_descendants(self, net_id: str) -> list[JobNode]:
        """Return all non-NET leaf/nested nodes belonging directly or indirectly to a NET."""
        result: list[JobNode] = []
        queue = [n for n in self.nodes.values() if n.parent_id == net_id]
        seen: set[str] = set()
        while queue:
            node = queue.pop(0)
            if node.id in seen:
                continue
            seen.add(node.id)
            result.append(node)
            for child in self.nodes.values():
                if child.parent_id == node.id and child.id not in seen:
                    queue.append(child)
        return result

    def detect_orphan_jobs(self) -> list[str]:
        """Return IDs of leaf job nodes that have neither incoming nor outgoing edges."""
        connected: set[str] = set()
        for edge in self.edges:
            connected.add(edge.source_id)
            connected.add(edge.target_id)
        orphans = [
            node.id
            for node in self.nodes.values()
            if node.node_type in LEAF_NODE_TYPES and node.id not in connected
        ]
        return sorted(orphans)

    def summary(self) -> dict[str, Any]:
        node_counts: dict[str, int] = {t.value: 0 for t in NodeType}
        for node in self.nodes.values():
            node_counts[node.node_type.value] += 1
        edge_counts: dict[str, int] = {t.value: 0 for t in EdgeType}
        for edge in self.edges:
            edge_counts[edge.edge_type.value] += 1
        return {
            "source_system": self.source_system,
            "total_nodes": len(self.nodes),
            "total_edges": len(self.edges),
            "nodes_by_type": node_counts,
            "edges_by_type": edge_counts,
            "orphan_job_count": len(self.detect_orphan_jobs()),
        }

    def to_dict(self) -> dict[str, Any]:
        return {
            "source_system": self.source_system,
            "metadata": self.metadata,
            "nodes": [self.nodes[k].to_dict() for k in sorted(self.nodes.keys())],
            "edges": [e.to_dict() for e in self.edges],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "JobGraph":
        graph = cls(
            source_system=data.get("source_system", "unknown"),
            metadata=dict(data.get("metadata") or {}),
        )
        for node_data in data.get("nodes", []):
            node = JobNode.from_dict(node_data)
            graph.nodes[node.id] = node
        for edge_data in data.get("edges", []):
            graph.edges.append(JobEdge.from_dict(edge_data))
        return graph

    def to_json(self, indent: int = 2) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False, indent=indent)

    @classmethod
    def from_json(cls, text: str) -> "JobGraph":
        return cls.from_dict(json.loads(text))
