"""Owner settings for future dispatches. Keep credentials and provider policy in the host configuration."""
from __future__ import annotations

import asyncio
import json
import os
import re
import tempfile
import threading
from dataclasses import replace
from pathlib import Path

from providers.t3_client import T3Client
from providers.t3_config import T3RoleBinding
from providers.t3_options import model_options, parse_options, valid_options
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
                saved.setdefault("review_enabled", True)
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
            return {"instance": binding.instance_id, "model": binding.model,
                    **({"options": dict(binding.options)} if binding.options else {})}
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
        choices = {}
        providers = {}
        advertised = {}
        for provider in config["providers"]:
            if not isinstance(provider, dict):
                continue
            key = provider.get("instanceId")
            if not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", key):
                continue
            instance = self.base.config.descriptor(key)
            advertised[key] = sorted({
                m["slug"] for m in provider.get("models") or [] if isinstance(m, dict)
                and isinstance(m.get("slug"), str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}", m["slug"])
            })
            if provider.get("enabled") is not True:
                reason = "Disabled in T3"
            elif provider.get("status") != "ready":
                reason = "Not ready in T3"
            elif not instance:
                reason = "Not configured on this Orchid host"
            elif not instance.enabled:
                reason = "Disabled on this Orchid host"
            elif not instance.supports_restricted_mode:
                reason = "Restricted execution unavailable"
            else:
                reason = "No permitted models available"
                for item in provider.get("models") or []:
                    if not isinstance(item, dict) or not isinstance(item.get("slug"), str) or not instance.accepts_model(item["slug"]):
                        continue
                    slug = item["slug"]
                    reason = ""
                    choices[key, slug] = {
                        "instance": key, "model": slug, "family": instance.provider_family,
                        **({"estimated_usd": instance.estimated_usd} if instance.billing_mode == "api" else {}),
                        "billing": instance.billing_mode, "controls": model_options(item, instance.options),
                    }
            if not reason:
                advertised[key] = [slug for slug in advertised[key] if (key, slug) not in choices]
                if advertised[key]:
                    reason = "Outside this host’s model allowlist"
            providers[key] = reason
        for declared in self.base.config.instances:
            providers.setdefault(declared.instance_id, "Not reported by T3")
        unavailable = [{"instance": k, "reason": v, **({"models": advertised[k]} if advertised.get(k) else {})}
                       for k, v in providers.items() if v]
        return list(choices.values()), unavailable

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
            if (not isinstance(item, dict) or set(item) - {"options"} != {"instance", "model"}
                    or not all(isinstance(item[k], str) for k in ("instance", "model"))):
                raise ValueError("Invalid model selection")
            return T3RoleBinding(role, item["instance"], item["model"], parse_options(item.get("options", {})))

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
        choices, unavailable = asyncio.run(fetch())
        with self.lock:
            if change is not None:
                if not isinstance(change, dict) or set(change) != {"previous", "settings"}:
                    raise ValueError("Invalid change")
                if change["previous"] != self.selection(self.current, self._review_enabled):
                    raise ValueError("Stale settings")
                candidate = self.build(change["settings"])
                enabled = change["settings"]["review_enabled"]
                available = {(c["instance"], c["model"]): c["controls"] for c in choices}
                for role, _ in candidate.preflight():
                    if role.role == "review" and not enabled and role in self.current.review_chain:
                        continue
                    controls = available.get((role.instance_id, role.model))
                    if controls is None or not valid_options(role.options, controls):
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
                    "unavailable": unavailable, "ranked": bool(self.base.implementation_candidates),
                    "last_resort": self.current.last_resort is not None}
