import json
from pathlib import Path


def test_dashboard_queries_use_local_gateway_metrics() -> None:
    root = Path("monitoring")
    dashboard = json.loads((root / "dashboards/gateway.json").read_text())
    queries = [panel["targets"][0]["expr"] for panel in dashboard["panels"]]
    assert len(queries) >= 7
    assert all("gateway_" in expr and "job=" in expr for expr in queries)
    assert all(
        panel["datasource"]["uid"] == "gateway-prom" for panel in dashboard["panels"]
    )
    assert any("gateway_unknown_costs_total" in expr for expr in queries)
    config = (root / "prometheus.yml").read_text()
    assert "api:8000" in config and "remote_write" not in config
    assert (
        "http://prometheus:9090"
        in (root / "provisioning/datasources/default.yml").read_text()
    )
