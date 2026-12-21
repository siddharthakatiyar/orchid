"""Owner settings for future dispatches. Keep credentials and provider policy in the host configuration."""
from __future__ import annotations

import asyncio
import json
import os
import tempfile
import threading
from dataclasses import replace
from pathlib import Path

from providers.t3_client import T3Client
from providers.t3_config import T3RoleBinding
from providers.t3_protocol import METHOD_GET_CONFIG
from .t3_engine import T3Engine


class WorkerSettings:
    def __init__(self, engine: T3Engine, root: Path):
        self.base = self.current = engine
        self._review_enabled = True
        self.path = root / "worker-settings.json"
        self.lock = threading.Lock()
        if self.path.exists():
            saved = json.loads(self.path.read_text())
            if isinstance(saved, dict):
                saved.setdefault("review_enabled", True)  # previous settings files always ran a reviewer
            self.current = self.build(saved)
            self._review_enabled = saved["review_enabled"]

    def review_enabled(self) -> bool:
        with self.lock:
            return self._review_enabled

    def options_for(self, ctx, project_id):
        return self.current.options_for(ctx, project_id)

    def planner_for(self, ctx, project_id):
        return self.current.planner_for(ctx, project_id)

    @staticmethod
    def selection(engine, review_enabled=True):
        def pair(binding):
            return {"instance": binding.instance_id, "model": binding.model}
        return {
            "implementation": pair(engine.implementation),
            "reviewers": [pair(item) for item in engine.review_chain],
            "review_enabled": review_enabled,
            "plan": pair(engine.plan) if engine.plan else None,
            "timeout": engine.config.provider_timeout_seconds,
            "settle": engine.config.settle_threads,
        }

    async def discover(self):
        async with T3Client(self.base.config.url, self.base._token) as client:
            config = await client.call(METHOD_GET_CONFIG, {})
        choices = []
        for provider in config["providers"]:
            instance = self.base.config.descriptor(provider.get("instanceId"))
            if not (instance and instance.enabled and instance.supports_restricted_mode
                    and provider.get("enabled") and provider.get("status") == "ready"):
                continue
            for item in provider.get("models", []):
                slug = item.get("slug")
                if slug in instance.models:
                    choices.append({"instance": instance.instance_id, "model": slug,
                                    "family": instance.provider_family})
        return choices

    def build(self, values):
        if not isinstance(values, dict) or values.keys() != self.selection(self.base).keys():
            raise ValueError("Invalid settings")
        config = self.base.config
        if type(values["review_enabled"]) is not bool:
            raise ValueError("Invalid automatic review switch")
        if config.implementation_candidates:
            if values != self.selection(self.base, values["review_enabled"]):
                raise ValueError("Ranked implementers must be configured on the host")
            return self.base
        timeout = values["timeout"]
        if type(timeout) not in (int, float) or not 60 <= timeout <= 7200 or type(values["settle"]) is not bool:
            raise ValueError("Invalid timeout or settlement switch")

        def binding(role, item):
            if (not isinstance(item, dict) or set(item) != {"instance", "model"}
                    or not all(isinstance(v, str) for v in item.values())):
                raise ValueError("Invalid model selection")
            return T3RoleBinding(role, item["instance"], item["model"])

        roles = [binding("implementation", values["implementation"])]
        if self.base.plan:
            roles.append(binding("plan", values["plan"]))
        elif values["plan"] is not None:
            raise ValueError("Planning disabled")
        reviewers = values["reviewers"]
        if not isinstance(reviewers, list) or (not reviewers and self.base.review_chain):
            raise ValueError("Keep an independent reviewer")
        chain = tuple(binding("review", item) for item in reviewers)
        if len({item.instance_id for item in chain}) != len(chain):
            raise ValueError("Duplicate reviewer instance")
        updated = replace(config, roles=tuple(roles), review_candidates=chain,
                          provider_timeout_seconds=timeout, settle_threads=values["settle"])
        return T3Engine(updated, self.base._token)

    def document(self, change=None):
        async def fetch():
            return await asyncio.wait_for(self.discover(), 6)
        choices = asyncio.run(fetch())
        with self.lock:
            if change is not None:
                if not isinstance(change, dict) or set(change) != {"previous", "settings"}:
                    raise ValueError("Invalid change")
                if change["previous"] != self.selection(self.current, self._review_enabled):
                    raise ValueError("Stale settings")
                candidate = self.build(change["settings"])
                enabled = change["settings"]["review_enabled"]
                available = {(c["instance"], c["model"]) for c in choices}
                for role, _ in candidate.preflight():
                    if role.role == "review" and not enabled:
                        continue
                    if (role.instance_id, role.model) not in available:
                        raise ValueError("Model unavailable")
                with tempfile.NamedTemporaryFile(mode="w", dir=self.path.parent, delete=False) as f:
                    json.dump(self.selection(candidate, enabled), f)
                    f.flush()
                    os.fsync(f.fileno())
                os.replace(f.name, self.path)
                self.current = candidate
                self._review_enabled = enabled
            return {"kind": "worker_settings", "settings": self.selection(self.current, self._review_enabled),
                    "defaults": self.selection(self.base), "choices": choices,
                    "ranked": bool(self.base.implementation_candidates),
                    "last_resort": self.current.last_resort is not None}
