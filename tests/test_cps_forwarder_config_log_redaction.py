"""CPS Postback 日志不得输出 Publisher 成功判定配置原文。"""

from pathlib import Path


def test_forwarder_does_not_log_raw_publisher_success_check():
    source = (
        Path(__file__).resolve().parents[1]
        / "app"
        / "core"
        / "postback"
        / "forwarder.py"
    ).read_text(encoding="utf-8")
    assert 'logger.info(f"postback_success_check: {publisher.postback_success_check}")' not in source
    assert "成功判定配置可能包含内部规则或敏感匹配值" in source
