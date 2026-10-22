"""实体名噪音过滤：UUID / 十六进制标识符不应入库。"""

from internal.service.memory.entity_extractor import is_meaningful_entity_name


class TestEntityNameFilter:
    def test_uuid_is_rejected(self):
        assert not is_meaningful_entity_name("005b51eb-e070-4dfc-bfe2-60043a368356")

    def test_hex_hash_is_rejected(self):
        assert not is_meaningful_entity_name("a" * 32)
        assert not is_meaningful_entity_name("b" * 40)
        assert not is_meaningful_entity_name("c" * 64)

    def test_normal_names_are_kept(self):
        assert is_meaningful_entity_name("小红书")
        assert is_meaningful_entity_name("高德天气接口")
        assert is_meaningful_entity_name("30秒员工宣导视频")

    def test_role_noise_still_rejected(self):
        assert not is_meaningful_entity_name("user")
        assert not is_meaningful_entity_name("Assistant")
