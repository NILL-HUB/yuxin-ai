"""`_select_pool_candidate` 单测：模型级回退接线 + Key 复用（2026-10-19）。"""
from types import SimpleNamespace

from internal.service.language_model_service import LanguageModelService


class _Pool:
    def __init__(self, keys: dict, models: dict):
        self._keys = keys
        self._models = models
        self.key_calls: list[str] = []

    def select_key(self, model_id):
        self.key_calls.append(str(model_id))
        return self._keys.get(str(model_id))

    def get_model(self, model_id):
        return self._models.get(str(model_id))


def _m(id_, name, status="active", fallback=None):
    return SimpleNamespace(id=id_, model_name=name, status=status, fallback_model_id=fallback)


def test_primary_with_key_is_selected_and_key_queried_once():
    primary = _m("m1", "primary")
    pool = _Pool({"m1": "key1"}, {})
    model, key = LanguageModelService._select_pool_candidate(pool, primary, [])
    assert (model, key) == (primary, "key1")
    assert pool.key_calls == ["m1"], "选中后不应再查一次 Key"


def test_falls_back_to_configured_fallback_model_when_primary_has_no_key():
    primary = _m("m1", "primary", fallback="m2")
    backup = _m("m2", "backup")
    pool = _Pool({"m2": "key2"}, {"m2": backup})
    model, key = LanguageModelService._select_pool_candidate(pool, primary, [])
    assert model is backup and key == "key2"


def test_skips_fallback_when_it_is_inactive():
    primary = _m("m1", "primary", fallback="m2")
    pool = _Pool({}, {"m2": _m("m2", "backup", status="disabled")})
    assert LanguageModelService._select_pool_candidate(pool, primary, []) == (None, None)


def test_chain_candidate_used_when_fallback_also_has_no_key():
    primary = _m("m1", "primary", fallback="m2")
    tier_backup = _m("m3", "tier-backup")
    pool = _Pool({"m3": "key3"}, {"m2": _m("m2", "backup")})
    model, key = LanguageModelService._select_pool_candidate(pool, primary, [tier_backup])
    assert model is tier_backup and key == "key3"


def test_self_reference_does_not_loop():
    primary = _m("m1", "primary", fallback="m1")
    pool = _Pool({}, {"m1": primary})
    assert LanguageModelService._select_pool_candidate(pool, primary, []) == (None, None)
