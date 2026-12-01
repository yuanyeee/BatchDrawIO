"""Shared fixture: a next generation of the A-AUTO sample with one edit of every diff kind."""

from __future__ import annotations

from pathlib import Path

from batchdrawio.ir import EdgeType, JobEdge, JobGraph, JobNode, NodeType
from batchdrawio.parsers import parse_aauto_csv

SAMPLES_DIR = Path(__file__).resolve().parent.parent / "samples"


def aauto_generations() -> tuple[JobGraph, JobGraph]:
    """Return (old, new): CALC_SALES command changed, SEND_MAIL moved to NET_NIGHT_ACCT,
    REC_NOTIFY removed, NET_MONTH_RPT/ARCHIVE added (after GEN_PDF)."""
    old = parse_aauto_csv(SAMPLES_DIR / "aauto_networks.csv", SAMPLES_DIR / "aauto_jobs.csv")
    new = JobGraph.from_dict(old.to_dict())
    new.source_system = old.source_system

    new.nodes["NET_DAILY_SALES/CALC_SALES"].metadata["command"] = "calc_sales_v2.sh"

    mail = new.nodes.pop("NET_MONTH_RPT/SEND_MAIL")
    mail.id, mail.parent_id = "NET_NIGHT_ACCT/SEND_MAIL", "NET_NIGHT_ACCT"
    new.nodes[mail.id] = mail
    for e in new.edges:
        if e.source_id == "NET_MONTH_RPT/SEND_MAIL":
            e.source_id = mail.id
        if e.target_id == "NET_MONTH_RPT/SEND_MAIL":
            e.target_id = mail.id

    new.nodes.pop("NET_DAILY_SALES/REC_NOTIFY")
    new.edges = [e for e in new.edges if e.source_id in new.nodes and e.target_id in new.nodes]

    new.nodes["NET_MONTH_RPT/ARCHIVE"] = JobNode(
        "NET_MONTH_RPT/ARCHIVE", "ARCHIVE", NodeType.JOB, parent_id="NET_MONTH_RPT"
    )
    new.edges.append(JobEdge("NET_MONTH_RPT/GEN_PDF", "NET_MONTH_RPT/ARCHIVE", EdgeType.NORMAL))
    return old, new
