"""주간 OpenRouter 랭킹 본문이 과거 데이터로도 품질 게이트를 통과하는지 회귀 테스트.

배경(2026-11-30): 11-15·11-22 주차는 데이터 변화가 적어 본문이 2,891/2,892자로
게이트 최소 분량(3,000자)에 미달해 자동 발행이 중단됐다. 게이트 실패는 조용해서
라이브에 그 주 글이 없다는 것 외에 티가 나지 않았다. 과거 5개 주차 JSON으로
"데이터가 조용한 주"도 통과하는지 고정한다. 네트워크 검사(verify_links)는
링크 생존은 실행 시점 의존이므로 끄고, 구조·분량만 검증한다.
"""
import datetime
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
LOG_DIR = ROOT / "scripts" / "logs"
CASES = sorted(LOG_DIR.glob("openrouter_weekly_*.json"))


def _build(path):
    import blog_quality_gate as qg
    import openrouter_weekly_ranking as weekly

    data = json.loads(path.read_text(encoding="utf-8"))
    start = datetime.date.fromisoformat(data["week_start"])
    end = datetime.date.fromisoformat(data["week_end"])
    prev_path = LOG_DIR / ("openrouter_weekly_%s.json"
                           % (start - datetime.timedelta(days=7)).isoformat())
    prev = json.loads(prev_path.read_text(encoding="utf-8")) if prev_path.exists() else None
    body = weekly.build_markdown(start, end, data["top10"], data["n_models"],
                                 data["as_of"], prev=prev)
    return qg.repair_markdown(body)[0]


@pytest.mark.parametrize("path", CASES, ids=lambda p: p.stem.replace("openrouter_weekly_", ""))
def test_past_weeks_pass_quality_gate(path):
    assert CASES, "과거 주간 JSON이 하나도 없다"
    import blog_quality_gate as qg

    body = _build(path)
    issues = qg.screen_extended(body, verify_links=False, is_eval=True)
    assert not issues, "%s 게이트 미달: %s" % (path.name, issues)
    assert len(body) >= 3000, "%s 본문 %d자 (최소 3000)" % (path.name, len(body))


@pytest.mark.parametrize("path", CASES, ids=lambda p: p.stem.replace("openrouter_weekly_", ""))
def test_exact_token_table_and_ending(path):
    """반올림 없는 원본 토큰 표와 마무리 절이 모든 주차에 존재한다."""
    body = _build(path)
    assert "| 7일 토큰(정확) |" in body
    assert body.count("\n| ") >= 10
    assert any(line.startswith("## 마무리") for line in body.splitlines())


def test_alert_failure_uses_shared_helper(monkeypatch):
    """실패 알림은 저장소 공통 텔레그램 헬퍼를 재사용한다."""
    import openrouter_weekly_ranking as weekly
    import pipeline.infra.telegram as telegram

    sent = []
    monkeypatch.setattr(telegram, "send_telegram", lambda msg: sent.append(msg) or True)
    weekly._alert_failure("⛔ 테스트 메시지 <>&")
    assert sent == ["⛔ 테스트 메시지 <>&"]


def test_alert_failure_never_breaks_main_flow(monkeypatch):
    """알림 전송이 실패해도 주 흐름은 계속된다."""
    import openrouter_weekly_ranking as weekly
    import pipeline.infra.telegram as telegram

    def boom(_msg):
        raise RuntimeError("network down")

    monkeypatch.setattr(telegram, "send_telegram", boom)
    weekly._alert_failure("❌ 테스트")  # 예외를 던지지 않아야 한다
