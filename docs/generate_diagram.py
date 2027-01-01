#!/usr/bin/env python3
"""Render the AWS static-site architecture to docs/aws-static-site-architecture.png.

Install: python -m pip install diagrams
The diagrams package also requires Graphviz (dot) on PATH.
"""
from pathlib import Path

from diagrams import Cluster, Diagram, Edge
from diagrams.aws.network import CloudFront, Route53
from diagrams.aws.security import CertificateManager, WAF
from diagrams.aws.storage import S3
from diagrams.onprem.client import Users

ROOT = Path(__file__).resolve().parent

with Diagram(
    "Secure Static Website on AWS",
    filename=str(ROOT / "aws-static-site-architecture"),
    outformat="png",
    show=False,
    direction="LR",
    graph_attr={"fontsize": "20", "pad": "0.35", "nodesep": "0.55", "ranksep": "0.8"},
):
    visitors = Users("Visitors")
    dns = Route53("Route 53\nA / AAAA aliases")
    waf = WAF("AWS WAF v2\nManaged rules")
    cdn = CloudFront("CloudFront\nHTTPS + cache\nFunction: index routing")
    cert = CertificateManager("ACM certificate\nus-east-1\nDNS validation")
    with Cluster("Private origin"):
        bucket = S3("Private S3 bucket\nBlock Public Access\nSSE-S3")
    visitors >> Edge(label="HTTPS request") >> dns >> waf >> cdn
    cdn >> Edge(label="OAC / SigV4\nGetObject only") >> bucket
    cert >> Edge(label="DNS validation records", style="dashed") >> dns
