"""Paper-trading routes: live view and kill switch (filled in by Milestone 5)."""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI

from incubator.core.config import AppConfig
from incubator.registry.repo import Registry


def add_paper_routes(app: FastAPI, cfg: AppConfig, registry: Registry) -> None:
    @app.get("/api/paper/status")
    def paper_status() -> dict[str, Any]:
        return {
            "running": False,
            "strategies": [v.model_dump() for v in registry.list_versions(stage="paper")],
        }
