"""Smoke check for the optional Compose monitoring profile, run inside backend."""

import asyncio
import os

import httpx
import pytest


@pytest.mark.skipif(os.getenv("RUN_MONITORING_TESTS") != "1", reason="Needs monitoring profile")
async def test_monitoring_stack() -> None:
    async with httpx.AsyncClient(trust_env=False, base_url="http://prometheus:9090/api/v1/") as api:
        health = await api.get("http://grafana:3000/api/health")
        assert health.raise_for_status().json()["database"] == "ok"

        async def values(expression: str) -> dict[str, float]:
            response = await api.get("query", params={"query": expression})
            rows = response.raise_for_status().json()["data"]["result"]
            return {r["metric"]["service"]: float(r["value"][1]) for r in rows}

        # Prometheus may have started before the first scrape and rule evaluation.
        for _ in range(20):
            services = await values('up{job="docwatcher"}')
            snapshot = await values(
                'time() - docwatcher_queue_last_update_seconds{service="publisher"}'
            )
            if (
                services == {"backend": 1, "worker": 1, "publisher": 1}
                and snapshot.get("publisher", 120) < 120
            ):
                break
            await asyncio.sleep(2)
        else:
            pytest.fail(f"Check Prometheus targets and publisher snapshot: {services}, {snapshot}")
        rules = (await api.get("rules")).raise_for_status().json()["data"]["groups"]
        assert any(group["name"] == "docwatcher" and len(group["rules"]) >= 4 for group in rules)
