"""PPE is wired but off: charge() is a no-op until actor.toml enables pricing (offline; no SDK)."""

import asyncio
import sys
import types

from my_actor import charge as charging


def _manifest(tmp_path, enabled):
    manifest = tmp_path / "actor.toml"
    manifest.write_text(f'[contract]\nname = "structured_page.v1"\n[pricing]\nenabled = {enabled}\n', encoding="utf-8")
    return manifest


def test_charge_is_a_no_op_while_pricing_is_off(monkeypatch, tmp_path):
    monkeypatch.setattr(charging, "MANIFEST", _manifest(tmp_path, "false"))
    monkeypatch.delitem(sys.modules, "apify", raising=False)
    assert asyncio.run(charging.charge("page-extracted")) is None
    assert "apify" not in sys.modules  # the SDK was never imported


def test_charge_calls_the_sdk_when_pricing_is_on(monkeypatch, tmp_path):
    monkeypatch.setattr(charging, "MANIFEST", _manifest(tmp_path, "true"))
    calls = []

    class Actor:
        @staticmethod
        async def charge(event_name, *, count):
            calls.append((event_name, count))
            return "charge-result"

    monkeypatch.setitem(sys.modules, "apify", types.SimpleNamespace(Actor=Actor))
    result = asyncio.run(charging.charge("page-extracted", count=3))
    assert calls == [("page-extracted", 3)]
    assert result == "charge-result"  # the SDK's ChargeResult is returned, so main can see the limit
